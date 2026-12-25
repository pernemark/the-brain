"""The check and the repair of the bucket, and its making, asked for by an operator (M13-22 criteria
1 to 3, 5, 7 and 11), through the loop of the request runner as ``brain_purge``: real PostgreSQL and
object store. Synthetic data only. Barriers and states decide, no time.

Mutations: an option of the repair given a default; ``refused`` of a repair shown as done."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.core import content_check
from brain.core.operator_request_process import Own
from brain.core.s3_content_store import S3ContentStore
from brain.operations import database_roles, runner_steps
from tests.core.conftest import S3Env, s3_env  # noqa: F401
from tests.core.content_check_support import Bench, bench_on
from tests.core.content_store_support import new_bucket_name
from tests.operations.database_role_support import RoleSet, role_set
from tests.operations.runner_support import (
    BOUND,
    BUCKET,
    CANARY,
    CHECK,
    Site,
    repair,
    report,
    site_on,
)

pytestmark = pytest.mark.anyio

MISSING, UNKNOWN = "too_many_missing", "too_many_unknown"


@pytest.fixture(scope="module")
def roles() -> Iterator[RoleSet]:
    with role_set() as made:
        yield made


@pytest.fixture
async def bench(roles: RoleSet, s3_env: S3Env) -> AsyncIterator[Bench]:  # noqa: F811
    async with bench_on(s3_env) as made:
        assert database_roles.execute("apply", roles.prefix, conninfo=made.url) == []
        yield made


@pytest.fixture
async def site(bench: Bench, roles: RoleSet, tmp_path: Path) -> Site:
    fields = {
        "content_store_endpoint": bench.endpoint,
        "content_store_bucket": bench.bucket,
        "content_store_region": "us-east-1",
    }
    made = site_on(bench.url, roles, tmp_path / "runner", fields)
    await made.identities()
    return made


async def torn(bench: Bench) -> set[str]:
    """More than each limit allows: eleven rows without an object, and eleven objects without a
    row; the hashes of all that is there."""
    await bench.blobs(3)
    await bench.rows_only(11)
    bench.objects_only(11)
    return bench.objects() | await bench.hashes()


async def test_a_check_says_what_the_command_counts(bench: Bench, site: Site) -> None:
    await bench.blobs(3)
    await bench.rows_only(1)
    before = await bench.snapshot()
    dry = await bench.check(dry_run=True)
    (found,) = await site.carried(await site.ask(CHECK))
    assert found.state == "done"
    assert report(found) == ("done", None, {"counts": dry.counts.shown(), "refused": []})
    assert await bench.snapshot() == before


@pytest.mark.parametrize(
    ("missing", "unknown", "refused"),
    [
        (False, False, [MISSING, UNKNOWN]),
        (True, False, [UNKNOWN]),
        (False, True, [MISSING]),
        (True, True, []),
    ],
)
async def test_each_pair_of_options(
    bench: Bench,
    site: Site,
    caplog: pytest.LogCaptureFixture,
    missing: bool,
    unknown: bool,
    refused: list[str],
) -> None:
    """Over both limits. That a repair would be refused is an answer of the check, and a failure of
    the repair, which wrote nothing."""
    caplog.set_level(logging.DEBUG)
    hashes = await torn(bench)
    before = await bench.snapshot()
    dry = (await bench.check(dry_run=True)).counts.shown()
    (asked,) = await site.carried(await site.ask(CHECK))
    (found,) = await site.carried(await site.ask(repair(missing=missing, unknown=unknown)))
    assert asked.state == "done"
    assert report(asked) == ("done", None, {"counts": dry, "refused": [MISSING, UNKNOWN]})
    shown = {"counts": dry, "refused": refused}
    if refused:
        assert (found.state, found.failed_code) == ("failed", "refused")
        assert report(found) == ("failed", "refused", shown)
        assert await bench.snapshot() == before
    else:
        assert found.state == "done"
        assert report(found) == ("done", None, shown)
        await bench.agree()
        assert len(await bench.hashes()) == 14
    records = [
        r for r in caplog.records if r.name.startswith("brain")
    ]  # the test's client logs too
    assert records
    said = json.dumps([asked.result, found.result]) + "".join(
        f"{r.getMessage()} {r.exc_text} {vars(r)}" for r in records
    )
    assert not [each for each in hashes if each in said]


async def test_a_repair_within_the_limits_needs_no_option(bench: Bench, site: Site) -> None:
    await bench.blobs(3)
    await bench.rows_only(10)
    bench.objects_only(10)
    (found,) = await site.carried(await site.ask(repair()))
    assert found.state == "done"
    counts = report(found)[2]["counts"]
    assert (counts["lost_unused"], counts["adopted"]) == (10, 10)
    await bench.agree()


async def test_nothing_without_a_person_and_both_options(bench: Bench, site: Site) -> None:
    await torn(bench)
    before = await bench.snapshot()
    whole = repair(missing=True, unknown=True)
    asked = [
        await site.ask(whole, needs_person=False),
        await site.ask({k: v for k, v in whole.items() if k != "allow_missing"}),
        await site.ask({k: v for k, v in whole.items() if k != "allow_unknown"}),
        await site.ask({**whole, "allow_missing": 1}),
        await site.ask(CHECK),
    ]
    found = await site.carried(*asked)
    codes = [each.failed_code for each in found]
    assert codes == ["not_confirmed", "invalid", "invalid", "invalid", None]
    assert await bench.snapshot() == before


async def test_no_default_lifts_a_limit(bench: Bench, site: Site) -> None:
    """Behind the look of the loop too: an option that is not there is an error, no answer."""
    await torn(bench)
    before = await bench.snapshot()
    asked = inspect.signature(content_check.execute).parameters
    options = ("dry_run", "allow_missing", "allow_unknown")
    assert all(asked[name].default is inspect.Parameter.empty for name in options)
    request = await site.get(await site.ask(CHECK))
    whole = repair(missing=True, unknown=True)
    for name in options[1:]:
        step = {k: v for k, v in whole.items() if k != name}
        with pytest.raises(KeyError, match=name):
            await runner_steps.ACTIONS["repair_content_store"](Own(site.settings()), request, step)
    assert await bench.snapshot() == before


async def test_a_bucket_that_changes_during_a_repair(
    bench: Bench, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second pass stops at the limit of the first; what it did until then stays done."""
    await bench.blobs(1)
    real, starts = S3ContentStore.stored, 0

    async def stored(store: S3ContentStore, after: str, limit: int) -> Any:
        nonlocal starts
        starts += after == ""
        if after == "" and starts == 2:
            bench.objects_only(11)
        return await real(store, after, limit)

    monkeypatch.setattr(S3ContentStore, "stored", stored)
    (found,) = await site.carried(await site.ask(repair()))
    assert (found.failed_code, report(found)) == ("incomplete", ("failed", "incomplete", None))
    assert len(await bench.hashes()) == 11  # one more than the limit is not written
    monkeypatch.setattr(S3ContentStore, "stored", real)
    (found,) = await site.carried(await site.ask(repair()))
    assert found.state == "done"
    await bench.agree()


