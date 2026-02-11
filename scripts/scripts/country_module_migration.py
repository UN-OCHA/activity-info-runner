import asyncio
import copy
import logging
from typing import List, Dict

from temporalio import workflow

from api import ActivityInfoClient
from api.models import FormSchema
from parser import ActivityInfoExpression
from parser.ast import Identifier
from parser.rewriter import ExprRewriter
from scripts.models import ScriptBoundary, SchemaSnapshot
from scripts.script import AIRScript, AIRScriptExecutionResult, AIRScriptExecutionParameters

GRM_FOLDER_ID = "cco5ep2ml59l9rg4"
NEW_CRM_DB_ID = "cg6b63rml5ak2uprh"
NEW_CM_DB_ID = "cgratflml5c0ovs2"


class GRMRewriter(ExprRewriter):
    def __init__(self, id_map: Dict[str, str]):
        self.id_map = id_map

    def visit_identifier(self, expr: Identifier) -> Identifier:
        new_parts = list(expr.parts)
        modified = False

        # 1. Map all parts that are in the id_map (Old IDs -> New IDs)
        for i, part in enumerate(expr.parts):
            if part in self.id_map:
                new_parts[i] = self.id_map[part]
                modified = True

        if modified:
            return Identifier(parts=new_parts, originating=expr.originating)

        return expr


# ------ Logic ------

