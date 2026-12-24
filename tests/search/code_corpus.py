"""Many repositories that each hold one word in one file, for measuring a search and the job at
size (M08-15 criteria 7 and 8). Far too slow for CI: nothing there builds it. Synthetic data only.
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

from tests.search.code_bulk import shard
from tests.search.code_support import CodeWorld

WORD: Final = "needle"


async def one_word_repositories(
    code: CodeWorld, source: UUID, repositories: range
) -> dict[str, str]:
    """Add ``repositories`` of ``source``, each one file that holds :data:`WORD`, readable by
    alice, with its manifest, and give their archives to the indexer. By mirror key, the snapshot
    to wait for (``CodeWorld.until``)."""
    made: dict[str, str] = {}
    for repo in repositories:
        path = f"file-{repo}.txt"
        files = {path: f"{WORD} {repo}\n".encode()}
        made[f"r{repo}"] = (await shard(code, source, repo, files, {path})).snapshot
    return made