async def test_a_stop_between_two_rows_of_a_repair(
    bench: Bench, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await bench.blobs(3)
    await bench.rows_only(3)
    bench.objects_only(3)
    real, asked, reached = S3ContentStore.exists, 0, asyncio.Event()

    async def exists(store: S3ContentStore, content_hash: str) -> bool:
        nonlocal asked
        asked += 1
        if asked == 4:
            reached.set()
            await asyncio.Event().wait()
        return await real(store, content_hash)

    monkeypatch.setattr(S3ContentStore, "exists", exists)
    before = await bench.hashes()
    number = await site.ask(repair())
    async with site.loop() as stop:
        await asyncio.wait_for(reached.wait(), BOUND)
        stop.set()
    found = await site.get(number)
    assert (found.failed_code, report(found)) == ("stopped", ("unknown", "stopped", None))
    changed = before ^ await bench.hashes()
    assert len(changed) == 3  # each row is one transaction, and the fourth was not kept
    monkeypatch.setattr(S3ContentStore, "exists", real)
    (found,) = await site.carried(await site.ask(repair()))
    assert found.state == "done"
    counts = report(found)[2]["counts"]
    assert counts["lost_unused"] + counts["adopted"] == 3
    await bench.agree()


async def test_the_bucket_is_made_or_found(bench: Bench, site: Site) -> None:
    await bench.blobs(1)
    before = await bench.snapshot()
    name = new_bucket_name()

    def names() -> set[str]:
        return {each["Name"] for each in bench.client.list_buckets()["Buckets"]}

    try:
        for bucket in (bench.bucket, name, name):
            (found,) = await site.carried(await site.ask(BUCKET), content_store_bucket=bucket)
            assert (found.state, report(found)) == ("done", ("done", None, None))
            assert bucket in names()
    finally:
        if name in names():
            bench.client.delete_bucket(Bucket=name)
    assert await bench.snapshot() == before


@pytest.mark.parametrize("step", [CHECK, repair(missing=True, unknown=True), BUCKET])
async def test_a_store_that_does_not_answer(
    bench: Bench, site: Site, step: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """No mistake of the platform. Every other error stays one, and says its class alone."""
    await torn(bench)
    before = await bench.snapshot()
    async with site.loop(content_store_endpoint="http://127.0.0.1:1"):  # nobody listens there
        found = await site.ended(await site.ask(step))
    outcome = ("unknown", "unavailable", None)
    assert (found.failed_code, report(found)) == ("unavailable", outcome)
    assert await bench.snapshot() == before

    async def broken(*_: object, **__: object) -> None:
        raise RuntimeError(CANARY)

    for name in ("stored", "ensure_bucket"):
        monkeypatch.setattr(S3ContentStore, name, broken)
    (found,) = await site.carried(await site.ask(step))
    shown = {"error_class": "RuntimeError"}
    assert (found.failed_code, report(found)) == ("error", ("unknown", "error", shown))
    assert await bench.snapshot() == before
