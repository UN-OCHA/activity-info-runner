from datetime import datetime, timedelta
import uuid
from typing import List, Optional

from temporalio import workflow, activity

from api import ActivityInfoClient
from blob_store import BlobRef, save_blob, load_blob
from scripts.boundaries import materialize_boundary
from scripts.changeset import generate_changeset
from scripts.models import ScriptBoundary, SchemaSnapshot
from scripts.snapshot_registry import SnapshotRegistry, SnapshotMetadata

from pydantic import BaseModel

class SnapshotCreationParameters(BaseModel):
    database_id: str
    description: str

class SnapshotRestorationParameters(BaseModel):
    target_database_id: str
    snapshot_id: str
    dry_run: bool = True

# --- Activities ---
# ... (existing activities)

@activity.defn
async def register_snapshot_activity(blob_ref: BlobRef, database_id: str, description: str):
# ...
    snapshot_data = await load_blob(blob_ref)
    if isinstance(snapshot_data, dict):
        snapshot = SchemaSnapshot.model_validate(snapshot_data)
    else:
        snapshot = snapshot_data
        
    db_label = "Unknown"
    for db in snapshot.databases:
        if db.databaseId == database_id:
            db_label = db.label
            break
            
    meta = SnapshotMetadata(
        id=str(uuid.uuid4()),
        database_id=database_id,
        database_label=db_label,
        timestamp=datetime.now().isoformat(),
        blob_ref=blob_ref,
        description=description
    )
    await SnapshotRegistry.save(meta)

@activity.defn
async def get_snapshot_metadata_activity(snapshot_id: str) -> SnapshotMetadata:
    meta = await SnapshotRegistry.get(snapshot_id)
    if not meta:
        raise ValueError(f"Snapshot {snapshot_id} not found")
    return meta

@activity.defn
async def prepare_restoration_desired_schema_activity(snapshot_blob: BlobRef, target_database_id: str) -> BlobRef:
    snapshot_data = await load_blob(snapshot_blob)
    if isinstance(snapshot_data, dict):
        snapshot = SchemaSnapshot.model_validate(snapshot_data)
    else:
        snapshot = snapshot_data
        
    # Assume the snapshot contains one DB for now (as created by SnapshotCreationWorkflow)
    # If it contains multiple, we might need more logic. 
    # For now, we take the FIRST database and remap its ID to target_database_id.
    
    if not snapshot.databases:
        raise ValueError("Snapshot contains no databases")
        
    source_db = snapshot.databases[0]
    source_db.databaseId = target_database_id
    # Also update databaseId in forms
    for form in source_db.forms:
        form.databaseId = target_database_id
        
    # Create a new SchemaSnapshot with just this database
    desired_schema = SchemaSnapshot(databases=[source_db])
    return await save_blob(desired_schema)

# --- Workflows ---

@workflow.defn
class SnapshotCreationWorkflow:
    def __init__(self):
        self._materialized_boundary: Optional[BlobRef] = None

    @workflow.query
    def get_status(self) -> str:
        return "RUNNING"

    @workflow.query
    def get_intermediate_results(self) -> dict:
        return {
            "materialized_boundary": self._materialized_boundary,
            "changeset": None
        }

    @workflow.run
    async def run(self, params: SnapshotCreationParameters) -> str:
        # 1. Define boundary (entire database)
        boundary = ScriptBoundary.builder().select_databases([params.database_id]).form(label_regex="(?s).*").with_fields(code_regex="(?s).*").with_all_records().build()
        
        # 2. Materialize
        self._materialized_boundary = await workflow.execute_activity(
            materialize_boundary, 
            arg=boundary,
            start_to_close_timeout=timedelta(minutes=60)
        )
        
        # 3. Register
        await workflow.execute_activity(
            register_snapshot_activity, 
            args=[self._materialized_boundary, params.database_id, params.description],
            start_to_close_timeout=timedelta(minutes=5)
        )
        
        return "Snapshot created successfully"

@workflow.defn
class SnapshotRestorationWorkflow:
    def __init__(self):
        self._materialized_boundary: Optional[BlobRef] = None
        self._changeset: Optional[BlobRef] = None

    @workflow.query
    def get_status(self) -> str:
        return "RUNNING"

    @workflow.query
    def get_intermediate_results(self) -> dict:
        return {
            "materialized_boundary": self._materialized_boundary,
            "changeset": self._changeset
        }

    @workflow.run
    async def run(self, params: SnapshotRestorationParameters) -> dict:
        # 1. Get snapshot metadata
        meta = await workflow.execute_activity(
            get_snapshot_metadata_activity,
            arg=params.snapshot_id,
            start_to_close_timeout=timedelta(minutes=1)
        )
        
        # 2. Current state of target DB
        current_boundary_def = ScriptBoundary.builder().select_databases([params.target_database_id]).form(label_regex="(?s).*").with_fields(code_regex="(?s).*").with_all_records().build()
        self._materialized_boundary = await workflow.execute_activity(
            materialize_boundary,
            arg=current_boundary_def,
            start_to_close_timeout=timedelta(minutes=60)
        )
        
        # 3. Prepare desired state (remap DB ID)
        desired_schema = await workflow.execute_activity(
            prepare_restoration_desired_schema_activity,
            args=[meta.blob_ref, params.target_database_id],
            start_to_close_timeout=timedelta(minutes=5)
        )
        
        # 4. Generate Changeset
        self._changeset = await workflow.execute_activity(
            generate_changeset,
            args=[self._materialized_boundary, desired_schema],
            start_to_close_timeout=timedelta(minutes=60)
        )
        
        # 5. Apply (if not dry run)
        if not params.dry_run:
            from scripts.apicalls import apply_changeset
            await workflow.execute_activity(
                apply_changeset,
                arg=self._changeset,
                start_to_close_timeout=timedelta(minutes=60)
            )
            
        return {
            "changeset": self._changeset,
            "materialized_boundary": self._materialized_boundary
        }
