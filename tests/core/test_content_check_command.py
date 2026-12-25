"""``python -m brain.core.content_check`` (M12-32 criteria 8 and 9): its output, its exit codes,
and that neither output nor log names a hash, a key, the bucket or the endpoint.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator, Iterator

import pytest

from brain.core import content_check
from brain.core.content_check_calc import MISSING_REFUSAL, UNKNOWN_REFUSAL
from tests.core.conftest import S3Env
from tests.core.content_check_support import Bench, bench_on
from tests.worker.support import restored_logging

pytestmark = pytest.mark.anyio

NAMES = ["objects", "rows", "adopted", "lost_results", "lost_sources", "lost_unused", "foreign"]


@pytest.fixture(autouse=True)
def logging_restored() -> Iterator[None]:
    """A test that calls ``main`` in this process leaves the root logger as it was: a level that
    stays hides the records which tests of other files count."""
    with restored_logging():
        yield


@pytest.fixture
async def bench(s3_env: S3Env) -> AsyncIterator[Bench]:
    async with bench_on(s3_env) as made:
        yield made


async def command(bench: Bench, *arguments: str, **changed: str) -> tuple[int, str, str]:
    """The exit code, stdout and stderr of a process with the bench's settings and no others."""
    own = {k: v for k, v in os.environ.items() if not k.startswith("BRAIN_")}
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "brain.core.content_check",
        *arguments,
        env={**own, **bench.environment(), **changed},
        cwd="/",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(process.communicate(), 120)
    assert process.returncode is not None
    return process.returncode, out.decode(), err.decode()


def silent_about(bench: Bench, hashes: set[str], *texts: str) -> None:
    port = bench.endpoint.rsplit(":", 1)[-1]
    for text in texts:
        for secret in [bench.bucket, bench.endpoint, port, "sha256/", *hashes]:
            assert secret not in text
        assert "Traceback" not in text


def counts(text: str) -> dict[str, int]:
    return {
        name: int(number)
        for name, number in (
            line.split(": ") for line in text.splitlines() if not line.startswith("refused:")
        )
    }


async def test_a_dry_run_then_a_run_as_text_and_json(bench: Bench) -> None:
    await bench.blobs(3)
    bench.objects_only(2)
    await bench.rows_only(1)
    hashes = bench.objects() | await bench.hashes()
    before = await bench.snapshot()
    code, planned, log = await command(bench, "--dry-run")
    assert (code, list(counts(planned))) == (0, NAMES)
    assert counts(planned)["adopted"] == 2
    assert await bench.snapshot() == before
    silent_about(bench, hashes, planned, log)

    code, done, log = await command(bench)
    assert (code, done) == (0, planned)
    silent_about(bench, hashes, done, log)

    code, again, log = await command(bench, "--json")
    assert code == 0
    assert json.loads(again) == dict(zip(NAMES, [5, 5, 0, 0, 0, 0, 0], strict=True))
    silent_about(bench, hashes, again, log)


async def test_a_refusal_shows_the_counts_and_exits_3(bench: Bench) -> None:
    bench.objects_only(3)
    await bench.rows_only(11)
    hashes = bench.objects() | await bench.hashes()
    before = await bench.snapshot()
    for arguments in ([], ["--dry-run"]):
        code, out, log = await command(bench, *arguments)
        assert code == 3
        assert counts(out)["adopted"] == 3
        assert out.splitlines()[-2:] == [
            f"refused: {MISSING_REFUSAL}",
            f"refused: {UNKNOWN_REFUSAL}",
        ]
        silent_about(bench, hashes, out, log)
    code, out, log = await command(bench, "--json")
    assert (code, json.loads(out)["refused"]) == (3, [MISSING_REFUSAL, UNKNOWN_REFUSAL])
    assert await bench.snapshot() == before
    code, out, _ = await command(bench, "--allow-missing")
    assert (code, out.splitlines()[-1]) == (3, f"refused: {UNKNOWN_REFUSAL}")
    code, out, _ = await command(bench, "--allow-missing", "--allow-unknown")
    assert (code, counts(out)["adopted"]) == (0, 3)


@pytest.mark.parametrize(
    ("changed", "code", "said"),
    [
        ({"BRAIN_CONTENT_STORE_ENDPOINT": "http://127.0.0.1:9"}, 1, "ContentStoreUnavailable"),
        ({"BRAIN_CONTENT_STORE_BUCKET": "brain-test-no-such-bucket"}, 1, "ContentStore"),
        ({"BRAIN_DATABASE_PORT": "9"}, 1, "OperationalError"),
        ({"BRAIN_SECRETS_DIR": "/nonexistent"}, 2, "secret"),
        ({"BRAIN_DATABASE_PORT": "not-a-port"}, 2, "invalid settings"),
    ],
)
async def test_a_failure_is_its_class_and_nothing_else(
    bench: Bench, changed: dict[str, str], code: int, said: str
) -> None:
    await bench.blobs(1)
    await bench.rows_only(1)
    before = await bench.snapshot()
    got, out, err = await command(bench, **changed)
    assert (got, out) == (code, "")
    assert said in err
    assert "not-a-port" not in err
    silent_about(bench, bench.objects() | await bench.hashes(), err)
    assert await bench.snapshot() == before


@pytest.mark.parametrize("arguments", [["--allow"], ["--allow-miss"], ["--force"], ["now"]])
def test_a_usage_error_exits_2(arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        content_check.main(arguments)
    assert stopped.value.code == 2


def test_the_help_of_allow_unknown_says_what_it_leads_to() -> None:
    said = " ".join(content_check.parser().format_help().split())
    assert "the next purge deletes, for good, those that nothing refers to" in said


async def test_a_limit_reached_in_the_second_pass_exits_1(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    await bench.blobs(12)
    hashes = bench.objects()
    for name, value in bench.environment().items():
        monkeypatch.setenv(name, value)
    store = bench.hooked()

    async def emptied() -> None:
        bench.empty_bucket()

    store.before_second_pass = emptied
    monkeypatch.setattr(content_check, "S3ContentStore", lambda *_: store)
    assert await asyncio.to_thread(content_check.main, []) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "content_check: LimitReached" in err
    silent_about(bench, hashes, err)
    assert len(await bench.rows()) == 2
