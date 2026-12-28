"""What the registry reads of a connector when it is built (``brain.core.connector_registry``).

Every read runs inside :func:`guarded`: any exception becomes a :class:`RegistryError` with fixed
text, raised outside the ``except`` block, and a ``BaseException`` that is not an ``Exception`` is
decided by :func:`brain.core.guard_exceptions.propagates`.
"""

from __future__ import annotations

from collections.abc import Callable

from brain.core import guard_exceptions
from brain.core.connector_errors import RegistryError
from brain.core.principals import RESERVED_NAMESPACES, is_name

_ABSENT = object()
UNREADABLE = "the connector's declared type or namespaces could not be read"


def same_type(declared: object, connector_type: str) -> bool:
    """Exactly a ``str`` equal to ``connector_type``: a subclass's ``__eq__`` is never asked."""
    return type(declared) is str and declared == connector_type


def guarded[R](call: Callable[[], R], message: str) -> R:
    """``call()``, or :class:`RegistryError` with ``message`` for anything it raises.

    The connector's text never reaches the error: it is raised outside the ``except`` block, so
    the original is neither its cause nor its context. A ``BaseException`` that is not an
    ``Exception`` is decided by :func:`brain.core.guard_exceptions.propagates` (cancellation and
    interpreter exits propagate unchanged); this guard has no time-out of its own.
    """
    try:
        return call()
    except BaseException as error:
        if guard_exceptions.propagates(error, guard_exceptions.cancelling()):
            raise
    raise RegistryError(message) from None


def declared_values(connector: object) -> tuple[object, object]:
    """The connector's ``connector_type`` and ``principal_namespaces``, each read once, guarded."""
    return guarded(
        lambda: (
            getattr(connector, "connector_type", None),
            getattr(connector, "principal_namespaces", None),
        ),
        UNREADABLE,
    )


def optional_call(connector: object, name: str, not_callable: str) -> object:
    """The connector's optional call ``name``, looked up once, guarded; None without it. One that
    cannot be called is a :class:`RegistryError` with ``not_callable``."""
    found = guarded(lambda: getattr(connector, name, _ABSENT), UNREADABLE)
    if found is _ABSENT:
        return None
    if not callable(found):
        raise RegistryError(not_callable)
    return found


def checked_namespaces(namespaces: object) -> frozenset[str]:
    """``namespaces`` if it is exactly a frozenset of valid, unreserved names; else
    :class:`RegistryError`. Only stdlib code runs on it: its type is checked first."""
    if type(namespaces) is not frozenset:
        raise RegistryError("principal_namespaces must be a frozenset")
    for namespace in namespaces:
        if not is_name(namespace):
            raise RegistryError("a principal namespace is not a valid name")
        if namespace in RESERVED_NAMESPACES:
            raise RegistryError("a connector may not claim a reserved principal namespace")
    return namespaces
