"""Local roots for tests and kit scenarios (``docs/work/M04-16.md``).

The core builds a source's :class:`~brain.core.connector_api.LocalRoots` from ``BRAIN_LOCAL_ROOTS``
(``brain.core.engine_source``); a test builds one here for its own temporary directories and passes
it as ``Source(local_roots=...)`` or ``make_source(local_roots=...)``. A path is given as a ``str``
or a ``pathlib.Path`` and must be canonical (``brain.core.local_roots_policy``): a ``Path`` is
turned into its string, never resolved, so a test names the same string its connector will open.
"""

from __future__ import annotations

import os
from uuid import UUID

from brain.core.local_roots import LocalRoots, allowed_local_roots


def local_roots_for(*paths: str | os.PathLike[str], source_id: UUID | None = None) -> LocalRoots:
    """The local roots ``paths`` (for no source unless ``source_id`` is given; ``Source`` binds an
    unbound view to its own id)."""
    return allowed_local_roots([os.fspath(path) for path in paths], source_id)