@workflow.defn
class CountryModuleMigration(AIRScript):

    async def get_script_boundary(self, database_ids: List[str]) -> ScriptBoundary:
        database_ids.append(NEW_CM_DB_ID)
        builder = ScriptBoundary.builder().select_databases(database_ids).form(label_regex="(?s).*").exclude_folder(
            folder_id=GRM_FOLDER_ID).with_fields(
            code_regex="(?s).*").with_all_records()

        return builder.build()

    async def get_desired_schema(self, materialized_boundary: SchemaSnapshot,
                                 client: ActivityInfoClient) -> SchemaSnapshot:

        # Optimization: Fetch New central GRM DB Tree & Schemas once
        new_tree = await client.api.get_database_tree(NEW_CRM_DB_ID)
        new_form_ids = [res.id for res in new_tree.resources if res.type == 'FORM']
        new_schema_tasks = [client.api.get_form_schema(fid) for fid in new_form_ids]
        new_schemas: List[FormSchema] = await asyncio.gather(*new_schema_tasks, return_exceptions=True)
        new_schemas = [s for s in new_schemas if not isinstance(s, Exception)]
        new_forms_by_label = {f.label: f for f in new_schemas}

        desired_databases = []

        # Find or create the target database object
        target_db = None
        for db in materialized_boundary.databases:
            if db.databaseId == NEW_CM_DB_ID:
                target_db = copy.deepcopy(db)
                break

        source_databases = [
            db for db in materialized_boundary.databases
            if db.databaseId != NEW_CM_DB_ID
        ]

        if not target_db:
            if source_databases:
                target_db = copy.deepcopy(source_databases[0])
                target_db.databaseId = NEW_CM_DB_ID
            else:
                return SchemaSnapshot(databases=[])

            if source_databases:
                original_db = source_databases[0]
                db = copy.deepcopy(original_db)
                db.databaseId = NEW_CM_DB_ID
                source_list = [original_db]
            else:
                source_list = []
                if target_db:
                    desired_databases.append(target_db)
                return SchemaSnapshot(databases=desired_databases)

        else:
            # Legacy mode: Each source gets a new target
            source_list = source_databases

        for original_db in source_list:
            # Keep original source in desired state so it isn't deleted!
            desired_databases.append(original_db)

            # Replicate source into target
            db = copy.deepcopy(original_db)
            db.databaseId = NEW_CM_DB_ID
            if target_db:
                db.label = target_db.label
                db.description = target_db.description

            # 1. Identify local GRM resources in this database
            tree = await client.api.get_database_tree(original_db.databaseId)
            from collections import defaultdict
            children_map = defaultdict(list)
            for res in tree.resources:
                if res.parentId:
                    children_map[res.parentId].append(res)

            grm_resource_ids = set()
            queue = [GRM_FOLDER_ID]
            while queue:
                current_folder_id = queue.pop(0)
                if current_folder_id in children_map:
                    for child in children_map[current_folder_id]:
                        grm_resource_ids.add(child.id)
                        queue.append(child.id)

            # 1b. Build ID Map
            # id_map will store Source ID -> Target ID
            id_map = {}
            
            # Map GRM resources to the NEW central database
            old_grm_schema_tasks = [client.api.get_form_schema(fid) for fid in grm_resource_ids if any(r.id == fid and r.type == 'FORM' for r in tree.resources)]
            old_grm_schemas: List[FormSchema] = await asyncio.gather(*old_grm_schema_tasks, return_exceptions=True)
            old_grm_schemas = [s for s in old_grm_schemas if not isinstance(s, Exception)]

            for old_form in old_grm_schemas:
                if old_form.label in new_forms_by_label:
                    new_form = new_forms_by_label[old_form.label]
                    id_map[old_form.id] = new_form.id
                    new_fields_by_label = {f.label: f for f in new_form.elements}
                    for old_field in old_form.elements:
                        if old_field.label in new_fields_by_label:
                            id_map[old_field.id] = new_fields_by_label[old_field.label].id

            # Map CM resources to the existing target database (if it exists)
            target_resources_by_label = {}
            if target_db:
                for f in target_db.forms:
                    target_resources_by_label[f.label] = f
                for f in target_db.folders:
                    target_resources_by_label[f.label] = f

            for old_folder in original_db.folders:
                if old_folder.label in target_resources_by_label:
                    id_map[old_folder.id] = target_resources_by_label[old_folder.label].id
            for old_form in original_db.forms:
                if old_form.label in target_resources_by_label:
                    target_res = target_resources_by_label[old_form.label]
                    id_map[old_form.id] = target_res.id
                    
                    # Also map field IDs for this form
                    if hasattr(target_res, 'fields'):
                        target_fields_by_label = {f.label: f for f in target_res.fields}
                        for old_field in old_form.fields:
                            if old_field.label in target_fields_by_label:
                                id_map[old_field.id] = target_fields_by_label[old_field.label].id

            # 2. Setup Rewriter
            rewriter = GRMRewriter(id_map)

            # 3. Transform Resources
            def remap_resource(res):
                res.databaseId = NEW_CM_DB_ID
                
                # Update ID if we have a match in the target
                if res.id in id_map:
                    target_res = target_resources_by_label.get(res.label)
                    # Important: if this resource already exists in target,
                    # we should ideally preserve its target parentId to avoid moves
                    if target_res:
                        res.parentId = target_res.parentId
                    res.id = id_map[res.id]
                
                # Remap Parent ID
                if res.parentId == original_db.databaseId:
                    res.parentId = None
                elif res.parentId in id_map:
                    res.parentId = id_map[res.parentId]
                # If parentId is still an old ID not in map, it might be a folder we aren't migrating 
                # or a DB-level resource. We keep it as is and let the changeset generator handle it 
                # (it will likely fail or create a new resource if the ID doesn't exist in target).

            for folder in db.folders:
                remap_resource(folder)

            for form in db.forms:
                remap_resource(form)

                for field in form.fields:
                    def safe_rewrite(formula: str, context: str) -> str:
                        if not formula:
                            return formula
                        try:
                            expr = ActivityInfoExpression.parse(formula)
                            new_ast = rewriter.rewrite(expr._expr)
                            if new_ast is not expr._expr:
                                return new_ast.to_string()
                        except Exception as e:
                            logging.error(f"Failed to rewrite {context} for field {form.label}.{field.label}: {e}")
                        return formula

                    if field.type_parameters:
                        if field.type_parameters.formula:
                            field.type_parameters.formula = safe_rewrite(field.type_parameters.formula, "formula")
                        if field.type_parameters.prefix_formula:
                            field.type_parameters.prefix_formula = safe_rewrite(field.type_parameters.prefix_formula,
                                                                                "prefix_formula")

                    if field.relevance_condition:
                        field.relevance_condition = safe_rewrite(field.relevance_condition, "relevance_condition")

                    if field.validation_condition:
                        field.validation_condition = safe_rewrite(field.validation_condition, "validation_condition")

                    # Update Reference Fields (Range)
                    if field.type in ('reference',
                                      'multiselectreference') and field.type_parameters and field.type_parameters.range:
                        for range_item in field.type_parameters.range:
                            target_form_id = range_item.get('formId')
                            if target_form_id and target_form_id in grm_resource_ids:
                                range_item['databaseId'] = NEW_CRM_DB_ID
                                if target_form_id in id_map:
                                    range_item['formId'] = id_map[target_form_id]
                            elif target_form_id and target_form_id in id_map:
                                # Local reference being migrated
                                range_item['databaseId'] = NEW_CM_DB_ID
                                range_item['formId'] = id_map[target_form_id]

            desired_databases.append(db)

        return SchemaSnapshot(databases=desired_databases)

    @workflow.run
    async def execute(self, parameters: AIRScriptExecutionParameters) -> AIRScriptExecutionResult:
        return await super().execute(parameters)