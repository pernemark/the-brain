"""Start-up order and refusals of the composition root (M04-12 criterion 4).

Recording fakes stand in for each step to show the order; the CA bundle refusals use the real
``fetch_transport.tls_context``, and the backend cases the real PostgreSQL, to show that a refused
start changes no job. Synthetic data only; the canary is ``LEAK-CANARY-CAFILE``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.config import Settings
from brain.core import connector_api, db, engine, fetch_transport
from brain.core import log as core_log
from brain.core.content_ledger import ConnectionProvider
from brain.core.engine_env import Env
from brain.core.job_registry import AFTER_RUN, InvalidRegistration, JobHandler
from brain.core.job_types import Job
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.testing.fake_content_store import FakeContentStore
from brain.worker import composition
from brain.worker.composition import StartupRefused
from tests.worker.support import enqueue, job_rows, settings_for

pytestmark = pytest.mark.anyio
CANARY = "LEAK-CANARY-CAFILE"
WAIT = 30.0


def unique_type() -> str:
    return f"ws{uuid4().hex[:8]}"


def connector_entry(connector_type: str) -> tuple[str, connector_api.ConnectorFactory]:
    connector = FakeConnector(
        FakeBackend(),
        connector_type=connector_type,
        principal_namespaces=frozenset({connector_type}),
    )
    return (connector_type, lambda: connector)


async def handle(job: Job) -> None:
    del job


class Steps:
    """Every step of ``composition.run`` replaced by a recording fake that calls the real one where
    that does no I/O (``configure``, ``check_pool``, ``tls_context``, ``register``)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.seen: list[str] = []
        self.serve_error: BaseException | None = None
        self.handlers: tuple[JobHandler, ...] = ()
        self.handlers_error: Exception | None = None
        seen = self.seen

        def wrap(module: Any, name: str) -> None:
            real = getattr(module, name)

            def recording(*args: Any, **kwargs: Any) -> Any:
                seen.append(name)
                return real(*args, **kwargs)

            monkeypatch.setattr(module, name, recording)

        wrap(core_log, "configure")
        wrap(engine, "check_pool")
        wrap(fetch_transport, "tls_context")
        wrap(connector_api, "register")

        class FakeDatabase:
            def __init__(self, settings: Settings) -> None:
                del settings
                seen.append("database")

            async def open(self) -> None:
                seen.append("database_open")

            async def close(self) -> None:
                seen.append("database_close")

            def connection(self) -> Any:
                raise AssertionError("no connection in the order tests")

        async def serve(env: Env, stop_event: asyncio.Event, *, extra: Any = ()) -> None:
            del env, stop_event, extra
            seen.append("serve")
            if self.serve_error is not None:
                raise self.serve_error

        monkeypatch.setattr(db, "Database", FakeDatabase)
        monkeypatch.setattr(engine, "serve", serve)

    def store(self, settings: Settings, connect: ConnectionProvider) -> FakeContentStore:
        del settings
        self.seen.append("store")
        return FakeContentStore(connect)

    async def job_handlers(
        self, env: Env, resources: contextlib.AsyncExitStack
    ) -> tuple[JobHandler, ...]:
        del env
        self.seen.append("job_handlers")

        async def close() -> None:
            self.seen.append("resource_close")

        resources.push_async_callback(close)
        if self.handlers_error is not None:
            raise self.handlers_error
        return self.handlers

    async def run(self, settings: Settings, **options: Any) -> None:
        options.setdefault("connectors", ())
        await asyncio.wait_for(
            composition.run(
                settings,
                asyncio.Event(),
                job_handlers=self.job_handlers,
                store_factory=self.store,
                **options,
            ),
            WAIT,
        )


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch) -> Steps:
    return Steps(monkeypatch)


START = ["configure", "check_pool", "tls_context"]
OPENED = ["database", "database_open", "store", "job_handlers"]


async def test_the_steps_run_in_order_and_the_stack_closes_in_reverse(steps: Steps) -> None:
    steps.handlers = (JobHandler("wkorder", handle, AFTER_RUN),)
    await steps.run(Settings(), connectors=(connector_entry(unique_type()),))
    assert steps.seen == [
        *START,
        "register",
        *OPENED,
        "serve",
        "resource_close",
        "database_close",
    ]


