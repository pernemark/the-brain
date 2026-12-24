"""A fixture tree on the stand-in whose nodes the account owns, so every DACL can be written over
SMB (``docs/work/M04-20.md`` criteria 9 and 10). Synthetic SIDs only."""

from __future__ import annotations

import shutil
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from brain.connectors.files import nt_calc, sd_calc
from brain.core.connector_api import Source
from tests.connectors.files import nt_encode, smb_support, smb_writer, support
from tests.connectors.files.nt_encode import ALLOW, EVERYONE, allow
from tests.connectors.files.smb_support import StandIn

FILE_READ = 0x0012_0089
TRAVERSE = 0x0012_00A0
FULL = 0x001F_01FF
GROUP = nt_encode.user(5001)
OTHER_GROUP = nt_encode.user(5002)


def principal(sid: str) -> str:
    return f"fs:sid/{smb_support.PRINCIPAL_HOST}/{sid}"


@dataclass
class NtArea:
    stand: StandIn
    name: str
    writer: smb_writer.SmbWriter
    account: str
    """The stand-in account's SID: it owns every node, and each DACL here grants it."""
    share_sids: frozenset[str]
    """The SIDs the share root's own DACL lets traverse it (the test does not write that one)."""
    revision: int = 2
    """The ACL revision of every DACL that :meth:`grant` writes."""

    @property
    def root(self) -> Path:
        return self.stand.share_dir / self.name

    @property
    def everyone(self) -> frozenset[str]:
        """The evidence of a file every node below the share root grants to Everyone."""
        return frozenset(principal(s) for s in {self.account, *nt_calc.UNIVERSAL, *self.share_sids})

    def source(self, share_access: list[str] | None = None, limit: int | None = None) -> Source:
        return smb_support.smb_source(self.stand, self.name, share_access=share_access, limit=limit)

    def grant(self, path: str, *sids: str, more: Sequence[nt_encode.Ace] = ()) -> None:
        """The account, full; each of ``sids``, read (a file) or traverse (a directory)."""
        mask = TRAVERSE if (self.root / path).is_dir() else FILE_READ
        aces = [*more, allow(self.account, FULL), *(allow(sid, mask) for sid in sids)]
        self.writer.set_dacl(path, aces, self.revision)

    def file(self, path: str, *sids: str, data: bytes = b"synthetic") -> None:
        self.writer.file(path, data)
        self.grant(path, *(sids or (EVERYONE,)))

    def directory(self, path: str, *sids: str) -> None:
        self.writer.directory(path)
        self.grant(path, *(sids or (EVERYONE,)))

    def external_id(self, path: str) -> str:
        return support.file_id(self.root / path)


@contextmanager
def nt_area(stand: StandIn, name: str) -> Iterator[NtArea]:
    with smb_writer.writer(stand) as top:
        top.directory(name)
        parsed = sd_calc.parse(top.descriptor(name))
        above = sd_calc.parse(top.descriptor(""))
    assert parsed is not None
    assert parsed.owner is not None
    assert above is not None
    share_sids = frozenset(a.sid for a in above.dacl if a.type == ALLOW and a.mask & 0x20)
    try:
        with smb_writer.writer(stand, name) as inner:
            area = NtArea(stand, name, inner, parsed.owner, share_sids)
            area.grant("", EVERYONE)
            yield area
    finally:
        shutil.rmtree(stand.share_dir / name, ignore_errors=True)
