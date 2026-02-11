import logging
import time
from dataclasses import dataclass, asdict
from typing import List, Optional, Dict

import requests  # type: ignore[import-untyped]

BASE_URL = "https://www.activityinfo.org/resources"
HEADERS = {"Authorization": "Bearer 37defceb2b2dc9a27f1674ec12aff2a1"}


@dataclass
class Resource:
    """
    Represents a simplified ActivityInfo resource (Folder or Form).

    Attributes:
        id (str): The unique identifier of the resource (CUID).
        parentId (Optional[str]): The ID of the parent resource, or None if it's a root resource.
        label (str): The display name of the resource.
        type (str): The type of resource (e.g., 'FOLDER', 'FORM').
        visibility (str): The visibility setting (e.g., 'PRIVATE', 'SHARED').
    """
    id: str
    parentId: Optional[str]
    label: str
    type: str
    visibility: str


def get_descendants(resources: List[Resource], root_id: str) -> List[Resource]:
    """
    Retrieves a root resource and all its recursive descendants (children, grandchildren, etc.)
    from a flat list of resources.

    This function builds an adjacency map for O(N) complexity and uses a Breadth-First Search (BFS)
    approach to flatten the tree structure.

    Args:
        resources (List[Resource]): The complete list of resources from the database.
        root_id (str): The ID of the specific folder/resource to extract.

    Returns:
        List[Resource]: A list starting with the root resource, followed by all its descendants
        ordered by depth (parents before children).

    Raises:
        StopIteration: If the root_id is not found in the resources list.
    """
    children: Dict[Optional[str], List[Resource]] = {}
    # Find the root object first
    root = next(r for r in resources if r.id == root_id)

    # Build an adjacency map: Parent ID -> List of Children
    for r in resources:
        children.setdefault(r.parentId, []).append(r)

    # BFS Traversal
    res, queue = [root], [root_id]
    for cid in queue:
        items = children.get(cid, [])
        res.extend(items)
        queue.extend(i.id for i in items)

    return res


def sync_resources(resources: List[Resource], target_db: str, root_id: str):
    """
    Replicates the folder structure, relocates forms, and updates form parents.
    """
    # 1. Prepare Folder Updates
    # We filter for folders to establish the skeleton first
    folders = [asdict(r) for r in resources if r.type == "FOLDER"]
    for f in folders:
        # Re-parent the root folder to the new database root
        if f['id'] == root_id:
            f['parentId'] = target_db

    # Batch create/update folders in the target database
    # This ensures the destination parents exist before we move forms into them
    f_res = requests.post(
        f"{BASE_URL}/databases/{target_db}",
        json={"resourceUpdates": folders},
        headers=HEADERS
    )
    if not f_res.ok:
        return logging.error(f"Folders failed: {f_res.text}")

    # Brief pause to ensure folder consistency
    time.sleep(1)

    # 2. Relocate Forms Individually
    forms = [r for r in resources if r.type == "FORM"]
    for form in forms:
        # This endpoint changes the database ownership
        res = requests.post(
            f"{BASE_URL}/form/{form.id}/database",
            json={"databaseId": target_db},
            headers=HEADERS
        )
        if not res.ok:
            logging.error(f"Form move failed for {form.id}: {res.text}")

    # 3. Update Form Parent IDs (The New Step)
    # Now that forms are in the target DB, we must apply their parentId
    # so they sit inside the correct (newly moved) folders.
    form_updates = []
    for form in forms:
        f_dict = asdict(form)
        # Handle edge case where a Form might be the root object being moved
        if f_dict['id'] == root_id:
            f_dict['parentId'] = target_db
        form_updates.append(f_dict)

    if form_updates:
        update_res = requests.post(
            f"{BASE_URL}/databases/{target_db}",
            json={"resourceUpdates": form_updates},
            headers=HEADERS
        )
        if not update_res.ok:
            logging.error(f"Form parent updates failed: {update_res.text}")

    logging.info("Migration complete.")
    return None


def main(origin_db: str, target_db: str, root_id: str):
    """
    Orchestrates the migration of a folder tree from an origin database to a target database.

    Args:
        origin_db (str): The ID of the source database.
        target_db (str): The ID of the destination database.
        root_id (str): The ID of the specific folder to move.
    """
    # Fetch the full tree of the origin database
    data = requests.get(f"{BASE_URL}/databases/{origin_db}", headers=HEADERS).json()

    # specific comprehension to safely parse API response into Resource objects
    tree = [Resource(**{k: v for k, v in r.items() if k in Resource.__annotations__})
            for r in data.get('resources', [])]

    # Filter for just the branch we want to move
    descendants = get_descendants(tree, root_id)

    # Execute the move
    sync_resources(descendants, target_db, root_id)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    main("cioib0gml59gnfjk", "cgratflml5c0ovs2", "c1giexyml59lcjo5")
