import logging
import os
from typing import List, cast, Dict, Union, Any

from cuid2 import Cuid
from temporalio import activity

from api import ActivityInfoClient
from api.client import BASE_URL
from api.models import AddFormDTO, Resource, UpdateDatabaseDTO
from blob_store import BlobRef, load_blob
from scripts.dtos import DatabaseTreeResourceType, DatabaseTreeResourceVisibility, RecordUpdateDTO, SchemaFieldDTO
from scripts.models import Changeset, ResourceCreateAction, ResourceUpdateAction, FieldCreateAction, \
    FieldUpdateAction, \
    FieldDeleteAction, RecordCreateAction, RecordUpdateAction, RecordDeleteAction


def format_value(value: Any) -> Any:
    """Formats a value for the ActivityInfo API, handling references and subforms."""
    if isinstance(value, dict):
        if "@id" in value:
            # It's a reference. ActivityInfo expects "parentRecordId:recordId"
            # Based on the user's example: "cmw3ga0ml5ak2uqrk:cpeh9t7ml59nszcb"
            form_id = value.get("formId")
            record_id = value.get("@id")
            if form_id and record_id:
                return f"{form_id}:{record_id}"
            return record_id
        
        # If the value is a dict without @id but has a sub-field that is a reference,
        # or if it's an expanded reference without @id but with other identifying info,
        # we might need to handle it. But standard ActivityInfo references usually have @id.
        return value
    return value


def collect_elements(elements: List[SchemaFieldDTO]) -> List[SchemaFieldDTO]:
    """Recursively collects all elements from a potentially nested schema (e.g. sections)."""
    all_elements = []
    for el in elements:
        all_elements.append(el)
        if el.elements:
            all_elements.extend(collect_elements(el.elements))
    return all_elements


