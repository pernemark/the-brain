"""What a first sync over SMB costs for each file, and the runs after it
(``docs/work/M12-105.md`` criterion 1). Not collected by CI: the name is no ``test_*.py``; run it by
name (``docs/developer-commands.md``, "SMB file shares"). ``test_cost.py`` bounds the same counts.

The real engine on PostgreSQL over the Samba stand-in (as ``measure_reconcile.py``): a first sync of
``MEASURE_SIZES`` (200) files at ``MEASURE_DEPTHS`` (3,5: the directory levels below
``share_path``, so ``D`` is 5 and 7), a sync after 20 files changed, a reconcile after the share,
closed until then, was opened as a whole, and one where nothing changed. Counted: every answer of
the server, those of the connections included, and the bytes read. No delay; counts only.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from itertools import product
from typing import Any

import pytest
from psycopg_pool import AsyncConnectionPool

from brain.connectors.files import smb_transport
from tests.connectors.files import measure_reconcile as measured
from tests.connectors.files import reconcile_meter as metered
from tests.connectors.files import smb_support, support
from tests.connectors.files.nt_encode import EVERYONE
from tests.connectors.files.smb_nt import GROUP, NtArea, nt_area
from tests.connectors.files.test_access_race_engine import engine_url

__all__ = ["engine_url"]

pytestmark = pytest.mark.anyio
CHANGED = 20
FIRST, EDITED, OPENED, QUIET = (
    "first sync",
    "sync of 20 changed",
    "reconcile, share opened",
    "reconcile, nothing changed",
)


async def costs(
    url: str, area: NtArea, files: int, depth: int, monkeypatch: pytest.MonkeyPatch
) -> dict[str, tuple[int, int]]:
    """(requests, bytes read) of each run."""
    area.grant("", GROUP)
    measured._tree(area.root, files, depth)
    meter, read = metered.Meter(), [0]
    metered.install(meter, monkeypatch)
    real = smb_transport.Wire.read

    def counted(wire: Any, *args: Any) -> Any:
        data = real(wire, *args)
        read[0] += len(data)
        return data

    monkeypatch.setattr(smb_transport.Wire, "read", counted)
    found: dict[str, tuple[int, int]] = {}
    pool: Any = AsyncConnectionPool(url, min_size=1, max_size=4, timeout=60, open=False)
    await pool.open(wait=True)
    try:
        rig = await measured._rig(url, area, pool, monkeypatch)  # type: ignore[arg-type]

        async def run(label: str, handler: Callable[[], Awaitable[None]]) -> None:
            meter.reset()
            read[0] = 0
            await handler()
            found[label] = sum(meter.requests.values()), read[0]

        await run(FIRST, rig.sync)
        assert await rig.one("SELECT count(*) FROM asset_revisions") == files
        await rig.reconcile()  # not counted
        for path in sorted(p for p in area.root.rglob("f*") if p.is_file())[:CHANGED]:
            path.write_bytes(b"synthetic, edited")
        support.settle()
        await run(EDITED, rig.sync)
        assert await rig.one("SELECT count(*) FROM asset_revisions") == files + CHANGED
        await rig.reconcile()  # not counted
        area.grant("", EVERYONE)
        await run(OPENED, rig.reconcile)
        await run(QUIET, rig.reconcile)
    finally:
        await pool.close()
    return found


@pytest.mark.parametrize(
    ("files", "depth"),
    list(
        product(
            measured._numbers("MEASURE_SIZES", "200"), measured._numbers("MEASURE_DEPTHS", "3,5")
        )
    ),
)
async def test_first_sync_cost(
    engine_url: str, monkeypatch: pytest.MonkeyPatch, files: int, depth: int
) -> None:
    with nt_area(smb_support.stand_in(), f"w-{depth}-{files}") as area:
        found = await costs(engine_url, area, files, depth, monkeypatch)
    print(f"\n== {files} files, D = {depth + 2}")
    for label, (requests, content) in found.items():
        print(f"| {label} | {requests} | {requests / files:.1f} | {content} |")
