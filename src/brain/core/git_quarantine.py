"""The quarantine a fetch lands in, its checks and the install into the mirror (M05-7 7).

A fetch never writes into the mirror. It runs in a fresh bare repository made with an empty
template, whose ``objects/info/alternates`` (written here) names the mirror's objects only. After
the fetch the store trusts nothing it received but the pack data itself:

1. :func:`check_layout`: no symlink anywhere; outside ``objects/`` only ``HEAD``, ``config`` and
   files under ``refs/heads/``; under ``objects/`` only the alternates file, unchanged, and
   ``objects/pack/pack-<hex>.{pack,idx,rev,keep}``; so no loose object, no ``shallow`` file, no
   ``packed-refs``, no hook. ``count-objects -v`` must report no loose object as well.
2. :func:`verify_packs`: every received ``.idx``, ``.rev`` and ``.keep`` is deleted, and each pack
   is indexed again by ``index-pack --strict --fsck-objects --rev-index`` into a scratch directory;
   its printed checksum must equal the pack's name. Only these self-built ``.idx`` and ``.rev``
   files are ever used or installed (a forged index cannot map one object id to another's data).
3. :func:`check_complete`: ``rev-list --objects --missing=error <new> ^<old>`` succeeds with the
   self-built index, so the new history is complete.
4. :func:`install`: ``.pack`` and ``.rev`` first, ``.idx`` last, renamed into the mirror's
   ``objects/pack/``.

Any failed check is ``MirrorFailed("integrity")``; the caller removes the quarantine.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from brain.core.connector_errors import MirrorFailed
from brain.core.git_context import Context
from brain.core.git_location import directory, remove_tree
from brain.core.git_trace_policy import no_loose_objects

_PACK = re.compile(r"pack-([0-9a-f]{40}|[0-9a-f]{64})\.(pack|idx|rev|keep)")
_TOP_FILES = frozenset({"HEAD", "config"})
_FIXED_DIRS = frozenset({"refs", "refs/tags", "objects", "objects/info", "objects/pack"})
ALTERNATES = "objects/info/alternates"


def _integrity() -> MirrorFailed:
    return MirrorFailed("integrity")


async def create(context: Context, quarantine: Path, mirror: Path) -> None:
    """A bare repository with an empty template, borrowing the mirror's objects only."""
    await context.local(None, ("init", "--quiet", "--bare", "--template=", str(quarantine)))
    info = directory(directory(quarantine / "objects") / "info", create=True)
    (info / "alternates").write_bytes(_alternates(mirror))


def _alternates(mirror: Path) -> bytes:
    return str(mirror / "objects").encode() + b"\n"


def _under_heads(relative: str, *, is_dir: bool) -> bool:
    return (is_dir and relative == "refs/heads") or relative.startswith("refs/heads/")


def check_layout(quarantine: Path, mirror: Path) -> tuple[str, ...]:
    """The pack checksums the quarantine holds, after the layout rules above."""
    packs: set[str] = set()
    for parent, dirs, files in os.walk(quarantine, followlinks=False):
        base = Path(parent).relative_to(quarantine).as_posix()
        for name in (*dirs, *files):
            path = Path(parent) / name
            relative = name if base == "." else f"{base}/{name}"
            mode = os.lstat(path).st_mode
            if stat.S_ISDIR(mode):
                if relative not in _FIXED_DIRS and not _under_heads(relative, is_dir=True):
                    raise _integrity()
            elif not stat.S_ISREG(mode):
                raise _integrity()
            elif relative == ALTERNATES:
                if path.read_bytes() != _alternates(mirror):
                    raise _integrity()
            elif base == "objects/pack":
                match = _PACK.fullmatch(name)
                if match is None:
                    raise _integrity()
                if match.group(2) == "pack":
                    packs.add(match.group(1))
            elif not (relative in _TOP_FILES or _under_heads(relative, is_dir=False)):
                raise _integrity()
    return tuple(sorted(packs))


async def verify_packs(context: Context, quarantine: Path, mirror: Path) -> tuple[str, ...]:
    """Steps 1 and 2: the layout, no loose object, and each pack indexed again by the store."""
    packs = check_layout(quarantine, mirror)
    counted = await context.local(quarantine, ("count-objects", "-v"), ok=True)
    if counted.status != 0 or not no_loose_objects(counted.stdout):
        raise _integrity()
    folder = quarantine / "objects" / "pack"
    for name in os.listdir(folder):
        if not name.endswith(".pack"):
            os.unlink(folder / name)
    scratch = directory(quarantine / "scratch", create=True)
    for checksum in packs:
        index = scratch / f"pack-{checksum}.idx"
        args = (
            "index-pack",
            "--strict",
            "--fsck-objects",
            "--rev-index",
            "-o",
            str(index),
            str(folder / f"pack-{checksum}.pack"),
        )
        result = await context.local(quarantine, args, ok=True)
        if result.status != 0 or result.stdout != f"{checksum}\n".encode():
            raise _integrity()
        for suffix in (".rev", ".idx"):
            os.replace(scratch / f"pack-{checksum}{suffix}", folder / f"pack-{checksum}{suffix}")
    remove_tree(scratch)
    return packs


async def check_complete(
    context: Context, quarantine: Path, new: tuple[str, ...], old: tuple[str, ...]
) -> None:
    """Step 3: every object reachable from ``new`` and not from ``old`` is present."""
    args = (
        "rev-list",
        "--objects",
        "--missing=error",
        "--quiet",
        "--end-of-options",
        *new,
        *(f"^{sha}" for sha in old),
    )
    result = await context.local(quarantine, args, ok=True)
    if result.status != 0:
        raise _integrity()


def install(quarantine: Path, mirror: Path, packs: tuple[str, ...]) -> None:
    """Step 4: the checked packs into the mirror, the index last; a pack the mirror already
    has (same checksum) is left as it is."""
    source = quarantine / "objects" / "pack"
    target = directory(directory(mirror / "objects") / "pack")
    for checksum in packs:
        if os.path.lexists(target / f"pack-{checksum}.idx"):
            continue
        for suffix in (".pack", ".rev", ".idx"):
            name = f"pack-{checksum}{suffix}"
            os.replace(source / name, target / name)
