"""A synthetic :class:`Source` for tests (``brain.testing.fake_connector`` exports it)."""

from __future__ import annotations

from uuid import UUID, uuid4

from brain.core.connector_api import (
    Fetcher,
    LocalRoots,
    MirrorStore,
    SecretReader,
    Source,
    no_local_roots,
)
from brain.core.fetch_client import no_network
from brain.core.git_mirror import no_mirrors
from brain.core.secret_refs import no_secrets

__all__ = ["FAKE_TYPE", "make_source"]

FAKE_TYPE = "fake"


def make_source(
    connector_type: str = FAKE_TYPE,
    config: dict[str, object] | None = None,
    secrets: SecretReader | None = None,
    fetcher: Fetcher | None = None,
    *,
    source_id: UUID | None = None,
    mirrors: MirrorStore | None = None,
    local_roots: LocalRoots | None = None,
) -> Source:
    """A synthetic source for tests; it holds no secret unless ``secrets`` is given, reaches no
    network unless ``fetcher`` is given (for example ``brain.testing.fake_fetch.replay_fetcher``)
    and has no Git mirrors unless ``mirrors`` is given (``brain.testing.fake_git.local_mirrors``)
    and no local root unless ``local_roots`` is given (``brain.testing.local_roots``).
    Without ``source_id`` it takes the id the fetcher or the store was built for."""
    chosen = (
        source_id
        or (fetcher.source_id if fetcher is not None else None)
        or (mirrors.source_id if mirrors is not None else None)
        or uuid4()
    )
    return Source(
        chosen,
        connector_type,
        config or {},
        secrets or no_secrets(),
        fetcher=fetcher or no_network(),
        mirrors=mirrors or no_mirrors(),
        local_roots=local_roots or no_local_roots(),
    )
