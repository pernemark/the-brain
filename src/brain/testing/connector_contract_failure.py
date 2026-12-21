"""The kit's failure and its guarded field read (``brain.testing.connector_contract``).

A connector can delete a field from an object it returns (``object.__delattr__``) or make a read
raise. :func:`read` turns either into the named rule ``value-type``, raised outside the ``except``
block, so the kit never stops with a bare ``AttributeError`` and no connector text rides along as
the cause or the context. A field the instance does not hold itself is missing even where the
class has a default: the kit never reads a class default in place of the connector's value.
"""

from __future__ import annotations

from contextlib import suppress

VALUE_TYPE = "value-type"
_MISSING = object()


class ContractFailure(AssertionError):
    """A connector broke a contract rule. ``rule`` names it; the message starts with it."""

    def __init__(self, rule: str, detail: str) -> None:
        super().__init__(f"[{rule}] {detail}")
        self.rule = rule


def _own(obj: object, name: str) -> object:
    value = getattr(obj, name)
    own = object.__getattribute__(obj, "__dict__")
    if type(own) is not dict or name not in own:  # exactly a dict: no connector code runs
        return _MISSING
    return value


def read(obj: object, name: str, what: str) -> object:
    """``obj.<name>`` if the instance holds it; else :class:`ContractFailure` ``value-type``."""
    value: object = _MISSING
    with suppress(Exception):  # raised below, outside it: the connector's error is no context
        value = _own(obj, name)
    if value is _MISSING:
        raise ContractFailure(VALUE_TYPE, f"{what} is missing or cannot be read")
    return value
