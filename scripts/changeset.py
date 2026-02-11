import logging
from typing import List, Tuple, Iterable, TypeVar, Callable, Dict, Any, Union, Optional, Set

from pydantic import BaseModel, Field
from temporalio import activity

from blob_store import BlobRef, load_blob, save_blob
from scripts.dtos import SchemaFieldDTO, DatabaseTreeResourceType
from scripts.models import Changeset, RecordAction, FieldAction, DatabaseAction, SchemaSnapshot, \
    DatabaseDeleteAction, DatabaseCreateAction, DatabaseUpdateAction, FormSchema, FolderSchema, FieldDeleteAction, FieldCreateAction, \
    FieldUpdateAction, RecordDeleteAction, RecordCreateAction, RecordUpdateAction, ResourceAction, ResourceDeleteAction, \
    ResourceCreateAction, ResourceUpdateAction

ORIGIN = "generate_changeset"


class RecordDTO(BaseModel):
    id: str
    # Dictionary mapping Field Codes -> Values
    fields: Dict[str, Any] = Field(default_factory=dict)

    def __hash__(self):
        return hash(self.id)


@activity.defn
async def generate_changeset(materialized_boundary: Union[BlobRef, SchemaSnapshot],
                             desired_schema: Union[BlobRef, SchemaSnapshot]) -> BlobRef:
    """
    aka Gen2 Generic Script
    Temporal Activity: Compares the materialized state against the desired state to produce a changeset.

    This function calculates the difference (diff) between what currently exists in ActivityInfo
    (materialized_boundary) and what the user wants to exist (desired_schema). It returns
    a Changeset object containing the necessary Create, Update, and Delete actions to
    reconcile the two states.

    Args:
        materialized_boundary (via BlobRef): The current state of resources in ActivityInfo.
        desired_schema (via BlobRef): The target state defined by the user script.

    Returns:
        A Changeset (via BlobRef): The collection of actions required to synchronize the states.
    """
    logging.info(f"Generating changeset")
    materialized_boundary_data = await load_blob(materialized_boundary)
    desired_schema_data = await load_blob(desired_schema)

    if isinstance(materialized_boundary_data, dict):
        materialized_boundary = SchemaSnapshot.model_validate(materialized_boundary_data)
    else:
        materialized_boundary = materialized_boundary_data
    if isinstance(desired_schema_data, dict):
        desired_schema = SchemaSnapshot.model_validate(desired_schema_data)
    else:
        desired_schema = desired_schema_data

    assert isinstance(materialized_boundary, SchemaSnapshot)
    assert isinstance(desired_schema, SchemaSnapshot)

    all_db_actions: List[DatabaseAction] = []
    all_resource_actions: List[ResourceAction] = []
    all_field_actions: List[FieldAction] = []
    all_record_actions: List[RecordAction] = []

    db_matches, db_deletes, db_creates = match_resources(
        current=materialized_boundary.databases,
        desired=desired_schema.databases,
        id_getter=lambda d: d.databaseId,
        fallback_key=lambda d: d.label,
    )
    for db in db_deletes:
        all_db_actions.append(DatabaseDeleteAction(origin=ORIGIN, database_id=db.databaseId))
    for db in db_creates:
        all_db_actions.append(DatabaseCreateAction(
            origin=ORIGIN,
            database_id=db.databaseId,
            label=db.label,
            description=db.description
        ))
        r_actions, r_field_actions, r_record_actions = await generate_resource_changes(
            db.databaseId,
            [], [],
            db.forms, db.folders
        )
        all_resource_actions.extend(r_actions)
        all_field_actions.extend(r_field_actions)
        all_record_actions.extend(r_record_actions)

    for current_db, desired_db in db_matches:
        if (current_db.label != desired_db.label or
                current_db.description != desired_db.description):
            all_db_actions.append(DatabaseUpdateAction(
                origin=ORIGIN,
                database_id=current_db.databaseId,
                old_database=current_db,
                new_database=desired_db,
            ))
        r_actions, r_field_actions, r_record_actions = await generate_resource_changes(
            current_db.databaseId,
            current_db.forms, current_db.folders,
            desired_db.forms, desired_db.folders
        )
        all_resource_actions.extend(r_actions)
        all_field_actions.extend(r_field_actions)
        all_record_actions.extend(r_record_actions)

    changeset = Changeset(
        record_actions=all_record_actions,
        field_actions=all_field_actions,
        resource_actions=all_resource_actions,
        database_actions=all_db_actions
    )
    logging.info(f"Generated changeset object record_actions count: {len(changeset.record_actions)}")
    return await save_blob(changeset)


