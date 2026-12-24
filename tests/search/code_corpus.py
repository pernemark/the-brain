"""Many repositories that each hold one word in one file, for measuring a search and the job at
size (M08-15 criteria 7 and 8). Far too slow for CI: nothing there builds it. Synthetic data only.
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

from tests.search.code_bulk import shard
from tests.search.code_support import CodeWorld

WORD: Final = "needle"
BROAD: Final = "haystack"


async def one_word_repositories(
    code: CodeWorld, source: UUID, repositories: range, *, broad: int = 0
) -> dict[str, str]:
    """Add ``repositories`` of ``source``, each one file that holds :data:`WORD`, readable by
    alice, with its manifest, and give their archives to the indexer. By mirror key, the snapshot
    to wait for (``CodeWorld.until``). Each gets ``broad`` further files that hold :data:`BROAD`
    (M08-22 criterion 1)."""
    made: dict[str, str] = {}
    for repo in repositories:
        path = f"file-{repo}.txt"
        files = {path: f"{WORD} {repo}\n".encode()}
        files |= {f"broad-{repo}-{n}.txt": f"{BROAD} {repo} {n}\n".encode() for n in range(broad)}
        made[f"r{repo}"] = (await shard(code, source, repo, files, set(files))).snapshot
    return made
