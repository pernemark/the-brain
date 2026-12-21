"""Reason codes: class names and fixed codes only, never exception text (M01-9 6, M02-10 12).

A connector's own ``ConnectorError`` subclass keeps its text through ``CheckedConnector``, so the
text is never recorded: only the class name, and only when it is a plain identifier.
"""

from __future__ import annotations

import re

MAX_ITEM_BYTES = "max_item_bytes"
DENIED = "denied"
CONTRACT_VIOLATION = "contract_violation"
FALLBACK = "ConnectorError"
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}")


def is_class_name(name: object) -> bool:
    """Exactly ``str``, an ASCII identifier of at most 100 characters."""
    return type(name) is str and _NAME.fullmatch(name) is not None


def reason_of(error: BaseException) -> str:
    name = type(error).__name__
    return name if is_class_name(name) else FALLBACK