async def generate_resource_changes(
        database_id: str,
        current_forms: List[FormSchema],
        current_folders: List[FolderSchema],
        desired_forms: List[FormSchema],
        desired_folders: List[FolderSchema]
) -> Tuple[List[ResourceAction], List[FieldAction], List[RecordAction]]:
    """
    Calculates the diff for Forms and Folders within a specific Database.
    """
    from scripts.models import ResourceDeleteAction, ResourceCreateAction, ResourceUpdateAction
    from scripts.dtos import DatabaseTreeResourceType
    
    r_actions: List[ResourceAction] = []
    field_actions: List[FieldAction] = []
    record_actions: List[RecordAction] = []

    # -- Handle Folders --
    folder_matches, folder_deletes, folder_creates = match_resources(
        current=current_folders,
        desired=desired_folders,
        id_getter=lambda f: f.id,
        fallback_key=lambda f: f.label,
    )
    for folder in folder_deletes:
        r_actions.append(ResourceDeleteAction(origin=ORIGIN, resource_id=folder.id, database_id=database_id, parent_id=folder.parentId, resource_type=DatabaseTreeResourceType.FOLDER))
    for folder in folder_creates:
        r_actions.append(ResourceCreateAction(origin=ORIGIN, resource_id=folder.id, label=folder.label, database_id=database_id, parent_id=folder.parentId, resource_type=DatabaseTreeResourceType.FOLDER))
    for current_folder, desired_folder in folder_matches:
        if current_folder.label != desired_folder.label or current_folder.parentId != desired_folder.parentId:
            r_actions.append(ResourceUpdateAction(
                origin=ORIGIN,
                resource_id=current_folder.id,
                database_id=database_id,
                old_label=current_folder.label,
                new_label=desired_folder.label,
                parent_id=desired_folder.parentId,
                resource_type=DatabaseTreeResourceType.FOLDER
            ))

    # -- Handle Forms --
    form_matches, form_deletes, form_creates = match_resources(
        current=current_forms,
        desired=desired_forms,
        id_getter=lambda f: f.id,
        fallback_key=lambda f: f.label,
    )
    for form in form_deletes:
        r_actions.append(ResourceDeleteAction(origin=ORIGIN, resource_id=form.id, database_id=form.databaseId, parent_id=form.parentId, resource_type=DatabaseTreeResourceType.FORM))
    for form in form_creates:
        r_actions.append(ResourceCreateAction(origin=ORIGIN, resource_id=form.id, label=form.label, database_id=form.databaseId, parent_id=form.parentId, resource_type=DatabaseTreeResourceType.FORM))
        field_actions.extend(generate_field_changes(database_id, form.id, [], form.fields))
        
        # Identify read-only fields from the schema to avoid including them in creates
        # Use 'form' (which is the desired form) instead of 'form_creates'
        read_only_codes = set(f.code for f in form.fields if f.type in ('calculated', 'serial'))
        
        record_actions.extend(generate_record_changes(
            form_id=form.id,
            current_records=[],
            desired_records=form.records,
            fields_to_ignore=read_only_codes
        ))

    for current_form, desired_form in form_matches:
        if current_form.label != desired_form.label or current_form.parentId != desired_form.parentId:
            r_actions.append(ResourceUpdateAction(
                origin=ORIGIN,
                resource_id=current_form.id,
                database_id=current_form.databaseId,
                old_label=current_form.label,
                new_label=desired_form.label,
                parent_id=desired_form.parentId,
                resource_type=DatabaseTreeResourceType.FORM
            ))
        field_actions.extend(generate_field_changes(database_id, current_form.id, current_form.fields, desired_form.fields))
        
        # Identify read-only fields from the schema to avoid comparing them.
        # We must also handle nested paths (e.g. CLUSTER.NAME where CLUSTER is reference and NAME is calculated)
        # However, the changeset generator currently diffs codes directly.
        # Let's collect ALL codes that should be ignored.
        read_only_codes = set()
        for f in desired_form.fields:
            if f.type in ('calculated', 'serial'):
                read_only_codes.add(f.code)
        
        record_actions.extend(generate_record_changes(
            form_id=current_form.id,
            current_records=current_form.records,
            desired_records=desired_form.records,
            fields_to_ignore=read_only_codes
        ))
        
    return r_actions, field_actions, record_actions


