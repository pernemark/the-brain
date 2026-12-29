"""What a client may change of a source's settings (``docs/work/M13-17.md`` decision 3; spec, the
amendment of 2026-12-24: text is never an authorization). Pure, no I/O.

**What nobody has confirmed yet, a client may change; what a person has confirmed, only a person
changes** (a client's edit of it is asked for as a request, ``docs/work/M13-25.md`` decision 2).
So whether an edit over the door ``mcp`` goes through at once depends on the mark of the row that is
locked, and on nothing else of the source: not on whether it is on, nor on its approval, since a
client can switch it off and take the approval away.

The schedules are nothing that a person confirms. Two settings are the same when their digest is,
never by ``==``: for Python ``True`` equals ``1`` and ``1`` equals ``1.0``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from brain.core.secret_binding_policy import config_digest


class PersonNeeded(Exception):
    """The settings are other ones than those a person has confirmed, and no person writes."""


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
    confirmed: bool = False,
) -> dict[str, Any] | None:
    """The other settings that this edit stores in the place of ``stored``, those of the locked row;
    None when it changes the schedules alone. :class:`PersonNeeded` when only a person may do it.
    ``confirmed``: a person has confirmed exactly these settings in the place of these."""
    if same_settings(connector_type, stored, wanted):
        return None
    if not (person or confirmed or unconfirmed):
        raise PersonNeeded
    return wanted
