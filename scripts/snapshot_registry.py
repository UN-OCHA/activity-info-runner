import json
import os
from datetime import datetime
from typing import List, Optional

import aiofiles
from pydantic import BaseModel

from blob_store import BlobRef

SNAPSHOT_REGISTRY_PATH = os.getenv("SNAPSHOT_REGISTRY_PATH", "snapshots.json")

class SnapshotMetadata(BaseModel):
    id: str
    database_id: str
    database_label: str
    timestamp: str
    blob_ref: BlobRef
    description: Optional[str] = None

class SnapshotRegistry:
    @staticmethod
    async def load() -> List[SnapshotMetadata]:
        if not os.path.exists(SNAPSHOT_REGISTRY_PATH):
            return []
        async with aiofiles.open(SNAPSHOT_REGISTRY_PATH, "r") as f:
            content = await f.read()
            if not content:
                return []
            data = json.loads(content)
            return [SnapshotMetadata(**item) for item in data]

    @staticmethod
    async def save(entry: SnapshotMetadata):
        snapshots = await SnapshotRegistry.load()
        snapshots.append(entry)
        async with aiofiles.open(SNAPSHOT_REGISTRY_PATH, "w") as f:
            await f.write(json.dumps([s.model_dump() for s in snapshots], indent=2))

    @staticmethod
    async def get(snapshot_id: str) -> Optional[SnapshotMetadata]:
        snapshots = await SnapshotRegistry.load()
        for s in snapshots:
            if s.id == snapshot_id:
                return s
        return None

    @staticmethod
    async def delete(snapshot_id: str):
        snapshots = await SnapshotRegistry.load()
        snapshots = [s for s in snapshots if s.id != snapshot_id]
        async with aiofiles.open(SNAPSHOT_REGISTRY_PATH, "w") as f:
            await f.write(json.dumps([s.model_dump() for s in snapshots], indent=2))
