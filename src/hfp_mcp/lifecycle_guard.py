"""Hold the shared lifecycle admission fence around runtime side effects."""
from functools import wraps
import inspect

from .management_gate import ManagementDisabled, admission


def managed_action(function=None, *, quiet=False):
    def decorate(target):
        if inspect.iscoroutinefunction(target):
            @wraps(target)
            async def asynchronous(*args, **kwargs):
                try:
                    with admission():
                        return await target(*args, **kwargs)
                except ManagementDisabled:
                    if quiet:
                        return None
                    raise
            return asynchronous
        @wraps(target)
        def synchronous(*args, **kwargs):
            try:
                with admission():
                    return target(*args, **kwargs)
            except ManagementDisabled:
                if quiet:
                    return None
                raise
        return synchronous
    return decorate(function) if function is not None else decorate
