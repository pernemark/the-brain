"""Build the corpus of M08-25 and give it to the pinned Zoekt indexer. Synthetic data only.

    PYTHONPATH=. uv run python scripts/dev/snapshot_atoms_corpus.py DIR CONTAINER SIZE...

``DIR`` is a scratch directory that ``CONTAINER``, an idle container of the pinned Zoekt image,
mounts at the same path, beside ``scripts/zoekt-indexer`` at ``/etc/zoekt-indexer``. Each ``SIZE``
gets a source of its own, with that many repositories (``tests/search/code_corpus.py``, 20 further
files each) and an index directory of its own, ``DIR/index-SIZE``. ``BRAIN_TEST_DATABASE_URL``
names the server; the database ``m0825`` is made and migrated there. The repository's
``indexer.sh`` runs over batches of 25 requests, because one pass over thousands is very slow.
``DIR/corpus.json`` says what was made.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import psycopg
from tests.search.code_corpus import one_word_repositories
from tests.search.code_support import CodeWorld

from brain.core.migrate import upgrade
from brain.testing import services
from brain.testing.postgres import MIGRATIONS, with_database

DATABASE = "m0825"
BROAD_FILES = 20
CHUNK, BATCH = 100, 25


def index(directory: Path, container: str, spool: Path, out: Path) -> None:
    """Run the indexer over ``spool``, a batch at a time."""
    batch = directory / "batch"
    batch.mkdir(mode=0o700, exist_ok=True)
    waiting = sorted(spool.glob("*.tar"))
    for first in range(0, len(waiting), BATCH):
        for request in waiting[first : first + BATCH]:
            request.rename(batch / request.name)
        command = ["docker", "exec", container, "sh", "/etc/zoekt-indexer/indexer.sh", "--once"]
        done = subprocess.run(
            [*command, str(batch), str(out)], check=True, capture_output=True, text=True
        )
        if "index_failed" in done.stdout or any(batch.iterdir()):
            raise RuntimeError("the indexer did not take every request")


async def build(directory: Path, container: str, sizes: list[int]) -> None:
    base = services.database_url()
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {DATABASE}".encode())
    url = with_database(base, DATABASE)
    upgrade(MIGRATIONS, url)
    spool = directory / "spool"
    made: dict[str, str] = {}
    for size in sizes:
        work = directory / f"build-{size}"
        work.mkdir(mode=0o700)
        out = directory / f"index-{size}"
        out.mkdir(mode=0o755)
        os.environ.setdefault(services.ZOEKT_URL, "http://127.0.0.1:6070")  # no request is made
        code = CodeWorld(url, work, spool)
        source = await code.source()
        made[str(size)] = str(source)
        started = time.monotonic()
        for first in range(0, size, CHUNK):
            repositories = range(first + 1, min(first + CHUNK, size) + 1)
            await one_word_repositories(code, source, repositories, broad=BROAD_FILES)
            index(directory, container, spool, out)
            free = os.statvfs("/")
            left = free.f_bavail * free.f_frsize / 2**30
            print(f"{size}: {repositories.stop - 1} repositories, {left:.1f} GiB free", flush=True)
            if left < 10:
                raise RuntimeError("less than 10 GiB are left")
        print(f"{size}: built in {time.monotonic() - started:.0f} s", flush=True)
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(b"ANALYZE")
    (directory / "corpus.json").write_text(json.dumps({"database": url, "sources": made}))


if __name__ == "__main__":
    asyncio.run(build(Path(sys.argv[1]), sys.argv[2], [int(size) for size in sys.argv[3:]]))
