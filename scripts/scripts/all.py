import importlib
import inspect
import pkgutil

from aiocache import cached

import scripts.scripts as script_package
from scripts.apicalls import apply_changeset
from scripts.boundaries import materialize_boundary
from scripts.changeset import generate_changeset
from scripts.script import AIRScript


@cached()
async def get_scripts():
    """
    Return a list of all AIRScript subclasses.
    """
    subclasses = []
    for loader, module_name, is_pkg in pkgutil.iter_modules(script_package.__path__):
        full_module_name = f'scripts.scripts.{module_name}'
        module = importlib.import_module(full_module_name)
        for name, obj in inspect.getmembers(module, inspect.isclass):
            if inspect.isclass(obj) and issubclass(obj, AIRScript) and obj is not AIRScript:
                subclasses.append(obj)
    return subclasses


async def get_all_workflows():
    """
    Return a list of all Temporal workflows (AIRScript and others).
    """
    workflows = []
    for loader, module_name, is_pkg in pkgutil.iter_modules(script_package.__path__):
        full_module_name = f'scripts.scripts.{module_name}'
        module = importlib.import_module(full_module_name)
        for name, obj in inspect.getmembers(module, inspect.isclass):
            if (inspect.isclass(obj) and issubclass(obj, AIRScript) and obj is not AIRScript) or \
               (hasattr(obj, "__temporal_workflow_definition")):
                workflows.append(obj)
    return workflows


def get_script_activities(cls):
    """
    Return a list of Temporal activity method names for the given AIRScript subclass.
    Includes inherited methods.
    """
    activities = []
    try:
        instance = cls()
    except Exception:
        # Not an AIRScript or constructor requires args
        return []
        
    # Loop over all attributes in the class and base classes
    for name in dir(cls):
        # Get the unbound function from the class (could be inherited)
        method = getattr(instance, name, None)
        if callable(method):
            # Temporal decorator sets __temporal_activity_definition on the original function
            # Check both function and underlying __func__ for methods
            if getattr(method, "__temporal_activity_definition", None) or getattr(getattr(method, "__func__", None),
                                                                                  "__temporal_activity_definition",
                                                                                  None):
                activities.append(method)
    return activities


async def get_activities():
    """
    Returns a list of Temporal activity methods for all AIRScript subclasses and standalone activities.
    """
    from scripts.scripts.snapshots import register_snapshot_activity, get_snapshot_metadata_activity, prepare_restoration_desired_schema_activity
    
    # Initialize with generic scripts Gen1 and Gen2
    all_activities = [materialize_boundary, generate_changeset, apply_changeset, register_snapshot_activity, get_snapshot_metadata_activity, prepare_restoration_desired_schema_activity]
    for cls in await get_scripts():
        if inspect.isclass(cls) and issubclass(cls, AIRScript):
            all_activities.extend(get_script_activities(cls))
    return all_activities
