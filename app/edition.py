"""Two versions of the product run from this code, side by side, each with its own tables.

core  at /       the first version, with a 12-clause appetite guide
full  at /full   everything in core, plus one history per business and a much fuller guide

Which one a request belongs to is decided once, from the address, and read here by everything else.
"""
from contextvars import ContextVar

PREFIX = "/full"
_now: ContextVar[str] = ContextVar("edition", default="core")


def full() -> bool:
    return _now.get() == "full"


def base() -> str:
    """What every link on a page starts with."""
    return PREFIX if full() else ""


def space() -> str:
    return "tarnfield_full" if full() else "tarnfield"


def ref_prefix() -> str:
    return "TCF" if full() else "TCI"


class use:
    """with use("full"): ...  for tests and for work outside a request."""

    def __init__(self, name: str):
        self.name = name

    def __enter__(self):
        self.token = _now.set(self.name)

    def __exit__(self, *_):
        _now.reset(self.token)


class Middleware:
    """Takes /full off the address, so that every route is written once."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        is_full = path == PREFIX or path.startswith(PREFIX + "/")
        if is_full:
            scope = {**scope, "path": path[len(PREFIX):] or "/", "raw_path": (scope.get("raw_path") or path.encode())[len(PREFIX):] or b"/"}
        token = _now.set("full" if is_full else "core")
        try:
            await self.app(scope, receive, send)
        finally:
            _now.reset(token)