@activity.defn
async def apply_changeset(changeset: Union[BlobRef, Changeset]):
    # Load blob data
    data = await load_blob(changeset)
    logging.info(f"Raw blob data type: {type(data)}")
    if isinstance(data, dict):
        logging.info(f"Raw blob data keys: {data.keys()}")
        if "record_actions" in data:
            logging.info(f"Raw record actions count: {len(data['record_actions'])}")
        changeset = Changeset.model_validate(data)
    else:
        changeset = data

    assert isinstance(changeset, Changeset)
    logging.info(f"Loaded changeset record actions count: {len(changeset.record_actions)}")

    client = ActivityInfoClient(BASE_URL, os.getenv("API_TOKEN"))
    cuid_gen = Cuid(length=16)
    resource_updates: Dict[str, List[Resource]] = {}  # db id -> [resource]
    resource_deletions: Dict[str, str] = {}  # res id -> db id

    print(f"CHANGESET LEN: {len(changeset)}")
    print(f"DB Actions: {len(changeset.database_actions)}")
    print(f"Resource Actions: {len(changeset.resource_actions)}")
    print(f"Field Actions: {len(changeset.field_actions)}")
    print(f"Record Actions: {len(changeset.record_actions)}")

    # ------ Database actions ------

    for _ in changeset.database_actions:
        logging.warning(f"Apply step does not support database changes yet!")

    # ------ Resource actions (Forms and Folders) ------

    for resource_change in changeset.resource_actions:
        if resource_change.TYPE == "CREATE":
            resource_change = cast(ResourceCreateAction, resource_change)
            rid = cuid_gen.generate()
            if resource_change.resource_type == DatabaseTreeResourceType.FORM:
                await client.api.add_form(AddFormDTO(
                    formResource=AddFormDTO.FormResource(
                        id=rid,
                        parentId=resource_change.parent_id,
                        label=resource_change.label,
                        visibility=DatabaseTreeResourceVisibility.PRIVATE,
                        type=DatabaseTreeResourceType.FORM,
                    ),
                    formClass=AddFormDTO.FormClass(
                        id=rid,
                        label=resource_change.label,
                        parentFormId=None,
                        databaseId=resource_change.database_id,
                        schemaVersion=1,
                        elements=[]
                    ),
                ))
            else:  # FOLDER
                res = Resource(
                    id=rid,
                    label=resource_change.label,
                    parentId=resource_change.parent_id,
                    type=DatabaseTreeResourceType.FOLDER,
                    visibility=DatabaseTreeResourceVisibility.PRIVATE,
                )
                if resource_change.database_id in resource_updates.keys():
                    resource_updates[resource_change.database_id].append(res)
                else:
                    resource_updates[resource_change.database_id] = [res]

        elif resource_change.TYPE == "UPDATE":
            resource_change = cast(ResourceUpdateAction, resource_change)
            res = Resource(
                id=resource_change.resource_id,
                label=resource_change.new_label,
                parentId=resource_change.parent_id,
                type=resource_change.resource_type,
                visibility=DatabaseTreeResourceVisibility.PRIVATE,
            )
            if resource_change.database_id in resource_updates.keys():
                resource_updates[resource_change.database_id].append(res)
            else:
                resource_updates[resource_change.database_id] = [res]
        else:  # DELETE
            resource_deletions[resource_change.resource_id] = resource_change.database_id

    # ------ Field actions ------

    form_ids = set([a.form_id for a in changeset.field_actions])
    for form_id in form_ids:
        actions = [a for a in changeset.field_actions if a.form_id == form_id]
        schema = await client.api.get_form_schema(form_id)

        # Track codes we've processed/added to avoid duplicates within the changeset itself 
        # (though changeset generator shouldn't produce dupes, safety first)
        processed_codes = set(el.code for el in schema.elements)

        for action in actions:
            if action.TYPE == "CREATE":
                form_action = cast(FieldCreateAction, action)

                if form_action.code in processed_codes:
                    logging.warning(f"Skipping creation of field {form_action.code} in form {form_id}: already exists.")
                    continue

                id = cuid_gen.generate()
                form_action.id = id
                schema.elements.append(form_action)
                processed_codes.add(form_action.code)

            elif action.TYPE == "UPDATE":
                form_action = cast(FieldUpdateAction, action)
                for i, el in enumerate(schema.elements):
                    if el.code == form_action.old_field.code:
                        schema.elements[i] = form_action.new_field
                        # If code changed, update tracked codes
                        if form_action.old_field.code != form_action.new_field.code:
                            if form_action.old_field.code in processed_codes:
                                processed_codes.remove(form_action.old_field.code)
                            processed_codes.add(form_action.new_field.code)
                        break
            else:  # DELETE
                form_action = cast(FieldDeleteAction, action)
                schema.elements = [
                    el for el in schema.elements
                    if el.id != form_action.field_id
                ]

        await client.api.update_form_schema(schema)

    # ------ Record actions ------

    form_ids = set([a.form_id for a in changeset.record_actions])
    for form_id in form_ids:
        actions = [a for a in changeset.record_actions if a.form_id == form_id]

        # Fetch schema to map identifiers (ID, Code, Label) to IDs
        schema = await client.api.get_form_schema(form_id)
        all_elements = collect_elements(schema.elements)

        # Build a robust mapping: ID -> ID, Code -> ID, Label -> ID
        id_map: Dict[str, str] = {el.id: el.id for el in all_elements}
        for el in all_elements:
            if el.code:
                id_map[el.code] = el.id
            if el.label and el.label not in id_map:
                id_map[el.label] = el.id

        logging.info(f"Built ID map for form {form_id} with {len(id_map)} entries")
        logging.debug(f"ID map keys: {list(id_map.keys())}")

        read_only_ids = set(
            el.id for el in all_elements
            if el.type in ("calculated", "serial")
        )

        creates: List[RecordCreateAction] = [cast(RecordCreateAction, a) for a in actions if a.TYPE == "CREATE"]
        deletes: List[RecordDeleteAction] = [cast(RecordDeleteAction, a) for a in actions if a.TYPE == "DELETE"]
        updates: List[RecordUpdateAction] = [cast(RecordUpdateAction, a) for a in actions if a.TYPE == "UPDATE"]

        final_changes: List[RecordUpdateDTO] = []

        # 1. Process Creates
        for action in creates:
            rec_id = action.record_id or cuid_gen.generate()
            fields_by_id = {}
            for key, val in action.fields.items():
                fid = id_map.get(key)
                if fid:
                    if fid not in read_only_ids:
                        fields_by_id[fid] = format_value(val)
                    else:
                        logging.debug(f"Skipping read-only field {key} ({fid}) in form {form_id}")
                else:
                    logging.warning(f"Unknown field {key} in form {form_id}")

            final_changes.append(RecordUpdateDTO(
                formId=form_id,
                recordId=rec_id,
                parentRecordId=action.parent_record_id,
                fields=fields_by_id
            ))

        # 2. Process Updates (Grouped by record)
        record_ids_to_update = set(a.record_id for a in updates)
        for rid in record_ids_to_update:
            record_actions = [a for a in updates if a.record_id == rid]
            parent_record_id = record_actions[0].parent_record_id

            fields_by_id = {}
            for action in record_actions:
                fid = id_map.get(action.field_code)
                if fid:
                    if fid not in read_only_ids:
                        fields_by_id[fid] = format_value(action.field_value)
                    else:
                        logging.debug(f"Skipping read-only field {action.field_code} ({fid}) in form {form_id}")
                else:
                    logging.warning(f"Unknown field {action.field_code} in form {form_id}")

            if fields_by_id:
                final_changes.append(RecordUpdateDTO(
                    formId=form_id,
                    recordId=rid,
                    parentRecordId=parent_record_id,
                    fields=fields_by_id
                ))

        # 3. Process Deletes
        for action in deletes:
            final_changes.append(RecordUpdateDTO(
                formId=form_id,
                recordId=action.record_id,
                parentRecordId=action.parent_record_id,
                deleted=True,
                fields={}
            ))

        if final_changes:
            logging.info(f"Applying {len(final_changes)} record changes to form {form_id}")
            await client.api.update_form_records(final_changes)
        else:
            logging.warning(f"No changes to apply for form {form_id}")

    if len(resource_updates) > 0 or len(resource_deletions) > 0:
        db_ids = set(resource_updates.keys()).union(set(resource_deletions.values()))
        for db_id in db_ids:
            updates_for_db = resource_updates.get(db_id, [])
            deletions_for_db = [
                res_id
                for res_id, target_db in resource_deletions.items()
                if target_db == db_id
            ]
            await client.api.update_database(db_id, UpdateDatabaseDTO(
                resourceUpdates=updates_for_db,
                resourceDeletions=deletions_for_db,
            ))