def generate_field_changes(
        database_id: str,
        form_id: str,
        current_fields: List[SchemaFieldDTO],
        desired_fields: List[SchemaFieldDTO]
) -> List[FieldAction]:
    """
    Calculates the diff for Fields within a specific Form.

    Args:
        database_id: The ID of the database containing the form.
        form_id: The ID of the form containing the fields.
        current_fields: List of existing fields in the form.
        desired_fields: List of desired fields for the form.

    Returns:
        List[FieldAction]: A list of field actions.
    """
    actions: List[FieldAction] = []

    matches, deletes, creates = match_resources(
        current=current_fields,
        desired=desired_fields,
        id_getter=lambda f: f.id,
        fallback_key=lambda f: f.code or f.label,  # Use Code, fall back to Label
    )
    for field in deletes:
        actions.append(FieldDeleteAction(origin=ORIGIN, database_id=database_id, form_id=form_id, field_id=field.id))
    for field in creates:
        actions.append(FieldCreateAction(
            origin="reconciler",
            database_id=database_id,
            form_id=form_id,
            field_id=field.id,
            **field.model_dump(exclude={'id'})
        ))
    for current_f, desired_f in matches:
        # Custom comparison logic to ignore databaseId in range
        if _fields_are_different(current_f, desired_f):
            actions.append(FieldUpdateAction(
                origin="reconciler",
                database_id=database_id,
                form_id=form_id,
                field_id=current_f.id,
                old_field=current_f,
                new_field=desired_f
            ))
    return actions


def _fields_are_different(f1: SchemaFieldDTO, f2: SchemaFieldDTO) -> bool:
    """
    Compares two fields while ignoring minor differences like databaseId in range items.
    """
    d1 = f1.model_dump(exclude={'id'})
    d2 = f2.model_dump(exclude={'id'})

    # Normalize range items by removing databaseId if present
    for d in [d1, d2]:
        tp = d.get('type_parameters')
        if tp and tp.get('range'):
            for r in tp['range']:
                if 'databaseId' in r:
                    del r['databaseId']

    return d1 != d2


def generate_record_changes(
        form_id: str,
        current_records: List[Dict[str, Any]],
        desired_records: List[Dict[str, Any]],
        fields_to_ignore: Optional[Set[str]] = None
) -> List[RecordAction]:
    """
    Calculates the diff for Records within a specific Form, handling field-level updates.

    Args:
        form_id: The ID of the form containing the records.
        current_records: List of existing records in the form.
        desired_records: List of desired records for the form.
        fields_to_ignore: A set of field codes to exclude from comparison (e.g. calculated fields).

    Returns:
        List[RecordAction]: A list of record actions.
    """
    actions: List[RecordAction] = []
    ignore_set = fields_to_ignore or set()

    matches, deletes, creates = match_resources(
        current=current_records,
        desired=desired_records,
        id_getter=lambda r: str(r.get("@id")),
        # Records usually don't have a reliable fallback key like "label" unless
        # specifically defined. We disable fallback matching to avoid dangerous
        # data overwrites based on vague similarities.
        fallback_key=lambda r: "",
    )

    for rec in deletes:
        actions.append(RecordDeleteAction(
            origin=ORIGIN,
            form_id=form_id,
            record_id=str(rec.get("@id")),
            parent_record_id=None
        ))
    for rec in creates:
        # Filter out ignored fields and metadata from the creation payload
        filtered_fields = {
            k: v for k, v in rec.items() 
            if k not in ignore_set and not k.startswith("@") and ".@" not in k
        }
        actions.append(RecordCreateAction(
            origin=ORIGIN,
            form_id=form_id,
            record_id="",
            parent_record_id=None,
            fields=filtered_fields
        ))
    for current_r, desired_r in matches:
        for field_code, desired_value in desired_r.items():
            # Check if this field or its base part should be ignored.
            # We must ignore field codes starting with @ (record metadata like @id, @lastEditTime)
            # and nested metadata like CLUSTER.@id.
            base_code = field_code.split('.')[0]
            if field_code in ignore_set or base_code in ignore_set or field_code.startswith("@") or ".@" in field_code:
                continue
                
            current_value = current_r.get(field_code)
            if not _are_values_equal(current_value, desired_value):
                actions.append(RecordUpdateAction(
                    origin=ORIGIN,
                    form_id=form_id,
                    record_id=str(current_r.get("@id")),
                    parent_record_id=None,
                    field_code=field_code,
                    field_value=desired_value,
                    old_field_value=current_value
                ))
    return actions


T = TypeVar("T")

