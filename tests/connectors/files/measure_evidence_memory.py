"""What ``permissions_of`` holds for 250 files whose access lists name 1,800 different accounts each
(``docs/work/M12-73.md`` criterion 9). Not collected by CI: the name is no ``test_*.py``. Run it as
``uv run python -m tests.connectors.files.measure_evidence_memory``.

``tracemalloc``, one fresh interpreter for each case, over a scripted wire, so no server is needed:
the connector's call alone, the same through the core's check (what a reconcile makes), both for a
group that is confirmed and for one that is not, and the same files one by one with what a
reconcile keeps of them. Synthetic accounts only. Prints sizes, asserts nothing about them.
"""

from __future__ import annotations

import asyncio
import struct
import subprocess
import sys
import tracemalloc
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from brain.connectors.files import FileShareConnector, smb_backend, smb_paths
from brain.connectors.files import smb_wire as w
from brain.connectors.files.smb_backend import SmbBackend
from brain.core.connector_api import ItemRef, SecretReader, Source, SourceLimits
from tests.connectors.files import nt_encode, support
from tests.connectors.files.scripted_wire import ScriptedWire

FILES, ENTRIES, MIB = 250, 1800, 1024 * 1024
FILE_READ, TRAVERSE = 0x0012_0089, 0x0012_00A0
CASES = ("connector", "connector twice", "core", "core twice", "one by one")


class Shared(ScriptedWire):
    """Each file grants its own accounts; the root's ``ChangeTime`` moves once if ``moves``."""

    def __init__(self, moves: bool) -> None:
        super().__init__()
        self.moves = moves
        self.moved = 0
        owner = nt_encode.user(500)
        self.open_to_all = nt_encode.descriptor(
            owner, owner, [nt_encode.allow(nt_encode.EVERYONE, TRAVERSE)]
        )
        self.wide = [
            nt_encode.descriptor(
                owner,
                owner,
                [
                    nt_encode.allow(
                        nt_encode.user(1_000_000_000 + number * ENTRIES + entry), FILE_READ
                    )
                    for entry in range(ENTRIES)
                ],
            )
            for number in range(FILES)
        ]

    def query_info(
        self, file_id: bytes, kind: int, klass: int, limit: int, extra: int = 0
    ) -> bytes:
        path, directory = self._open[file_id]
        if kind == w.INFO_SECURITY:
            return self.open_to_all if directory else self.wide[int(path.rsplit("f", 1)[1])]
        found = super().query_info(file_id, kind, klass, limit, extra)
        if (kind, klass) == (w.INFO_FILE, w.FILE_BASIC) and directory and self.moves:
            changed = bytearray(found)
            struct.pack_into("<Q", changed, 24, struct.unpack_from("<Q", found, 24)[0] + self.moved)
            return bytes(changed)
        return found


def measure(case: str) -> tuple[float, float]:
    """(peak, held at the end) in MiB."""
    wire = Shared(moves=case.endswith("twice"))
    end = SmbBackend.end_group

    @asynccontextmanager
    async def open_smb(_source: Source, _config: Any) -> AsyncIterator[SmbBackend]:
        yield SmbBackend(wire, smb_paths.Paths(wire, smb_paths.record_root(wire, ())), 0)

    async def end_group(backend: SmbBackend, confirm: bool = True) -> bool:
        wire.moved = 10
        return await end(backend, confirm)

    smb_backend.open_smb = open_smb  # type: ignore[assignment]
    SmbBackend.end_group = end_group  # type: ignore[method-assign,assignment]
    config: dict[str, object] = {
        "backend": "smb",
        "base_url": support.BASE_URL,
        "host": "192.0.2.1",
        "share": "synthetic",
        "username_ref": "u",
        "password_ref": "p",
        "principal_host": "share.test",
        "share_access": [nt_encode.EVERYONE],
    }
    src = Source(uuid.uuid4(), "files", config, SecretReader(lambda _: "x"), SourceLimits())
    refs = tuple(ItemRef(f"fid:{wire.id_of(f'f{n}')}", f"f{n}") for n in range(FILES))
    checked = support.checked_connector()

    async def run() -> object:
        if case.startswith("connector"):
            return await FileShareConnector().permissions_of(src, refs)
        if case.startswith("core"):
            return await checked.permissions_of(src, refs)
        return [tuple((await checked.permissions(src, r)).principal_strings()) for r in refs]

    async def warm() -> None:
        await checked.permissions(src, refs[0])  # what is loaded or made once

    asyncio.run(warm())
    wire.moved = 0
    tracemalloc.start()
    kept = asyncio.run(run())
    now, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    answers = getattr(kept, "answers", kept)
    assert len(answers) == FILES  # type: ignore[arg-type]
    if case.startswith("connector"):
        assert all(len(a.evidence.principals) == ENTRIES for a in answers)  # type: ignore[attr-defined]
    return peak / MIB, now / MIB


if __name__ == "__main__":
    if len(sys.argv) > 1:
        most, held = measure(sys.argv[1])
        print(f"| {sys.argv[1]} | {most:.0f} | {held:.0f} |")
    else:
        print("| case | peak, MiB | held at the end, MiB |\n|---|---|---|", flush=True)
        for name in CASES:
            subprocess.run([sys.executable, "-m", __spec__.name, name], check=True)
