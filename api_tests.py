import asyncio
import os

from cuid2 import Cuid
from dotenv import load_dotenv

from api import ActivityInfoClient
from api.client import BASE_URL
from api.models import UpdateDatabaseDTO, FormSchema, AddFormDTO
from scripts.dtos import FieldTypeParametersUpdateDTO, FieldType, SchemaFieldDTO, DatabaseTreeResourceVisibility, \
    DatabaseTreeResourceType


async def main():
    load_dotenv()
    client = ActivityInfoClient(BASE_URL, os.getenv("API_TOKEN"))
    cuid_gen = Cuid(length=16)
    id = cuid_gen.generate()
    DB_ID = "cioib0gml59gnfjk"
    await client.api.add_form(AddFormDTO(
        formClass=AddFormDTO.FormClass(
            databaseId=DB_ID,
            label="Test form",
            schemaVersion=1,
            elements=[
                SchemaFieldDTO(
                    id=cuid_gen.generate(),
                    label="Test field",
                    required=True,
                    typeParameters=FieldTypeParametersUpdateDTO(),
                    type=FieldType.FREE_TEXT,
                    code="TFIELD",
                    key=True,
                    relevanceCondition="",
                    validationCondition=""
                )
            ],
            id=id,
            parentFormId=None
        ),
        formResource=AddFormDTO.FormResource(
            id=id,
            type=DatabaseTreeResourceType.FORM,
            visibility=DatabaseTreeResourceVisibility.PRIVATE,
            label="Test form",
            parentId="c1giexyml59lcjo5"
        )
    ))
    await client.api.update_form_schema(FormSchema(
        id=id,
        databaseId=DB_ID,
        parentFormId=None,
        schemaVersion=2,
        label="Test form (updated)",
        elements=[
            SchemaFieldDTO(
                id=cuid_gen.generate(),
                label="Test field (updated)",
                required=True,
                typeParameters=FieldTypeParametersUpdateDTO(),
                type=FieldType.FREE_TEXT,
                code="TFIELD",
                key=True,
                relevanceCondition="",
                validationCondition=""
            )
        ]
    ))
    await client.api.update_database(DB_ID, UpdateDatabaseDTO(
        resourceDeletions=[id],
        resourceUpdates=[]
    ))


if __name__ == '__main__':
    asyncio.get_event_loop().run_until_complete(main())