async def test_the_stack_closes_when_serve_raises(steps: Steps) -> None:
    steps.serve_error = RuntimeError("synthetic serve failure")
    with pytest.raises(RuntimeError, match="synthetic serve failure"):
        await steps.run(Settings())
    assert steps.seen[-3:] == ["serve", "resource_close", "database_close"]


async def test_the_stack_closes_when_the_run_is_cancelled(steps: Steps) -> None:
    steps.serve_error = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await steps.run(Settings())
    assert steps.seen[-3:] == ["serve", "resource_close", "database_close"]


@pytest.mark.parametrize(
    ("fields", "setting"),
    [
        ({"database_pool_max": 1, "database_pool_min": 1}, "BRAIN_DATABASE_POOL_MAX"),
        ({"database_pool_max": 4, "worker_concurrency": 3}, "BRAIN_WORKER_CONCURRENCY"),
    ],
)
async def test_a_small_pool_is_refused_before_any_connector_is_registered(
    steps: Steps, fields: dict[str, int], setting: str
) -> None:
    with pytest.raises(StartupRefused) as refused:
        await steps.run(Settings.model_validate(fields), connectors=(connector_entry("ws-pool"),))
    assert refused.value.code == "pool_too_small"
    assert setting in str(refused.value)
    assert steps.seen == ["configure", "check_pool"]
    assert "ws-pool" not in connector_api.registered_types()


def bad_ca_files(tmp_path: Path) -> dict[str, Path]:
    missing = tmp_path / f"{CANARY}-missing.pem"
    directory = tmp_path / f"{CANARY}-directory"
    directory.mkdir()
    junk = tmp_path / f"{CANARY}-junk.pem"
    junk.write_text(f"-----BEGIN CERTIFICATE-----\n{CANARY}\n-----END CERTIFICATE-----\n")
    return {"missing": missing, "directory": directory, "junk": junk}


@pytest.mark.parametrize("case", ["missing", "directory", "junk"])
async def test_a_bad_ca_bundle_is_refused_before_the_database_is_opened(
    steps: Steps, tmp_path: Path, case: str
) -> None:
    settings = Settings(fetch_ca_file=bad_ca_files(tmp_path)[case])
    with pytest.raises(StartupRefused) as refused:
        await steps.run(settings, connectors=(connector_entry("ws-ca"),))
    assert refused.value.code == "fetch_ca_file"
    assert steps.seen == START
    assert "ws-ca" not in connector_api.registered_types()


def leaked(value: object) -> bool:
    return CANARY in str(value) or CANARY in repr(value)


