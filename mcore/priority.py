"""Request-local user intent, inherited by spawned card/search refresh tasks."""
from contextlib import contextmanager
from contextvars import ContextVar

interactive = ContextVar('interactive', default=False)
admission_ticket = ContextVar('admission_ticket', default=None)


@contextmanager
def user_work(enabled=True):
    token = interactive.set(enabled)
    try:
        yield
    finally:
        interactive.reset(token)
