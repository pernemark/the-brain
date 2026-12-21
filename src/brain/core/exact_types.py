"""Exact-type checks on values a connector or an adapter made (pure).

A class is code too: its metaclass can define ``__eq__``, ``__hash__`` or ``__instancecheck__``,
so ``type(x) in (str, int)``, ``type(x) == str``, set or dict membership of a type, and
``isinstance`` against an abstract base class (which looks the class up in caches and compares it)
can all run the connector's code and answer what it likes. ``is_exactly`` compares the type with
``is`` against each allowed type, which no metaclass can change.
"""

from __future__ import annotations


def is_exactly(value: object, *allowed: type) -> bool:
    """True if ``type(value)`` is one of ``allowed``, by identity (never ``==``, ``in`` or hash)."""
    value_type = type(value)
    return any(value_type is kind for kind in allowed)
