import copy
import functools
import os
from abc import ABC, abstractmethod
from datetime import timedelta
from typing import List, Union, Optional

from pydantic import BaseModel
from temporalio import workflow, activity
from temporalio.common import RetryPolicy

from api import ActivityInfoClient
from api.client import BASE_URL
from blob_store import BlobRef, load_blob, save_blob
from scripts.apicalls import apply_changeset
from scripts.boundaries import materialize_boundary
from scripts.changeset import generate_changeset
from scripts.models import Changeset, ScriptBoundary, SchemaSnapshot
from utils import CaptureLogs


class AIRScriptExecutionParameters(BaseModel):
    database_ids: List[str]
    dry_run: bool


class AIRScriptExecutionResult(BaseModel):
    changeset: Union[BlobRef, Changeset]
    materialized_boundary: Union[BlobRef, SchemaSnapshot]
    logs: List[str]


def script_activity(func):
    """Marks a method as an activity to be registered by AIRScript subclasses."""
    func._is_script_activity = True
    return func


class AIRScript(ABC):
    def __init__(self):
        self.user_confirmed = False
        self._waiting_for_user = False
        self._materialized_boundary: Optional[BlobRef] = None
        self._changeset = None

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        for name in dir(cls):
            try:
                val = getattr(cls, name)
            except Exception:
                continue

            if getattr(val, "_is_script_activity", False):
                if hasattr(val, "__temporal_activity_definition"):
                    continue

                new_name = f"{cls.__name__}_{name}"

                def make_wrapper(func):
                    @functools.wraps(func)
                    async def activity_wrapper(self, *args, **kwargs):
                        return await func(self, *args, **kwargs)

                    return activity_wrapper

                activity_wrapper = make_wrapper(val)

                # Register with Temporal
                activity.defn(name=new_name)(activity_wrapper)

                # Replace on subclass
                setattr(cls, name, activity_wrapper)

            elif hasattr(val, "__temporal_activity_definition"):
                defn = getattr(val, "__temporal_activity_definition")
                if not defn.name.startswith(cls.__name__):
                    new_name = f"{cls.__name__}_{defn.name}"

                    def make_wrapper(func):
                        @functools.wraps(func)
                        async def activity_wrapper(self, *args, **kwargs):
                            return await func(self, *args, **kwargs)

                        return activity_wrapper

                    activity_wrapper = make_wrapper(val)
                    if hasattr(activity_wrapper, "__temporal_activity_definition"):
                        delattr(activity_wrapper, "__temporal_activity_definition")

                    activity.defn(name=new_name)(activity_wrapper)
                    setattr(cls, name, activity_wrapper)

    @workflow.signal
    def user_confirmation(self):
        self.user_confirmed = True

    @workflow.query
    def get_status(self) -> str:
        if self.user_confirmed:
            return "RUNNING"
        if self._waiting_for_user:
            return "WAITING_FOR_USER_CONFIRMATION"
        return "RUNNING"

    @workflow.query
    def get_intermediate_results(self) -> dict:
        return {
            "materialized_boundary": self._materialized_boundary,
            "changeset": self._changeset
        }

    @abstractmethod
    async def get_script_boundary(self, database_ids: List[str]) -> ScriptBoundary:
        pass

    @abstractmethod
    async def get_desired_schema(self, schema: SchemaSnapshot, client: ActivityInfoClient) -> SchemaSnapshot:
        pass

    @script_activity
    async def generate_script_boundary(self, database_ids: List[str]) -> ScriptBoundary:
        return await self.get_script_boundary(database_ids)

    @script_activity
    async def generate_desired_schema(self, materialized_boundary: BlobRef) -> BlobRef:
        boundary_data = await load_blob(materialized_boundary)
        if isinstance(boundary_data, dict):
            boundary = SchemaSnapshot.model_validate(boundary_data)
        else:
            boundary = boundary_data
        schema_copy = copy.deepcopy(boundary)
        async with ActivityInfoClient(BASE_URL, os.getenv("API_TOKEN")) as client:
            desired = await self.get_desired_schema(schema_copy, client)
        return await save_blob(desired)

    @workflow.run
    async def execute(self, parameters: AIRScriptExecutionParameters) -> AIRScriptExecutionResult:
        with CaptureLogs() as log_handler:
            retry_policy = RetryPolicy(maximum_attempts=1)
            timeout = timedelta(minutes=60)
            boundary = await workflow.execute_activity(self.generate_script_boundary, arg=parameters.database_ids,
                                                       retry_policy=retry_policy, start_to_close_timeout=timeout)
            self._materialized_boundary = await workflow.execute_activity(materialize_boundary, arg=boundary,
                                                                          retry_policy=retry_policy,
                                                                          start_to_close_timeout=timeout)
            desired_schema: BlobRef = await workflow.execute_activity(self.generate_desired_schema,
                                                                      arg=self._materialized_boundary,
                                                                      retry_policy=retry_policy,
                                                                      start_to_close_timeout=timeout)
            self._changeset = await workflow.execute_activity(generate_changeset,
                                                              args=[self._materialized_boundary, desired_schema],
                                                              retry_policy=retry_policy, start_to_close_timeout=timeout)

            if parameters.dry_run:
                self._waiting_for_user = True
                await workflow.wait_condition(lambda: self.user_confirmed)
                self._waiting_for_user = False

            if not parameters.dry_run or self.user_confirmed:
                await workflow.execute_activity(apply_changeset, arg=self._changeset, retry_policy=RetryPolicy(
                    maximum_attempts=1
                ), start_to_close_timeout=timeout)
            return AIRScriptExecutionResult(changeset=self._changeset,
                                            materialized_boundary=self._materialized_boundary, logs=log_handler.records)

    async def evaluate_expression(self, expression: str, record: dict, client: ActivityInfoClient):
        """Helper to evaluate an ActivityInfo expression against a record."""
        from parser import ActivityInfoExpression, RecordResolver
        from utils import build_nested_dict

        if not expression:
            return None

        # Clean record and build nested structure
        curr_fields = {k: v for k, v in record.items() if k not in ('_id', '_lastEditTime') and v is not None}
        nested_fields = build_nested_dict(curr_fields)

        resolver = RecordResolver(client, nested_fields)
        parsed_expr = ActivityInfoExpression.parse(expression)
        return await parsed_expr.evaluate(resolver)