# A unique identifier (empty string means "unset")
Identifier = str

# A fallback key used when ID is missing
FallbackKey = str


def match_resources(
        current: Iterable[T],
        desired: Iterable[T],
        *,
        id_getter: Callable[[T], Identifier],
        fallback_key: Callable[[T], FallbackKey],
) -> Tuple[
    List[Tuple[T, T]],
    List[T],
    List[T],
]:
    """
    Match two collections of resources using a two-phase strategy.

    Matching rules (in order):
      1. Match by ID if the ID is set (non-empty string)
      2. Fallback match by a secondary identifying key (label, code, etc.)

    Guarantees:
      - Each resource is matched at most once
      - ID-based matches always take precedence
      - Fallback matches are skipped if ambiguous
      - Ambiguities are reported via warnings

    Args:
        current: Iterable of existing (materialized) resources.
        desired: Iterable of desired (target) resources.
        id_getter: Function returning the resource ID. Empty string ("") is treated as "ID not set".
        fallback_key: Function returning a secondary identifying key used only when ID-based matching fails.

    Returns:
        matched: List of tuples (current, desired) for resources that were matched.
        deletes: Resources present in `current` but not matched.
        creates: Resources present in `desired` but not matched.
    """
    current_list: List[T] = list(current)
    desired_list: List[T] = list(desired)
    matched: List[Tuple[T, T]] = []
    matched_current_indices = set()
    matched_desired_indices = set()

    # ---- Phase 1: Match by ID ----
    current_by_id: Dict[Identifier, int] = {}
    for i, c in enumerate(current_list):
        ident = id_getter(c)
        if ident:
            current_by_id[ident] = i

    desired_by_id: Dict[Identifier, int] = {}
    for i, d in enumerate(desired_list):
        ident = id_getter(d)
        if ident:
            desired_by_id[ident] = i

    for resource_id, current_idx in current_by_id.items():
        desired_idx = desired_by_id.get(resource_id)
        if desired_idx is not None:
            matched.append((current_list[current_idx], desired_list[desired_idx]))
            matched_current_indices.add(current_idx)
            matched_desired_indices.add(desired_idx)

    unmatched_current_indices = [i for i in range(len(current_list)) if i not in matched_current_indices]
    unmatched_desired_indices = [i for i in range(len(desired_list)) if i not in matched_desired_indices]

    # ---- Phase 2: Match by fallback key ----
    desired_by_fallback: Dict[FallbackKey, List[int]] = {}
    for idx in unmatched_desired_indices:
        d = desired_list[idx]
        key = fallback_key(d)
        desired_by_fallback.setdefault(key, []).append(idx)

    for current_idx in unmatched_current_indices:
        c = current_list[current_idx]
        key = fallback_key(c)
        candidate_indices = desired_by_fallback.get(key, [])
        if len(candidate_indices) == 1:
            desired_idx = candidate_indices[0]
            matched.append((c, desired_list[desired_idx]))
            matched_current_indices.add(current_idx)
            matched_desired_indices.add(desired_idx)
            desired_by_fallback[key].remove(desired_idx)

        elif len(candidate_indices) > 1:
            logging.warning(f"Ambiguous fallback match for key '{key}'.")

    # Re-calculate unmatched based on indices
    final_deletes = [current_list[i] for i in range(len(current_list)) if i not in matched_current_indices]
    final_creates = [desired_list[i] for i in range(len(desired_list)) if i not in matched_desired_indices]

    return matched, final_deletes, final_creates


def _are_values_equal(val1: Any, val2: Any) -> bool:
    """
    Custom equality check to handle ActivityInfo specific quirks
    (e.g., None vs empty string, float vs int, references).
    """
    if val1 == val2:
        return True

    # Handle ActivityInfo references: dict vs "formId:recordId" string
    if isinstance(val1, dict) and isinstance(val2, str):
        if "@id" in val1 and "formId" in val1:
            if f"{val1['formId']}:{val1['@id']}" == val2:
                return True
        elif "@id" in val1:
            if val1["@id"] == val2:
                return True
    
    if isinstance(val1, str) and isinstance(val2, dict):
        if "@id" in val2 and "formId" in val2:
            if f"{val2['formId']}:{val2['@id']}" == val1:
                return True
        elif "@id" in val2:
            if val2["@id"] == val1:
                return True

    # normalize None and empty strings
    v1_norm = "" if val1 is None else val1
    v2_norm = "" if val2 is None else val2
    if v1_norm == v2_norm:
        return True

    return False
