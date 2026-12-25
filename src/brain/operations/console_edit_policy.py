"""What a client may change of a source's settings (``docs/work/M13-17.md`` decision 3; spec, the
amendment of 2026-12-24: text is never an authorization). Pure, no I/O.

**What nobody has confirmed yet, a client may change; what a person has confirmed, only a person
changes.** So whether an edit over the door ``mcp`` goes through depends on the mark of the row that
is locked, and on nothing else of the source: not on whether it is on, nor on its approval, since a
client can switch it off and take the approval away.

The schedules are nothing that a person confirms. Two settings are the same when their digest is,
never by ``==``: for Python ``True`` equals ``1`` and ``1`` equals ``1.0``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from brain.core.secret_binding_policy import config_digest
from brain.operations.console_body_policy import NEEDS_PERSON
from brain.operations.onboard_source import Refused


def same_settings(connector_type: str, one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """True for two settings, both as they are stored, that an approval could not tell apart."""
    return config_digest(connector_type, one) == config_digest(connector_type, other)


def settings_to_write(
    connector_type: str,
    stored: dict[str, Any],
    wanted: dict[str, Any],
    *,
    unconfirmed: bool,
    person: bool,
) -> dict[str, Any] | None:
    """The other settings that this edit stores in the place of ``stored``, those of the locked row;
    None when it changes the schedules alone. :class:`Refused` when only a person may do it."""
    if same_settings(connector_type, stored, wanted):
        return None
    if not person and not unconfirmed:
        raise Refused(NEEDS_PERSON, NEEDS_PERSON)
    return wanted
