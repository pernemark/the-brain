"""Opening ``BRAIN_SOURCE_SECRETS_DIR``, for the reader (``secret_refs``) and the writer
(``source_secrets``) of entered credentials (``docs/work/M13-2.md``).

The directory is refused when it is unset, missing, no directory, or the secrets directory itself,
inside it or around it once symlinks are resolved (``brain.config`` refuses the same on the
configured paths at start-up). It is never created here. Every operation of the two callers works
relative to the descriptor opened here, so a later change of the path cannot redirect one.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from brain.config import Settings

NOT_CONFIGURED = "the source secrets directory is not configured"
UNUSABLE = "the source secrets directory is missing or unusable"
OVERLAPS = "the source secrets directory overlaps the secrets directory"


class SourceSecretsUnavailable(Exception):
    """The source secrets directory cannot be used, or an operation in it failed (fixed text)."""


def _open(directory: Path, secrets_dir: Path) -> int | None:
    """A descriptor of the resolved directory, or None when it overlaps ``secrets_dir``."""
    resolved = directory.resolve(strict=True)
    other = secrets_dir.resolve()
    if resolved.is_relative_to(other) or other.is_relative_to(resolved):
        return None
    return os.open(resolved, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)


@contextmanager
def open_source_secrets(settings: Settings) -> Iterator[int]:
    """A descriptor of the source secrets directory. :class:`SourceSecretsUnavailable` when it
    may not be used; the error carries no path, not even in a chained exception."""
    directory = settings.source_secrets_dir
    if directory is None or not directory.is_absolute():
        raise SourceSecretsUnavailable(NOT_CONFIGURED)
    refusal, descriptor = OVERLAPS, None
    try:
        descriptor = _open(directory, settings.secrets_dir)
    except (OSError, ValueError, RuntimeError):  # RuntimeError: a symlink loop
        refusal = UNUSABLE
    if descriptor is None:  # outside the handler: the caught error names the path
        raise SourceSecretsUnavailable(refusal)
    try:
        yield descriptor
    finally:
        os.close(descriptor)
