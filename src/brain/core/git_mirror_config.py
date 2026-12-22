"""The Git mirror store settings (M05-7), inherited by ``brain.config.Settings``.

The mirror root (unset: no store), the absolute path of the ``git`` binary (never looked up in
PATH), the wall-clock bound of one Git process, the wait for a mirror's lock, the size bound of a
mirror, and how many Git processes run at once in a worker process (``brain.core.git_mirror``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field, field_validator

from brain.core.fetch_config import Seconds, no_bool_number

_Count = Annotated[int, BeforeValidator(no_bool_number)]


class GitMirrorFields(BaseModel):
    """The settings of the Git mirror store."""

    git_mirror_dir: Path | None = None
    git_binary: Path = Path("/usr/bin/git")
    git_timeout_seconds: Seconds = Field(default=900.0, gt=0, le=7200)
    git_lock_timeout_seconds: Seconds = Field(default=60.0, gt=0, le=600)
    git_max_mirror_bytes: _Count = Field(default=4 * 1024**3, ge=1024**2, le=1024**4)
    git_max_processes: _Count = Field(default=2, ge=1, le=16)

    @field_validator("git_mirror_dir", "git_binary")
    @classmethod
    def _absolute(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("a Git path setting must be an absolute path")
        return value
