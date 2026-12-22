"""The operator's local roots setting (M04-16), inherited by ``brain.config.Settings``.

``BRAIN_LOCAL_ROOTS`` is a JSON list of at most 64 canonical absolute paths
(``brain.core.local_roots_policy``). Unset, it is empty, and no local root is allowed. An invalid
entry fails settings validation at start-up; ``Settings``' configuration applies
(``hide_input_in_errors``), so the error names the setting and the position, never a value.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field
from pydantic.functional_validators import PlainValidator

from brain.core import local_roots_policy


def _local_root(value: object) -> str:
    if not local_roots_policy.canonical(value):
        raise ValueError("a local root must be a canonical absolute path")
    assert isinstance(value, str)  # for the type checker: canonical() checked the exact type
    return value


LocalRoot = Annotated[str, PlainValidator(_local_root)]


class LocalRootFields(BaseModel):
    """The local roots a connector may open (``brain.core.local_roots``)."""

    local_roots: list[LocalRoot] = Field(
        default_factory=list, max_length=local_roots_policy.MAX_LOCAL_ROOTS
    )