@pytest.mark.parametrize("case", ["missing", "directory", "junk"])
async def test_a_ca_bundle_refusal_names_the_setting_and_never_the_path_or_content(
    tmp_path: Path,
    case: str,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = Settings(fetch_ca_file=bad_ca_files(tmp_path)[case], log_level="DEBUG")
    caplog.set_level(logging.DEBUG)
    with pytest.raises(StartupRefused) as refused:
        await composition.run(settings, asyncio.Event(), connectors=())
    error = refused.value
    assert error.code == "fetch_ca_file"
    assert "BRAIN_FETCH_CA_FILE" in str(error)
    assert error.__cause__ is None
    assert error.__context__ is None
    for value in (str(error), repr(error), error.args, error.__cause__, error.__context__):
        assert not leaked(value)
    causes = [r for r in caplog.records if r.getMessage() == "worker_startup_refused_cause"]
    assert len(causes) == 1
    assert causes[0].levelno == logging.DEBUG
    fields = getattr(causes[0], "fields", {})
    assert set(fields) == {"code", "error_type"}
    assert fields["code"] == "fetch_ca_file"
    assert str(fields["error_type"]).isidentifier()
    for record in caplog.records:
        assert not leaked(record.getMessage())
        assert not leaked(record.args)
        assert not leaked(getattr(record, "fields", None))
        assert record.exc_info is None
    captured = capsys.readouterr()
    assert not leaked(captured.out)
    assert not leaked(captured.err)
    assert "worker_startup_refused_cause" in captured.out


async def test_a_refused_connector_registration_stops_before_the_database(steps: Steps) -> None:
    with pytest.raises(StartupRefused) as refused:
        await steps.run(Settings(), connectors=(("Not A Type", connector_entry("ws-x")[1]),))
    assert refused.value.code == "connector_registration"
    assert refused.value.__context__ is None
    assert steps.seen == [*START, "register"]


async def test_a_duplicate_connector_type_is_refused(steps: Steps) -> None:
    entry = connector_entry(unique_type())
    with pytest.raises(StartupRefused) as refused:
        await steps.run(Settings(), connectors=(entry, entry))
    assert refused.value.code == "connector_registration"
    assert "database" not in steps.seen


async def test_a_failing_job_handlers_is_refused_and_closes_the_stack(steps: Steps) -> None:
    steps.handlers_error = RuntimeError("synthetic build failure")
    with pytest.raises(StartupRefused) as refused:
        await steps.run(Settings())
    assert refused.value.code == "job_registration"
    assert refused.value.__context__ is None
    assert steps.seen == [*START, *OPENED, "resource_close", "database_close"]


async def test_an_invalid_registration_is_refused_before_serve(steps: Steps) -> None:
    steps.handlers = (JobHandler("wkdup", handle), JobHandler("wkdup", handle))
    with pytest.raises(StartupRefused) as refused:
        await steps.run(Settings())
    assert refused.value.code == "job_registration"
    assert "serve" not in steps.seen


async def test_an_invalid_registration_from_serve_is_refused(steps: Steps) -> None:
    steps.serve_error = InvalidRegistration("a kind is registered twice")
    with pytest.raises(StartupRefused) as refused:
        await steps.run(Settings())
    assert refused.value.code == "job_registration"
    assert refused.value.__context__ is None
    assert steps.seen[-2:] == ["resource_close", "database_close"]


# --- backend: a refused start changes no job ---------------------------------------------------


async def raising_handlers(env: Env, resources: contextlib.AsyncExitStack) -> tuple[JobHandler]:
    del env, resources
    raise RuntimeError("synthetic build failure")


async def duplicate_handlers(
    env: Env, resources: contextlib.AsyncExitStack
) -> tuple[JobHandler, ...]:
    del env, resources
    return (JobHandler("wkextract", handle), JobHandler("wkextract", handle))


async def no_handlers(env: Env, resources: contextlib.AsyncExitStack) -> tuple[JobHandler, ...]:
    del env, resources
    return ()


Case = Callable[[Path], tuple[dict[str, Any], dict[str, Any]]]
CASES: dict[str, tuple[str, Case]] = {
    "pool": (
        "pool_too_small",
        lambda tmp: ({"database_pool_max": 1, "database_pool_min": 1}, {}),
    ),
    "ca": ("fetch_ca_file", lambda tmp: ({"fetch_ca_file": tmp / f"{CANARY}.pem"}, {})),
    "connector": (
        "connector_registration",
        lambda tmp: ({}, {"connectors": (("Not A Type", connector_entry("ws-y")[1]),)}),
    ),
    "job-build": ("job_registration", lambda tmp: ({}, {"job_handlers": raising_handlers})),
    "job-invalid": ("job_registration", lambda tmp: ({}, {"job_handlers": duplicate_handlers})),
}


@pytest.mark.parametrize("case", sorted(CASES))
async def test_a_refused_start_changes_no_job(
    own_database_url: str, tmp_path: Path, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A case that passes no connectors registers the real CONNECTORS, so give each one a registry
    # of its own: the process-wide one refuses a type twice.
    monkeypatch.setattr(connector_api, "register", connector_api.Registry().register)
    code, build = CASES[case]
    fields, options = build(tmp_path)
    settings = settings_for(own_database_url, tmp_path / "secrets", **fields)
    await enqueue(own_database_url, "sync", f"sync:{uuid4()}", {"source_id": str(uuid4())})
    await enqueue(own_database_url, "wkextract", f"wkextract:{uuid4()}")
    before = await job_rows(own_database_url)
    options.setdefault("job_handlers", no_handlers)
    with pytest.raises(StartupRefused) as refused:
        await asyncio.wait_for(
            composition.run(
                settings,
                asyncio.Event(),
                store_factory=lambda s, c: FakeContentStore(c),
                **options,
            ),
            WAIT,
        )
    assert refused.value.code == code
    await asyncio.sleep(0.2)
    after = await job_rows(own_database_url)
    assert after == before
    assert {row[2] for row in after} == {"queued"}
