"""The worker process (M04-12 criterion 5): ``python -m brain.worker`` in a subprocess with test
settings, its signals, exit codes and logs.

The subprocess cannot take test registrations, so the run of a fake pipeline kind is shown
in-process with ``composition.run``, and the signal cases run ``brain.worker.main.main`` through
``tests.worker.worker_launcher``, which registers one fake kind first. Real PostgreSQL; synthetic
data only. No case's stdout or stderr may hold a secret value of its settings.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from brain.config import Settings
from brain.core.engine_env import Env
from brain.core.job_registry import JobHandler
from brain.core.job_types import Job
from brain.testing.fake_content_store import FakeContentStore
from brain.worker import composition, main
from tests.worker.support import (
    SECRET_CANARY,
    database_fields,
    enqueue,
    password_of,
    settings_for,
    state_of,
    store_secrets,
    until,
)

pytestmark = pytest.mark.anyio
REPO = Path(__file__).resolve().parents[2]
WAIT = 30.0
REFUSAL_BOUND = 20.0  # seconds from start to the exit of a refused start
VALUE_CANARY = "LEAK-CANARY-VALUE"


@dataclass
class Worker:
    process: subprocess.Popen[bytes]
    out: Path
    err: Path
    secrets: tuple[str, ...]

    def output(self) -> str:
        return self.out.read_text(errors="replace") + self.err.read_text(errors="replace")

    def wait(self, seconds: float = WAIT) -> int:
        code = self.process.wait(timeout=seconds)
        text = self.output()
        for secret in self.secrets:
            assert secret not in text, "a secret value reached stdout or stderr"
        return code

    def wait_for_text(self, text: str, seconds: float = WAIT) -> None:
        deadline = time.monotonic() + seconds
        while text not in self.output():
            assert self.process.poll() is None, self.output()[-2000:]
            assert time.monotonic() < deadline, f"no {text!r} in time"
            time.sleep(0.05)


def worker_env(url: str, tmp_path: Path, **variables: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("BRAIN_")}
    secrets_dir = tmp_path / "secrets"
    fields = database_fields(url, secrets_dir)
    store_secrets(secrets_dir, f"{SECRET_CANARY}-access", f"{SECRET_CANARY}-secret")
    env.update(
        {
            "BRAIN_SECRETS_DIR": str(secrets_dir),
            "BRAIN_DATABASE_HOST": fields["database_host"],
            "BRAIN_DATABASE_PORT": str(fields["database_port"]),
            "BRAIN_DATABASE_NAME": fields["database_name"],
            "BRAIN_DATABASE_USER": fields["database_user"],
            "BRAIN_SCHEDULER_TICK_SECONDS": "1",
            "BRAIN_LOG_LEVEL": "DEBUG",
            "PYTHONPATH": os.pathsep.join([str(REPO / "src"), str(REPO)]),
        }
    )
    env.update(variables)
    return env


@contextlib.contextmanager
def started(url: str, tmp_path: Path, *args: str, **variables: str) -> Iterator[Worker]:
    out, err = tmp_path / "stdout.txt", tmp_path / "stderr.txt"
    with out.open("wb") as stdout, err.open("wb") as stderr:
        process = subprocess.Popen(
            [sys.executable, "-m", *args],
            cwd=tmp_path,
            env=worker_env(url, tmp_path, **variables),
            stdout=stdout,
            stderr=stderr,
        )
    secrets = tuple(s for s in (password_of(url), SECRET_CANARY) if s)
    worker = Worker(process, out, err, secrets)
    try:
        yield worker
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=WAIT)


# --- in-process: a queued job of a test-registered kind is leased and run ----------------------


async def test_the_composition_leases_a_queued_job_of_a_registered_kind(
    own_database_url: str, tmp_path: Path
) -> None:
    kind = f"wk_{uuid4().hex[:8]}"
    ran: list[UUID] = []

    async def job_handlers(
        env: Env, resources: contextlib.AsyncExitStack
    ) -> tuple[JobHandler, ...]:
        del env, resources

        async def run(job: Job) -> None:
            ran.append(job.id)

        return (JobHandler(kind, run, None),)

    job_id = await enqueue(own_database_url, kind, f"{kind}:one")
    settings = settings_for(own_database_url, tmp_path / "secrets")
    stop = asyncio.Event()
    task = asyncio.create_task(
        composition.run(
            settings,
            stop,
            connectors=(),
            job_handlers=job_handlers,
            store_factory=lambda s, c: FakeContentStore(c),
        )
    )
    try:

        async def succeeded() -> bool:
            return await state_of(own_database_url, job_id) == "succeeded"

        await until(succeeded)
    finally:
        stop.set()
        await asyncio.wait_for(task, WAIT)
    assert ran == [job_id]


# --- subprocesses ------------------------------------------------------------------------------


def launcher_args(kind: str, directory: Path) -> tuple[str, ...]:
    return ("tests.worker.worker_launcher", kind, str(directory))


async def test_sigterm_lets_the_running_job_finish_and_exits_0(
    own_database_url: str, tmp_path: Path
) -> None:
    kind = f"wk_{uuid4().hex[:8]}"
    job_id = await enqueue(own_database_url, kind, f"{kind}:one")
    with started(own_database_url, tmp_path, *launcher_args(kind, tmp_path)) as worker:
        worker.wait_for_text("worker_started")
        await until(lambda: _exists(tmp_path / "started"))
        worker.process.send_signal(signal.SIGTERM)
        worker.wait_for_text("worker_stopping")
        await asyncio.sleep(1.0)
        assert worker.process.poll() is None, "the worker exited before its job finished"
        assert await state_of(own_database_url, job_id) == "running"
        (tmp_path / "release").write_text("go\n")
        assert worker.wait() == 0
    assert await state_of(own_database_url, job_id) == "succeeded"
    assert "worker_stopped" in worker.output()


async def test_a_second_signal_cancels_and_exits_1_with_the_job_left_running(
    own_database_url: str, tmp_path: Path
) -> None:
    kind = f"wk_{uuid4().hex[:8]}"
    job_id = await enqueue(own_database_url, kind, f"{kind}:one")
    with started(own_database_url, tmp_path, *launcher_args(kind, tmp_path)) as worker:
        worker.wait_for_text("worker_started")
        await until(lambda: _exists(tmp_path / "started"))
        worker.process.send_signal(signal.SIGTERM)
        worker.wait_for_text("worker_stopping")
        worker.process.send_signal(signal.SIGINT)
        assert worker.wait() == 1
    assert await state_of(own_database_url, job_id) == "running"
    assert "worker_cancelled" in worker.output()
    assert "worker_stopped" not in worker.output()


async def _exists(path: Path) -> bool:
    return path.exists()


def test_the_worker_module_starts_and_stops_cleanly_on_sigterm(
    own_database_url: str, tmp_path: Path
) -> None:
    with started(own_database_url, tmp_path, "brain.worker") as worker:
        worker.wait_for_text("worker_started")
        worker.process.send_signal(signal.SIGTERM)
        assert worker.wait() == 0
    assert "worker_stopped" in worker.output()


def test_a_bad_ca_bundle_exits_2_within_the_bound(own_database_url: str, tmp_path: Path) -> None:
    ca_file = tmp_path / "LEAK-CANARY-CAFILE.pem"
    ca_file.write_text("LEAK-CANARY-CAFILE junk\n")
    begun = time.monotonic()
    with started(
        own_database_url, tmp_path, "brain.worker", BRAIN_FETCH_CA_FILE=str(ca_file)
    ) as worker:
        assert worker.wait(REFUSAL_BOUND) == 2
    assert time.monotonic() - begun < REFUSAL_BOUND
    output = worker.output()
    assert "worker_startup_refused" in output
    assert '"code": "fetch_ca_file"' in output
    assert "LEAK-CANARY-CAFILE" not in output


def test_an_argument_exits_2_with_the_usage_line(own_database_url: str, tmp_path: Path) -> None:
    with started(own_database_url, tmp_path, "brain.worker", "--once") as worker:
        assert worker.wait() == 2
    assert worker.err.read_text().strip() == main.USAGE
    assert worker.out.read_text() == ""


def test_a_settings_error_exits_2_naming_the_key_not_the_value(
    own_database_url: str, tmp_path: Path
) -> None:
    with started(
        own_database_url, tmp_path, "brain.worker", BRAIN_DATABASE_PORT=VALUE_CANARY
    ) as worker:
        assert worker.wait() == 2
    assert "database_port" in worker.err.read_text()
    assert VALUE_CANARY not in worker.output()


# --- main's exit codes with a fake run ---------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "code", "event"),
    [
        (composition.StartupRefused("job_registration"), 2, "worker_startup_refused"),
        (RuntimeError(f"{VALUE_CANARY} text"), 1, "worker_crashed"),
        (None, 0, "worker_stopped"),
    ],
)
async def test_main_maps_the_outcome_to_its_exit_code_and_log(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception | None,
    code: int,
    event: str,
) -> None:
    async def run(settings: Settings, stop_event: asyncio.Event) -> None:
        del settings, stop_event
        if error is not None:
            raise error

    monkeypatch.setattr(composition, "run", run)
    caplog.set_level(logging.INFO)
    assert await main.serve(Settings()) == code
    records = [r for r in caplog.records if r.name == main.logger.name]
    assert [r.getMessage() for r in records] == [event]
    assert VALUE_CANARY not in str(getattr(records[0], "fields", ""))
    if event == "worker_crashed":
        assert getattr(records[0], "fields", None) == {"error_type": "RuntimeError"}
    if event == "worker_startup_refused":
        assert getattr(records[0], "fields", None) == {"code": "job_registration"}
