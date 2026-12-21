"""The rule for a secret file name: pure, no I/O, imports nothing from ``brain``.

``brain.config`` (a ``*_ref`` setting) and ``brain.core.secret_refs`` (a source's ``*_ref``
values) both apply it; it lives here so that ``brain.config`` does not import a module that
imports ``brain.config`` (ADR 0003, rule ``config``).
"""

from __future__ import annotations

import re

# A strict subset of the names `brain.config.read_secret` accepts: no path separator, no `..`,
# no NUL, no space, at most 128 ASCII characters. A secret *value* pasted under a `*_ref` key is
# refused when it is not of this form (catalog.sources checks the same rule at write).
_SECRET_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def is_secret_name(value: object) -> bool:
    """True when ``value`` is a usable secret file name."""
    return type(value) is str and _SECRET_NAME.fullmatch(value) is not None and ".." not in value
