import json
from functools import wraps
from typing import Optional, Type, Any
from pydantic import BaseModel

def instance_cache(model: Optional[Type[BaseModel]] = None):
    """
    Decorator for async methods that caches results in the instance (self._instance_cache).
    This ensures caching works within the lifespan of the client instance (per-run),
    but starts fresh when a new client is created (new run).
    """
    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            self = args[0]
            # Initialize cache dict on the instance if it doesn't exist
            if not hasattr(self, "_instance_cache"):
                self._instance_cache = {}
            
            bypass_cache = kwargs.pop("_bypass_cache", False)
            
            # Generate a cache key based on function name and arguments
            # args[1:] skips 'self'
            key_args = [str(a) for a in args[1:]]
            key_kwargs = {k: str(v) for k, v in kwargs.items()}
            cache_key = (
                f"{func.__name__}:"
                f"{json.dumps(key_args)}:"
                f"{json.dumps(key_kwargs, sort_keys=True)}"
            )

            # 1. Check Cache
            if not bypass_cache:
                if cache_key in self._instance_cache:
                    result = self._instance_cache[cache_key]
                    # We assume stored objects are immutable enough for this use case,
                    # or that we want to return the exact same instance to save memory.
                    return result

            # 2. Call Actual Function
            result = await func(*args, **kwargs)

            # 3. Store in Cache
            if not bypass_cache:
                # Store the result directly (no need to serialize/deserialize for memory cache)
                self._instance_cache[cache_key] = result
            
            return result
        return wrapper
    return decorator
