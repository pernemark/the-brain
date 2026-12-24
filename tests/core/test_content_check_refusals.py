"""When the bucket check refuses (M12-32 criteria 6 and 7): the wrong bucket or the wrong database
must lose nothing. On real PostgreSQL and the S3 stand-in. Synthetic content only.

Every refusal is checked three ways: nothing is written, a dry run says the same, and the flag
that does not belong to it changes nothing.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import pytest

from brain.core.content_check_calc import MISSING_REFUSAL, UNKNOWN_REFUSAL
from tests.core.conftest import S3Env
from tests.core.content_check_support import Bench, bench_on

pytestmark = pytest.mark.anyio

YOUNG = timedelta(hours=1)
FLAG = {MISSING_REFUSAL: "allow_missing", UNKNOWN_REFUSAL: "allow_unknown"}


@pytest.fixture
async def bench(s3_env: S3Env) -> AsyncIterator[Bench]:
    async with bench_on(s3_env) as made:
        yield made


async def refused(bench: Bench, *reasons: str, **counts: int) -> None:
    """The check refuses for exactly these reasons, with these counts, and writes nothing: also
    dry, and also with the flags of the reasons that do not hold."""
    before = await bench.snapshot()
    others: dict[str, Any] = {f: True for reason, f in FLAG.items() if reason not in reasons}
    for flags in ({}, {"dry_run": True}, others, {**others, "dry_run": True}):
        report = await bench.check(**flags)
        assert report.refused == reasons
        shown = report.counts.shown()
        assert {name: shown[name] for name in counts} == counts
        assert await bench.snapshot() == before


async def test_an_empty_bucket_is_refused_although_few_rows_would_go(bench: Bench) -> None:
    await bench.rows_only(5)
    await refused(bench, MISSING_REFUSAL, objects=0, rows=5, lost_unused=5)
    report = await bench.check(allow_missing=True)
    assert (report.refused, report.counts.lost_unused) == ((), 5)
    assert await bench.rows() == []


async def test_an_empty_bucket_with_only_young_rows_is_not_refused(bench: Bench) -> None:
    await bench.rows_only(5, YOUNG)
    assert (await bench.check()).refused == ()
    assert len(await bench.rows()) == 5


async def test_an_empty_bucket_beside_an_empty_ledger_is_not_refused(bench: Bench) -> None:
    assert (await bench.check()).refused == ()


@pytest.mark.parametrize(("known", "lost"), [(89, 11), (139, 16)])
async def test_more_than_ten_and_one_in_ten_missing_is_refused(
    bench: Bench, known: int, lost: int
) -> None:
    await bench.blobs(known)
    await bench.rows_only(lost)
    await refused(bench, MISSING_REFUSAL, objects=known, rows=known + lost, lost_unused=lost)
    report = await bench.check(allow_missing=True)
    assert (report.refused, report.counts.lost_unused) == ((), lost)
    await bench.agree()


@pytest.mark.parametrize(("known", "lost"), [(90, 10), (185, 15), (1, 10)])
async def test_ten_or_one_in_ten_missing_is_not_refused(
    bench: Bench, known: int, lost: int
) -> None:
    await bench.blobs(known)
    await bench.rows_only(lost)
    report = await bench.check()
    assert (report.refused, report.counts.lost_unused) == ((), lost)
    await bench.agree()


async def test_young_rows_are_not_in_the_share(bench: Bench) -> None:
    await bench.blobs(9)
    await bench.rows_only(11)
    await bench.blobs(200, YOUNG)
    await refused(bench, MISSING_REFUSAL, lost_unused=11)


@pytest.mark.parametrize("unknown", [1, 2])
async def test_one_or_two_unknown_objects_and_none_known(bench: Bench, unknown: int) -> None:
    foreign = bench.objects_only(unknown)
    await refused(bench, UNKNOWN_REFUSAL, objects=unknown, adopted=unknown, rows=0)
    await survives_a_purge(bench, foreign)


async def survives_a_purge(bench: Bench, foreign: list[str]) -> None:
    await bench.purge_a_day_later()
    assert set(foreign) <= bench.objects()


async def test_another_bucket_beside_an_empty_ledger(bench: Bench) -> None:
    foreign = bench.objects_only(200)
    await refused(bench, UNKNOWN_REFUSAL, objects=200, rows=0, adopted=200)
    await survives_a_purge(bench, foreign)


async def test_another_bucket_beside_old_rows_of_our_own(bench: Bench) -> None:
    foreign = bench.objects_only(200)
    await bench.rows_only(10)
    await refused(bench, UNKNOWN_REFUSAL, adopted=200, lost_unused=10)
    await survives_a_purge(bench, foreign)


async def test_another_bucket_beside_young_rows(bench: Bench) -> None:
    foreign = bench.objects_only(200)
    await bench.rows_only(20, YOUNG)
    await refused(bench, UNKNOWN_REFUSAL, adopted=200, rows=20, lost_unused=0)
    await survives_a_purge(bench, foreign)


async def test_a_bucket_shared_with_another_deployment(bench: Bench) -> None:
    foreign = bench.objects_only(200)
    await bench.blobs(200)
    await refused(bench, UNKNOWN_REFUSAL, objects=400, adopted=200)
    await survives_a_purge(bench, foreign)


async def test_three_unknown_objects_and_none_known(bench: Bench) -> None:
    foreign = bench.objects_only(3)
    await refused(bench, UNKNOWN_REFUSAL, adopted=3, rows=0)
    await survives_a_purge(bench, foreign)


async def test_a_young_row_of_an_object_makes_it_known(bench: Bench) -> None:
    await bench.blobs(1, YOUNG)
    bench.objects_only(3)
    assert (await bench.check()).counts.adopted == 3


async def test_the_flag_adopts_and_the_next_purge_deletes_what_nothing_names(
    bench: Bench,
) -> None:
    """What the documentation warns of."""
    foreign = bench.objects_only(200)
    report = await bench.check(allow_unknown=True)
    assert (report.refused, report.counts.adopted) == ((), 200)
    assert await bench.hashes() == set(foreign)
    assert await bench.purge_a_day_later() == 200
    assert bench.keys() == []


async def test_ten_unknown_are_adopted_and_eleven_are_refused(bench: Bench) -> None:
    await bench.blobs(200)
    bench.objects_only(10)
    report = await bench.check()
    assert (report.refused, report.counts.adopted) == ((), 10)
    bench.objects_only(11)
    await refused(bench, UNKNOWN_REFUSAL, objects=221, adopted=11)


async def test_both_reasons_take_both_flags(bench: Bench) -> None:
    foreign = bench.objects_only(3)
    await bench.rows_only(11)
    before = await bench.snapshot()
    both = (MISSING_REFUSAL, UNKNOWN_REFUSAL)
    cases: list[tuple[dict[str, Any], tuple[str, ...]]] = [
        ({}, both),
        ({"allow_missing": True}, (UNKNOWN_REFUSAL,)),
        ({"allow_unknown": True}, (MISSING_REFUSAL,)),
    ]
    for flags, reasons in cases:
        for dry_run in (False, True):
            assert (await bench.check(dry_run=dry_run, **flags)).refused == reasons
            assert await bench.snapshot() == before
    report = await bench.check(allow_missing=True, allow_unknown=True)
    assert (report.refused, report.counts.adopted, report.counts.lost_unused) == ((), 3, 11)
    assert await bench.hashes() == set(foreign)
