"""The steps of a request against the settings of its source and against what is stored, and how a
step ends (``docs/work/M13-39.md`` decisions 2 to 4). Pure, no I/O.

Both asking and confirming come here, so that neither has a rule of its own. No text repeats a name.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from brain.core.connector_source import referenced_secrets
from brain.core.operator_request_steps_policy import Report
from brain.core.secret_binding_policy import platform_secret_names
from brain.core.source_secret_names_policy import source_secret_name
from brain.operations.console_answer_calc import Directory
from brain.operations.console_body_policy import ENTRY_OFF
from brain.operations.console_settings_policy import shown_name
from brain.operations.onboard_source import INVALID, NOT_READY

PERFORMER: Final = "console"
CREDENTIALS: Final = "credentials"
APPROVE: Final = "approve"
ENABLE: Final = "enable"


class NotBegun(Exception):
    """The step did nothing, and the request ends with ``code``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Outcome:
    """How a step that began ended."""

    outcome: str
    code: str | None = None
    report: Report | None = None


def _named(fields: Sequence[str], names: Collection[str], source_id: UUID) -> bool:
    """Each field is one that the settings name as ``console:<field>``, for this source."""
    return all(source_secret_name(source_id, field) in names for field in fields)


def stored_refusal(fields: Sequence[str], directory: Directory, source_id: UUID) -> str | None:
    """Why the fields of a ``credentials`` step are not all stored; None when they are. A
    directory that is not set or cannot be read proves nothing."""
    if not directory.readable:
        return ENTRY_OFF
    return None if set(fields) <= directory.fields(source_id) else NOT_READY


def step_refusal(
    fields: Sequence[str], config: Mapping[str, Any], directory: Directory, source_id: UUID
) -> str | None:
    """What a ``credentials`` step ends with, against the settings of the locked row."""
    if not _named(fields, referenced_secrets(config), source_id):
        return INVALID
    return stored_refusal(fields, directory, source_id)


def asked_refusal(
    steps: Sequence[Mapping[str, Any]],
    config: Mapping[str, Any],
    source_id: UUID,
    *,
    settings_named: str | None,
    configured: bool,
) -> str | None:
    """Why these steps, of the shapes of the contract, cannot be asked for against these
    settings; None when they can. ``approve`` takes exactly the names that the settings have, as
    the page shows them, and none of the platform's own."""
    names = referenced_secrets(config)
    for step in steps:
        if step["action"] == CREDENTIALS:
            if not _named(step["fields"], names, source_id):
                return INVALID
            if not configured:
                return ENTRY_OFF
        elif step["action"] == APPROVE:
            shown = {shown_name(name, source_id) for name in names}
            if set(step["references"]) != shown or names & platform_secret_names(settings_named):
                return INVALID
    return None
