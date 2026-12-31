"""Harness of the console process (M13-7): the real entry point in a process of its own, on a real
database and real directories, with a real token file. Synthetic data only.

Nothing here sleeps for a fixed time: the child says on a pipe what it has reached, its log is read
as it comes, and every wait has a limit.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import psycopg

from brain.core.source_secret_names_policy import source_secret_name
from tests.worker.support import database_fields, password_of

REPO = Path(__file__).resolve().parents[2]
TYPE = "synthetic"
LIMIT = 30.0
API = "/api/sources"
VALUE = "canary-credential-value"
ENTERED = {"token_ref": "console:token"}


def free_ports(count: int) -> list[int]:
    """``count`` different free ports: each socket stays open until the last port is chosen, or
    the system may give the same port twice. Another process can still take one before its use."""
    with contextlib.ExitStack() as held:
        found = [held.enter_context(socket.socket()) for _ in range(count)]
        for each in found:
            each.bind(("127.0.0.1", 0))
        return [int(each.getsockname()[1]) for each in found]


def free_port() -> int:
    """One port. A process that needs two or more takes them from one :func:`free_ports`."""
    return free_ports(1)[0]


class Site:
    """What a deployment has around the process: its settings, secrets and database. ``user_url``:
    the process's own database user, when it is not the owner of ``url`` (M12-36)."""

    def __init__(self, url: str, base: Path, user_url: str | None = None) -> None:
        self.url = url
        self.secrets = base / "canary-secrets"
        self.entered = base / "canary-entered"
        self.entered.mkdir(mode=0o750)
        # ``http_port`` is for a test that starts the read API or the readers' MCP server.
        self.port, self.mcp_port, self.http_port = free_ports(3)
        self.fields: dict[str, Any] = database_fields(user_url or url, self.secrets) | {
            "operator_http_port": self.port,
            "operator_identities": '["operator"]',
            "source_secrets_dir": self.entered,
        }
        self.token = "canary-token-" + secrets.token_hex(24)
        self.write_token(self.token)

    def write_token(self, token: str, name: str = "operator_token") -> None:
        staged = self.secrets / "staged"
        staged.write_text(token + "\n")
        staged.replace(self.secrets / name)

    def serve_mcp(self) -> str:
        """The operator MCP server on its port, with its token file and its identity; the token."""
        self.fields["operator_mcp_http_port"] = self.mcp_port
        self.fields["operator_identities"] = '["operator", "operator-mcp"]'
        self.identity("operator-mcp")
        token = "canary-mcp-token-" + secrets.token_hex(24)
        self.write_token(token, "operator_mcp_token")
        return token

    def env(self) -> dict[str, str]:
        kept = {key: value for key, value in os.environ.items() if not key.startswith("BRAIN_")}
        found = {f"BRAIN_{key.upper()}": str(value) for key, value in self.fields.items()}
        return {**kept, **found}

    def canaries(self) -> list[str]:
        return [self.token, VALUE, "canary", password_of(self.url)]

    def sql(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        with psycopg.connect(self.url, autocommit=True) as conn:
            cursor = conn.execute(query.encode(), params)
            return [] if cursor.description is None else [tuple(r) for r in cursor.fetchall()]

    def identity(self, name: str = "operator") -> None:
        self.sql("INSERT INTO service_identities (name) VALUES (%s)", name)

    def command(self, module: str, *argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", module, *argv],
            cwd=REPO,
            env=self.env(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def file(self, source_id: str) -> Path:
        return self.entered / source_secret_name(UUID(source_id), "token")


def stated(source: dict[str, Any]) -> dict[str, Any]:
    """``source`` in the state in which it was read: what every request that approves, or whose
    answer leads to an approval, says of it (M13-40)."""
    return {
        "expected_digest": source["settings_digest"],
        "shown_state": source["source_state"],
    }


class ConsoleProcess:
    """One started process. Its requests run in threads, since one may be held."""

    def __init__(self, site: Site, *faults: str, kind: str = TYPE) -> None:
        self.site = site
        said_read, said = os.pipe()
        heard, self._heard = os.pipe()
        self.child = subprocess.Popen(
            [
                *(sys.executable, "-m", "tests.worker.console_launcher"),
                *(kind, str(said), str(heard), *faults),
            ],
            cwd=REPO,
            env=site.env(),
            pass_fds=(said, heard),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        os.close(said)
        os.close(heard)
        self.lines: list[str] = []
        self.err: list[str] = []
        self._changed = threading.Condition()
        self._said: queue.Queue[str] = queue.Queue()
        self._readers = [
            threading.Thread(target=self._read, args=(self.child.stdout, self.lines)),
            threading.Thread(target=self._read, args=(self.child.stderr, self.err)),
            threading.Thread(target=self._listen, args=(said_read,)),
        ]
        for reader in self._readers:
            reader.start()
        self.client = httpx.Client(
            base_url=f"http://127.0.0.1:{site.port}",
            timeout=LIMIT,
            headers={"Authorization": f"Bearer {site.token}"},
            limits=httpx.Limits(max_keepalive_connections=0),
        )
        self.pool = ThreadPoolExecutor(32)
        self.stopped_at = 0.0

    def _read(self, stream: Any, into: list[str]) -> None:
        with stream:
            for line in stream:
                with self._changed:
                    into.append(line)
                    self._changed.notify_all()

    def _listen(self, descriptor: int) -> None:
        with os.fdopen(descriptor, encoding="ascii") as stream:
            for line in stream:
                self._said.put(line.rstrip("\n"))

    # --- what the process says ------------------------------------------------------------------

    def heard(self, expected: str) -> None:
        """Wait until the child says this line, which must be its next."""
        assert self._said.get(timeout=LIMIT) == expected, self.shown()

    def silent(self) -> bool:
        return self._said.empty()

    def go(self) -> None:
        """Release the fault that asked."""
        os.write(self._heard, b"go\n")

    def records(self) -> list[dict[str, Any]]:
        with self._changed:
            return [json.loads(line) for line in self.lines]

    def messages(self) -> list[str]:
        return [str(record["msg"]) for record in self.records()]

    def logged(self, text: str) -> None:
        """Wait until a record's message holds ``text``."""
        with self._changed:
            assert self._changed.wait_for(
                lambda: any(text in line for line in self.lines) or self.child.poll() is not None,
                LIMIT,
            )
            assert any(text in line for line in self.lines), self.shown()

    def shown(self) -> str:
        return "".join([*self.lines, *self.err])

    # --- driving it -----------------------------------------------------------------------------

    def listening(self) -> ConsoleProcess:
        self.logged("console_listening")
        return self

    def send(self, method: str, path: str, body: object = None, **more: Any) -> httpx.Response:
        return self.client.request(method, path, json=body, **more)

    def mcp(self, method: str, path: str, body: object = None, **more: Any) -> httpx.Response:
        """A request to the port of the operator MCP server."""
        return self.send(method, f"http://127.0.0.1:{self.site.mcp_port}{path}", body, **more)

    def later(self, method: str, path: str, body: object = None, **more: Any) -> Future[Any]:
        """The request in a thread; its result is the answer, or the error of the connection."""

        def ask() -> httpx.Response | httpx.TransportError:
            try:
                return self.send(method, path, body, **more)
            except httpx.TransportError as error:
                return error

        return self.pool.submit(ask)

    def source(self, method: str, path: str, body: object = None) -> dict[str, Any]:
        response = self.send(method, API + path, body)
        assert response.status_code in (200, 201), (response.text, self.shown())
        found: dict[str, Any] = response.json()["source"]
        return found

    def add(
        self, settings: dict[str, Any], name: str = "canary-wiki", kind: str = TYPE
    ) -> dict[str, Any]:
        body = {"name": name, "connector_type": kind, "settings": settings}
        return self.source("POST", "", {**body, "schedule": None, "reconcile_schedule": None})

    def testing(self, source: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        """The request that tests the connection of ``source`` as it was read."""
        body = {"expected_digest": source["settings_digest"]}
        return "POST", f"{API}/{source['id']}/test", body

    def storing(self, source: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        """The request that stores the credential of ``source``."""
        body = {**stated(source), "value": VALUE}
        return "PUT", f"{API}/{source['id']}/credentials/token", body

    def stop(self, number: int) -> None:
        self.stopped_at = time.monotonic()
        self.child.send_signal(number)

    def ended(self, limit: float = LIMIT) -> tuple[int, float]:
        """The exit code, and the seconds since :meth:`stop`."""
        code = self.child.wait(limit)
        took = time.monotonic() - self.stopped_at
        for reader in self._readers:
            reader.join(LIMIT)
        return code, took

    def last(self) -> dict[str, Any]:
        """The last record of a process that has ended."""
        return self.records()[-1]

    def clean(self) -> None:
        """No canary, and no traceback, in anything it wrote."""
        text = self.shown()
        assert "Traceback" not in text
        for canary in self.site.canaries():
            assert canary not in text, canary

    def close(self) -> None:
        self.child.kill()
        self.child.wait(LIMIT)
        for reader in self._readers:
            reader.join(LIMIT)
        self.pool.shutdown(cancel_futures=True)
        self.client.close()
        os.close(self._heard)


@contextlib.contextmanager
def started(
    site: Site, *faults: str, wait: bool = True, kind: str = TYPE
) -> Iterator[ConsoleProcess]:
    """The process, listening unless told otherwise; killed at the end."""
    process = ConsoleProcess(site, *faults, kind=kind)
    try:
        yield process.listening() if wait else process
        process.clean()
    finally:
        process.close()


def until(condition: Callable[[], Any], limit: float = LIMIT) -> Any:
    """Poll a state that nothing announces (another connection's lock, ``/proc``)."""
    deadline = time.monotonic() + limit
    while not (found := condition()):
        assert time.monotonic() < deadline, "never true"
        time.sleep(0.02)
    return found
