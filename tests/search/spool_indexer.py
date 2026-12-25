"""The indexer script over the spool of a :class:`CodeWorld`, one pass at a time, with a stub in the
place of ``zoekt-archive-index``, and a Zoekt that lists what the script left in its index.

The stub writes one shard: the snapshot, then the archive as it is. With ``failing`` it ends with
137, as a tool that was killed for its memory. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import tarfile
from pathlib import Path
from typing import Any

import httpx

from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_support import CodeWorld

SCRIPT = Path(__file__).parents[2] / "scripts" / "zoekt-indexer" / "indexer.sh"
_TOOL = """#!/bin/sh
[ ! -e "$STUB_FAILS" ] || exit 137
while [ "$#" -gt 1 ]; do
  case "$1" in
    -name) name="$2" ;;
    -branch) snapshot="$2" ;;
    -index) index="$2" ;;
  esac
  shift
done
{ printf '%s\\n' "$snapshot" && cat -- "$1"; } >"$index/${name}_v16.00000.zoekt"
"""


class Indexer:
    def __init__(self, code: CodeWorld) -> None:
        self.code = code
        self.index = code.tmp / "index"
        self.index.mkdir()
        tools = code.tmp / "tools"
        tools.mkdir()
        tool = tools / "zoekt-archive-index"
        tool.write_text(_TOOL)
        tool.chmod(0o755)
        self._fails = code.tmp / "tool-fails"
        self._environment = {
            "PATH": f"{tools}:{os.environ['PATH']}",
            "STUB_FAILS": str(self._fails),
            "ZOEKT_INDEXER_ALIVE": str(code.tmp / "alive"),
        }

    def failing(self, fails: bool) -> None:
        self._fails.touch() if fails else self._fails.unlink(missing_ok=True)

    async def work(self) -> None:
        """One pass over the spool."""
        command = ("sh", str(SCRIPT), "--once", str(self.code.spool), str(self.index))
        done = await asyncio.create_subprocess_exec(
            *command, env=self._environment, stdout=asyncio.subprocess.DEVNULL
        )
        async with asyncio.timeout(c.WAIT_SECONDS):
            assert await done.wait() == 0
        assert not [name for name in os.listdir(self.code.spool) if not name.startswith(".")]

    def shards(self) -> list[tuple[str, str, bytes]]:
        """The repository, the snapshot and the archive of each shard."""
        found = []
        for path in sorted(self.index.glob("*.zoekt")):
            snapshot, _, archive = path.read_bytes().partition(b"\n")
            found.append((path.name.split("_v")[0], snapshot.decode(), archive))
        return found

    def holding(self, text: bytes) -> list[str]:
        """The files with ``text`` in the index and in the spool."""
        there = [*self.index.rglob("*"), *self.code.spool.rglob("*")]
        return [path.name for path in there if path.is_file() and text in path.read_bytes()]

    def zoekt(self) -> q.Tapped:
        """A Zoekt that lists the shards of the index as they are at each request."""

        def handle(request: httpx.Request) -> httpx.Response:
            asked = json.loads(request.content)["Q"]
            repositories: list[Any] = []
            for name, snapshot, archive in self.shards():
                if "branch:" in asked and f"branch:{snapshot}" not in asked:
                    continue
                with tarfile.open(fileobj=io.BytesIO(archive)) as files:
                    listed = c.listing({name: snapshot}, len(files.getnames()))
                repositories += listed["List"]["Repos"]
            body = {"List": {"Repos": repositories, "ReposMap": {}, "Crashes": 0}}
            return httpx.Response(200, json=body)

        return q.Tapped(handle)
