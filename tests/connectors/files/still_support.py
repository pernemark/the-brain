"""Calls and shares for the tests of ``still_gives`` (``docs/work/M12-105.md``): a share is a local
directory or a directory of the SMB stand-in, written host-side. Synthetic trees only."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from brain.connectors.files import FileShareConnector, names_policy, scan_calc
from brain.core.connector_api import ItemRef, Source
from tests.connectors.files import support
from tests.connectors.files.smb_support import HostWriter


@dataclass
class Share:
    root: Path
    writer: HostWriter
    source: Callable[..., Source]  # (limit: int | None = None)

    def file(self, path: str, data: bytes = b"synthetic") -> None:
        parts = path.split("/")[:-1]
        for depth in range(len(parts)):
            directory = "/".join(parts[: depth + 1])
            if not (self.root / directory).is_dir():
                self.writer.directory(directory)
        self.writer.file(path, data)

    def ref(self, path: str) -> ItemRef:
        """The ref of the file as it is now."""
        data = (self.root / path).read_bytes()
        escaped = names_policy.join(tuple(path.split("/")))
        return ItemRef(support.file_id(self.root / path), escaped, scan_calc.sha256_revision(data))


async def given(src: Source, *refs: ItemRef) -> set[str]:
    return set(await FileShareConnector().still_gives(src, refs))


def ids(*refs: ItemRef) -> set[str]:
    return {ref.external_id for ref in refs}
