"""Undo-journal helpers for web routes (see ``natural20.undo``).

``as_undo_step`` marks a view function as one undoable world mutation:
every state change the handler performs is captured into a single
transaction, so ``POST /undo/last`` (and the ``dm.undo`` MCP tool) can
roll it back. Route order stays intact because the decorator preserves
the view name (Flask endpoint naming).
"""
from __future__ import annotations

from functools import wraps

from natural20 import undo as journal


def as_undo_step(label: str, kind: str = 'dm'):
    """Wrap a Flask view in a named undo transaction."""
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            with journal.transaction(kind=kind, label=label, force=True):
                return view(*args, **kwargs)
        return wrapper
    return decorator
