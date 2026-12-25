"""What a reconcile over SMB costs for each file (``docs/work/M12-52.md``). Not collected by CI:
the name is no ``test_*.py``; run it by name (``docs/developer-commands.md``, "SMB file shares").

The real engine (``brain.core.reconcile``) on PostgreSQL over the Samba stand-in, a fake content
store. For each size and depth: one sync, so that every file is known, then ``MEASURE_RUNS``
reconciles without and with a delay after each answer. Asserted: every run of a size asks the
server the same number of requests in every part, and nothing is fetched or changes. Times are
printed, never asserted. Prints counts and times only, no path, account or share. Synthetic trees.

``MEASURE_SIZES`` (200,1000), ``MEASURE_DEPTHS`` (0,3,5: the directory levels below
``share_path``; 0 is one directory, else 20 directories of files), ``MEASURE_DELAYS_MS`` (0,5),
``MEASURE_RUNS`` (5; one number, or one for each delay), ``MEASURE_FILE_BYTES`` (9: the size of
each file, whose content a reconcile reads; ``docs/work/M12-71.md`` criterion 9). With
``MEASURE_LOCK`` set to a path, the timed runs without delay hold an exclusive ``flock`` of that
file, so measurements on one machine take turns.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import time
from collections.abc import Iterator
from itertools import product
from pathlib import Path
from statistics import median
from typing import Any

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from brain.config import Settings
from brain.connectors.files import connector
from brain.core import engine_source
from brain.core.catalog import sources
from brain.core.connector_api import Source, SourceLimits
from brain.core.engine_env import Env
from brain.testing import services
from brain.testing.fake_connector import FakeBackend
from brain.testing.fake_content_store import FakeContentStore
from brain.testing.fake_fetch import replay_fetcher
from brain.testing.postgres import temporary_database
from tests.connectors.files import reconcile_meter as metered
from tests.connectors.files import smb_support, support
from tests.connectors.files.engine_rig import register
from tests.core.engine_support import HookedConnector, Rig, StepClock

pytestmark = pytest.mark.anyio
LEVELS = {0: (), 3: (2, 2, 5), 5: (2, 2, 5, 1, 1)}


def _numbers(name: str, default: str) -> list[int]:
    return [int(value) for value in os.environ.get(name, default).split(",")]


@contextlib.contextmanager
def _turn(delay: int) -> Iterator[None]:
    path = os.environ.get("MEASURE_LOCK")
    if delay or not path:
        yield
        return
    with open(path, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # released when the file is closed
        yield


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
def area() -> Iterator[smb_support.Area]:
    yield from smb_support.area_fixture()


def _tree(root: Path, files: int, depth: int) -> None:
    writer = smb_support.HostWriter(root)
    leaves = [""]
    for width in LEVELS[depth]:
        leaves = [f"{leaf}d{index}/" for leaf in leaves for index in range(width)]
        for leaf in leaves:
            writer.directory(leaf)
    (size,) = _numbers("MEASURE_FILE_BYTES", "9")
    content = (b"synthetic" * (size // 9 + 1))[:size]
    for number in range(files):
        writer.file(f"{leaves[number % len(leaves)]}f{number}", content)
    support.settle()


async def _rig(url: str, area: smb_support.Area, pool: Any, monkeypatch: pytest.MonkeyPatch) -> Rig:
    register(monkeypatch, connector.factory)
    made = smb_support.smb_source(area.stand, area.name)
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        row = await sources.upsert(
            conn, name="files-measure", connector_type="files", config=dict(made.config)
        )
    entry = {
        "sources": [str(row.id)],
        "host": area.stand.host,
        "ports": [area.stand.port],
        "networks": ["127.0.0.0/8"],
    }
    fetcher = replay_fetcher([], source_id=row.id, allow=[entry])
    source = Source(
        row.id,
        "files",
        made.config,
        made.secrets,
        SourceLimits(),
        fetcher=fetcher,
        known=support.new_view(row.id),
    )

    async def prepared(*_: object) -> Source:
        return source

    monkeypatch.setattr(engine_source, "source_for", prepared)
    settings = Settings.model_validate({"database_pool_max": 4})
    store, clock = FakeContentStore(pool.connection), StepClock()
    env = Env(settings, pool.connection, store, clock)
    unused = HookedConnector(FakeBackend(), connector_type="unused")
    return Rig(url, settings, pool, store, FakeBackend(), unused, clock, "files", row.id, env)


async def _state(rig: Rig) -> tuple[int, int]:
    """(revisions, logged changes): neither moves in a reconcile of known, unchanged files."""
    revisions = await rig.one("SELECT count(*) FROM asset_revisions")
    changes = await rig.one("SELECT count(*) FROM asset_changes")
    return revisions, changes


def _report(label: str, files: int, runs: list[tuple[float, float, metered.Meter]]) -> None:
    wall = median(run[0] for run in runs)
    cpu = median(run[1] for run in runs)
    meters = [run[2] for run in runs]
    print(f"\n== {label}: median of {len(runs)}, per file (ms wall, ms CPU, requests)")
    total = total_cpu = 0.0
    for part in metered.PARTS:
        if part == metered.REST:
            took = [w - sum(m.wall.values()) for w, _, m in runs]
            used = [c - sum(m.cpu.values()) for _, c, m in runs]
        else:
            took = [m.wall[part] for m in meters]
            used = [m.cpu[part] for m in meters]
        each, each_cpu = median(took) * 1000 / files, median(used) * 1000 / files
        total, total_cpu = total + each, total_cpu + each_cpu
        print(f"| {part} | {each:.2f} | {each_cpu:.2f} | {meters[0].requests[part] / files:.2f} |")
    requests = sum(meters[0].requests.values())
    print(f"| sum of parts | {total:.2f} | {total_cpu:.2f} | {requests / files:.2f} |")
    print(f"| whole | {wall * 1000 / files:.2f} | {cpu * 1000 / files:.2f} | {requests} in all |")
    for phase in (metered.DISCOVER, metered.PERMISSIONS):
        each = median(m.phase_wall[phase] for m in meters) * 1000 / files
        asked = sum(n for key, n in meters[0].asked.items() if key[0] == phase) / files
        print(f"   phase {phase}: {each:.2f} ms, {asked:.2f} requests")
    rest = median(w - sum(m.phase_wall.values()) for w, _, m in runs) * 1000 / files
    print(f"   phase {metered.ENGINE} (the rest): {rest:.2f} ms")
    print("   requests by contract call, backend step and part, per file (all; per step call):")
    for (phase, step, part), asked_in_all in sorted(meters[0].asked.items()):
        print(f"   | {phase} | {step} | {part} | {asked_in_all / files:.2f} | {asked_in_all} |")
    print(f"   backend steps run: {dict(sorted(meters[0].calls.items()))}")
    if meters[0].slept:
        each_sleep = median(m.slept for m in meters) * 1000 / requests
        print(f"   one delay really slept {each_sleep:.2f} ms a request")
    print(
        f"   reconcile {wall:.1f} s (min {min(r[0] for r in runs):.1f}, max "
        f"{max(r[0] for r in runs):.1f}), CPU {cpu:.1f} s; files in 1 h "
        f"{files * 3600 / wall:,.0f}, in 24 h {files * 86400 / wall:,.0f}"
    )


@pytest.mark.parametrize(
    ("files", "depth"),
    list(product(_numbers("MEASURE_SIZES", "200,1000"), _numbers("MEASURE_DEPTHS", "0,3,5"))),
)
async def test_reconcile_cost(
    engine_url: str,
    area: smb_support.Area,
    monkeypatch: pytest.MonkeyPatch,
    files: int,
    depth: int,
) -> None:
    _tree(area.root, files, depth)
    pool: Any = AsyncConnectionPool(engine_url, min_size=1, max_size=4, timeout=60, open=False)
    await pool.open(wait=True)
    try:
        rig = await _rig(engine_url, area, pool, monkeypatch)
        await rig.sync()
        await rig.reconcile()  # not measured: warms the caches
        known = await _state(rig)
        assert known[0] == files
        meter = metered.Meter()
        metered.install(meter, monkeypatch)
        counts = _numbers("MEASURE_RUNS", "5")
        for position, delay in enumerate(_numbers("MEASURE_DELAYS_MS", "0,5")):
            meter.delay_s = delay / 1000
            runs: list[tuple[float, float, metered.Meter]] = []
            with _turn(delay):
                for number in range(counts[min(position, len(counts) - 1)]):
                    meter.reset()
                    load = os.getloadavg()[0]
                    wall, cpu = time.perf_counter(), time.process_time()
                    await rig.reconcile()
                    wall, cpu = time.perf_counter() - wall, time.process_time() - cpu
                    kept = metered.Meter()
                    kept.__dict__.update(meter.__dict__)
                    runs.append((wall, cpu, kept))
                    print(
                        f"\nrun {files} files, depth {depth}, {delay} ms, {number + 1}: "
                        f"{wall:.1f} s, CPU {cpu:.1f} s, load {load:.1f} to "
                        f"{os.getloadavg()[0]:.1f} on {os.cpu_count()} cores, "
                        f"{sum(kept.requests.values())} requests"
                    )
            assert all(run[2].requests == runs[0][2].requests for run in runs)
            _report(f"{files} files, depth {depth}, {delay} ms", files, runs)
        assert await _state(rig) == known
    finally:
        await pool.close()
