import json
import os
import pickle
import uuid
from typing import Any, Union

import aiofiles
from pydantic import BaseModel

BLOB_STORE_PATH = os.getenv("BLOB_STORE_PATH", ".blobs")


class BlobRef(BaseModel):
    ref_id: str
    path: str
    encoding: str = "pickle"  # "pickle" or "json"


async def save_blob(data: Any) -> BlobRef:
    """
    Saves data to the blob store and returns a reference.
    """
    # Ensure directory exists (in case it wasn't mounted or local dev)
    os.makedirs(BLOB_STORE_PATH, exist_ok=True)

    ref_id = str(uuid.uuid4())

    if isinstance(data, BaseModel):
        file_path = os.path.join(BLOB_STORE_PATH, f"{ref_id}.json")
        async with aiofiles.open(file_path, "w") as f:
            await f.write(data.model_dump_json())
        return BlobRef(ref_id=ref_id, path=file_path, encoding="json")
    else:
        file_path = os.path.join(BLOB_STORE_PATH, f"{ref_id}.pkl")
        async with aiofiles.open(file_path, "wb") as f:
            await f.write(pickle.dumps(data))
        return BlobRef(ref_id=ref_id, path=file_path, encoding="pickle")


async def load_blob(ref: Union[BlobRef, Any]) -> Any:
    """
    Loads data from a BlobRef. If input is not a BlobRef, returns it as is.
    """
    if isinstance(ref, BlobRef):
        if ref.encoding == "json":
            async with aiofiles.open(ref.path, "r") as f:
                return json.loads(await f.read())  # Returns dict, caller must validate if needed
        else:
            async with aiofiles.open(ref.path, "rb") as f:
                return pickle.loads(await f.read())

    # Check if it's a dict that looks like a BlobRef (serialization artifact)
    if isinstance(ref, dict) and 'ref_id' in ref and 'path' in ref:
        # Handle legacy/dict refs (assume pickle if encoding missing)
        encoding = ref.get("encoding", "pickle")
        if encoding == "json":
            async with aiofiles.open(ref['path'], "r") as f:
                return json.loads(await f.read())
        else:
            async with aiofiles.open(ref['path'], "rb") as f:
                return pickle.loads(await f.read())

    return ref
