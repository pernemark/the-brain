"""How a guard decides on a ``BaseException`` an adapter or a connector raised (M02-12 9).

The guards (``CheckedConnector`` and the rebuild in ``brain.core.connector_rebuild``, the
connector registry, ``brain.core.identity.authenticate`` and ``map_principals``) catch every
``BaseException`` and ask :func:`propagates`. If it answers False, the guard raises its own
fixed-text error outside the ``except`` block; if True, it re-raises the same object.

- An ``Exception`` (an ``ExceptionGroup`` included: it can hold only ``Exception`` s) never
  propagates.
- A ``CancelledError``, ``KeyboardInterrupt`` or ``SystemExit``, bare, always propagates:
  cancellation and interpreter exits are never swallowed.
- Any other ``BaseException`` (a custom subclass, ``GeneratorExit``, a ``BaseExceptionGroup``)
  propagates if (i) it is a group that holds a ``KeyboardInterrupt`` or ``SystemExit`` at any
  depth, or (ii) the surrounding task is being cancelled (``cancelling`` above 0), since
  converting it could swallow a cancellation such as a worker shutdown. Otherwise it gets the
  guard's fixed answer: its time-out answer if its own time-out fired (iii), else its fixed-text
  error (iv). In every guard here both have the same text, and the same class but for
  ``authenticate``, whose time-out answer is ``AuthenticationUndecided``.

Classes are read from the real type (``issubclass(type(exc), ...)``), never with ``isinstance``,
which a lying ``__class__`` property can fool. A group's members are read with the base class's
own accessor (``BaseExceptionGroup.exceptions``), never through the group's ``exceptions``,
``split``, ``subgroup`` or ``derive``, which a subclass can override. If that walk fails or does
not end within :data:`MAX_WALK` members, rule (i) does not apply.

A guard asks :func:`cancelling` only after its own time-out context has exited: that context
undoes the guard's own cancellation, so ``cancelling()`` is 0 again if only the time-out fired.
"""

from __future__ import annotations

import asyncio

MAX_WALK = 10_000

_PASS_THROUGH = (asyncio.CancelledError, KeyboardInterrupt, SystemExit)
_EXITS = (KeyboardInterrupt, SystemExit)
_MEMBERS = BaseExceptionGroup.exceptions  # the base class's accessor; a subclass cannot change it


class _WalkTooLong(Exception):
    pass


def _members(group: BaseException) -> tuple[BaseException, ...]:
    members: tuple[BaseException, ...] = _MEMBERS.__get__(group)
    return members


def _holds_exit(group: BaseException) -> bool:
    """True if ``group`` holds a ``KeyboardInterrupt`` or ``SystemExit`` at any depth."""
    pending = [group]
    seen = 0
    while pending:
        for member in _members(pending.pop()):
            seen += 1
            if seen > MAX_WALK:
                raise _WalkTooLong
            kind = type(member)
            if issubclass(kind, _EXITS):
                return True
            if issubclass(kind, BaseExceptionGroup):
                pending.append(member)
    return False


def _group_holds_exit(group: BaseException) -> bool:
    try:
        return _holds_exit(group)
    except Exception:
        return False  # the walk failed: rule (i) does not apply


def propagates(error: BaseException, cancelling: int) -> bool:
    """True if a guard must re-raise ``error`` unchanged; False if it gives its fixed answer."""
    kind = type(error)
    if issubclass(kind, Exception):
        return False
    if issubclass(kind, _PASS_THROUGH):
        return True
    if issubclass(kind, BaseExceptionGroup) and _group_holds_exit(error):
        return True
    return cancelling > 0


def cancelling() -> int:
    """``cancelling()`` of the current task; 0 outside a task or an event loop."""
    try:
        task = asyncio.current_task()
    except RuntimeError:  # no running event loop: a synchronous caller
        return 0
    return 0 if task is None else task.cancelling()
