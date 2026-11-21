"""Tiny failure counter on top of the Django cache (DB-backed so all workers share it)."""
from django.core.cache import cache

LIMIT = 5
WINDOW = 15 * 60


def _key(scope: str, ident: str) -> str:
    return f"thr:{scope}:{ident}"


def is_locked(scope: str, ident: str) -> bool:
    return (cache.get(_key(scope, ident)) or 0) >= LIMIT


def register_failure(scope: str, ident: str) -> None:
    key = _key(scope, ident)
    cache.add(key, 0, WINDOW)
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, WINDOW)


def clear(scope: str, ident: str) -> None:
    cache.delete(_key(scope, ident))
