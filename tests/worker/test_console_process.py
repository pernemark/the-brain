"""The console process while it runs (``docs/work/M13-7.md`` criteria 1, 2, 4, 5 and 9): what
stops its start and what does not, its files and headers over a socket, the token read, and the
identity command against it. Real processes, database and directories. Synthetic data only."""

from __future__ import annotations

import os
import shutil
import socket
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from brain.operations import console_page
from brain.worker import console
from tests.console.stub import HEADERS
from tests.worker.console_process import (
    API,
    ENTERED,
    LIMIT,
    TYPE,
    Site,
    started,
    stated,
    until,
)

UNAUTHORIZED = {"detail": "invalid_credentials"}
IDENTITY = "brain.operations.operator_identity"


@pytest.fixture
def site(own_database_url: str, tmp_path: Path) -> Site:
    return Site(own_database_url, tmp_path)


def warnings(process: Any, text: str) -> list[dict[str, Any]]:
    return [each for each in process.records() if each["msg"] == text]


# --- criterion 4: the start -----------------------------------------------------------------------


def refused(site: Site, *argv: str) -> str:
    found = site.command("brain.worker.console", *argv)
    text = found.stdout + found.stderr
    assert found.returncode == 2, text
    assert "Traceback" not in text
    for canary in site.canaries():
        assert canary not in text
    return found.stderr


def test_an_argument_or_a_bad_setting_refuses_the_start(site: Site) -> None:
    assert refused(site, "--canary") == console.USAGE + "\n"
    site.fields["operator_http_port"] = "canary"
    assert refused(site).startswith("console: invalid settings\n  operator_http_port: ")


@pytest.mark.parametrize(
    ("setting", "value", "code"),
    [
        ("fetch_ca_file", "/canary/absent.pem", "fetch_ca_file"),
        ("operator_identities", '["Canary Name"]', "operator_identities"),
    ],
)
def test_a_refused_check_names_its_setting_only(
    site: Site, setting: str, value: str, code: str
) -> None:
    site.fields[setting] = value
    assert refused(site) == f"console: {console._TEXTS[code]}\n"


def test_a_refused_registration_stops_the_start(
    site: Site, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for key, value in site.fields.items():
        monkeypatch.setenv(f"BRAIN_{key.upper()}", str(value))
    assert console.main([], connectors=(("Canary Type", lambda: None),)) == 2  # type: ignore[arg-type, return-value]
    said = capsys.readouterr()
    assert said.err == "console: a connector registration was refused\n"
    assert '"code": "connector_registration"' in said.out
    assert "Canary" not in said.out


def test_a_missing_page_file_stops_the_start(
    site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for key, value in site.fields.items():
        monkeypatch.setenv(f"BRAIN_{key.upper()}", str(value))
    copy = tmp_path / "canary-page"
    shutil.copytree(console_page.DIRECTORY, copy)
    (copy / "static" / "toasts.js").unlink()
    monkeypatch.setattr(console_page, "DIRECTORY", copy)
    assert console.main([], connectors=()) == 2
    said = capsys.readouterr()
    assert said.err == "console: a file of the console page cannot be read\n"
    assert "canary" not in said.out


def test_a_port_in_use_stops_the_start(site: Site) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", site.port))
        taken.listen()
        text = refused(site)
    assert text == f"console: {console._TEXTS['listener']}\n"


def test_it_starts_with_nothing_but_its_settings_and_each_request_answers(site: Site) -> None:
    """No token file, no database, no directory and no identity."""
    site.fields |= {"database_port": 1, "source_secrets_dir": site.entered / "absent"}
    (site.secrets / "operator_token").unlink()
    with started(site) as process:
        assert process.send("GET", "/").status_code == 200
        assert process.send("GET", "/healthz").json() == {"status": "ok"}
        response = process.send("GET", API)
        assert (response.status_code, response.json()) == (401, UNAUTHORIZED)
        site.write_token(site.token)
        response = process.send("GET", API)
        assert (response.status_code, response.json()) == (503, {"detail": "unavailable"})
        assert warnings(process, "console has no operator") == []
        process.stop(15)
        assert process.ended()[0] == 0


def test_the_operator_is_listed_or_the_log_says_so(site: Site) -> None:
    site.identity()
    site.fields["operator_identities"] = '["other-operator"]'
    with started(site) as process:
        assert len(warnings(process, "console has no operator")) == 1
        assert process.send("GET", API).status_code == 403


def test_it_leases_no_job_and_queues_what_it_is_asked_to(site: Site) -> None:
    site.identity()
    with started(site) as process:
        source = process.add({})
        body = stated(source)
        assert process.send("POST", f"{API}/{source['id']}/enable", body).status_code == 200
        assert process.send("POST", f"{API}/{source['id']}/sync", {}).status_code == 202
        assert process.send("GET", "/metrics").text.startswith("# HELP brain_")
        listed = process.send("GET", API).json()
        assert listed["connector_types"] == [TYPE]
        assert site.sql("SELECT kind, state, attempts FROM jobs") == [("sync", "queued", 0)]


# --- criteria 1 and 2: the files over a socket ----------------------------------------------------


def raw(site: Site, target: bytes, method: bytes = b"GET") -> tuple[int, list[str], bytes]:
    """The status, header lines and body for a request target sent as it is."""
    with socket.create_connection(("127.0.0.1", site.port), timeout=20) as conn:
        conn.sendall(method + b" " + target + b" HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        data = b""
        while chunk := conn.recv(1 << 16):
            data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    status, *lines = head.decode("latin-1").split("\r\n")
    return int(status.split()[1]), lines, body


NOT_SERVED = [
    b"/index.html",
    b"/static",
    b"/static/",
    b"/static/index.html",
    b"/static/api.js/",
    b"/static/none.js",
    b"/static/API.js",
    b"/Static/api.js",
    b"/static//api.js",
    b"//static/api.js",
    b"/static/../index.html",
    b"/static/../static/api.js",
    b"/static/..%2findex.html",
    b"/static/%2e%2e/index.html",
    b"/static%2Fapi.js",
    b"/static%2fapi.js",
    b"/static/api%2Ejs",
    b"/static/%61pi.js",
    b"/static/api.js%00",
    b"/static/%00",
    b"/static/api.js%0A",
    b"/%0A",
    b"/%2e",
    b"/./",
    b"/static/..\\..\\app.py",
    b"/../operations/app.py",
    b"/static/%2Fetc%2Fpasswd",
    b"/static//etc/passwd",
]


def test_files_and_headers_over_a_socket(site: Site) -> None:
    with started(site) as process:
        for name in console_page.FILES:
            target = b"/" if name == "index.html" else b"/" + name.encode()
            status, lines, body = raw(site, target)
            assert (status, body) == (200, (console_page.DIRECTORY / name).read_bytes())
            assert six(lines), name
        unknown = raw(site, b"/none")
        assert (unknown[0], unknown[2]) == (404, b'{"detail":"Not Found"}')
        for target in NOT_SERVED:
            found = raw(site, target)
            assert (found[0], found[2]) == (unknown[0], unknown[2]), target
            assert six(found[1]), target
        for target in (b"/static/\x00", b"/static/\xff"):  # no HTTP: uvicorn's own answer
            assert raw(site, target)[0] == 400
        assert process.child.poll() is None


def six(lines: list[str]) -> bool:
    """Each of the six headers once, with its exact value."""
    found = [line.partition(": ") for line in lines]
    return all(
        [value for name, _, value in found if name.lower() == key.lower()] == [expected]
        for key, expected in HEADERS.items()
    )


# --- criterion 5: the token read ------------------------------------------------------------------


def test_a_hung_token_read_refuses_and_holds_nothing_else(site: Site) -> None:
    site.identity()
    with started(site, "hold-token") as process:
        first = process.later("GET", API)
        process.heard("token")
        wrong = {"headers": {"Authorization": "Bearer wrong"}}
        rest = [process.later("GET", API, **(wrong if n % 2 else {})) for n in range(19)]
        assert process.send("GET", "/healthz").status_code == 200
        assert process.send("GET", "/").status_code == 200
        assert not first.done()
        answers = [each.result(20) for each in (first, *rest)]
        assert max(each.elapsed.total_seconds() for each in answers) < 6  # 4, and a slow runner
        assert {each.status_code for each in answers} == {503}
        assert {each.content for each in answers} == {b'{"detail":"unavailable"}'}
        slow = warnings(process, "operator token not usable")
        assert [each["reason"] for each in slow] == ["slow"]
        process.go()  # the volume answers again
        assert until(lambda: process.send("GET", API).status_code == 200)


def test_a_request_after_a_rotation_never_gets_the_old_token(site: Site) -> None:
    site.identity()
    with started(site, "hold-token") as process:
        before = process.later("GET", API)
        process.heard("token")  # it holds what it read of the old file
        new = "canary-token-new-" + "a" * 32
        site.write_token(new)
        old = process.later("GET", API)
        fresh = process.later("GET", API, headers={"Authorization": f"Bearer {new}"})
        process.send("GET", "/healthz")
        process.go()
        assert before.result(20).status_code == 200  # it came before the rotation
        assert old.result(20).status_code == 401
        assert fresh.result(20).status_code == 200


BROKEN = b"Authorization: Bearer wrong-token\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n"
"""The rest of a head with a wrong token, and a chunk that is none (M12-103 criterion 5)."""


def flood(port: int, line: bytes, count: int) -> None:
    """So many come with a broken body, get the server's own ``400`` while the app goes on with
    their request, and go."""

    def one(_: int) -> bytes:
        with socket.create_connection(("127.0.0.1", port), timeout=60) as conn:
            conn.sendall(line + b" HTTP/1.1\r\nHost: x\r\n" + BROKEN)
            return conn.recv(1 << 12)[:12]

    with ThreadPoolExecutor(16) as pool:
        assert set(pool.map(one, range(count))) == {b"HTTP/1.1 400"}


def test_a_flood_that_nobody_waits_for_keeps_no_person_from_a_switch(site: Site) -> None:
    """Counted and not timed: 400 left requests cost one read, and the person's own one more."""
    site.identity()
    with started(site, "hold-token", "routes") as process:
        source_id = in_use(site)
        held = process.later("GET", API)
        process.heard("token")
        flood(site.port, b"POST /api/sources", 400)
        stop = process.later("POST", f"{API}/{source_id}/disable", {})
        assert process.send("GET", "/healthz").status_code == 200
        process.go()
        assert stop.result(LIMIT).status_code == 200
        assert process.send("GET", "/tokens").json()["reads"] <= 1 + 2
        assert held.result(LIMIT).status_code in (200, 503)  # it may have waited over 4 seconds
        assert site.sql("SELECT enabled FROM sources") == [(False,)]


def test_a_flood_at_the_port_of_the_tools_keeps_no_client_from_a_switch(site: Site) -> None:
    """The same there. A tool's call asks twice, at the edge and inside, and so may read once more
    after its first read."""
    token = site.serve_mcp()
    with started(site, "hold-token", "routes") as process:
        source_id = in_use(site)
        wrong = {**mcp_headers("wrong-token"), "Content-Type": "application/json"}
        url = f"http://127.0.0.1:{site.mcp_port}/mcp"
        held = process.later("POST", url, {}, headers=wrong)
        process.heard("token")
        flood(site.mcp_port, b"POST /mcp", 400)
        call = {"name": "disable_source", "arguments": {"source": source_id}}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}
        stop = process.later("POST", url, body, headers=mcp_headers(token))
        assert process.send("GET", "/healthz").status_code == 200
        process.go()
        answer = stop.result(LIMIT)
        assert (answer.status_code, answer.json()["result"].get("isError", False)) == (200, False)
        assert process.send("GET", "/tokens").json()["reads"] <= 1 + 2
        assert held.result(LIMIT).status_code in (401, 503)
        assert site.sql("SELECT enabled FROM sources") == [(False,)]


def in_use(site: Site) -> str:
    """A source that is on."""
    sql = "INSERT INTO sources (connector_type, name, enabled) VALUES (%s, %s, true) RETURNING id"
    return str(site.sql(sql, TYPE, "canary-wiki")[0][0])


def mcp_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-06-18",
    }


def test_a_full_default_pool_keeps_nobody_from_signing_in(site: Site) -> None:
    site.identity()
    with started(site) as process:
        source = process.add({"do": "pool", "threads": 40})  # over the pool's largest size
        process.later(*process.testing(source))
        for _ in range(5):
            process.heard("pool")
        until(lambda: threads(process.child.pid) >= pool_size())
        assert process.send("GET", API).status_code == 200


def pool_size() -> int:
    return min(32, (os.cpu_count() or 1) + 4)


def threads(pid: int) -> int:
    return len(list(Path(f"/proc/{pid}/task").iterdir()))


# --- criterion 9: the identity command against the process ----------------------------------------


def test_the_command_gives_and_takes_the_access(site: Site) -> None:
    def said(code: int, *argv: str) -> str:
        found = site.command(IDENTITY, *argv)
        assert found.returncode == code, (found.stdout, found.stderr)
        for canary in site.canaries():
            assert canary not in found.stdout + found.stderr
        return found.stdout

    with started(site) as process:
        assert process.send("GET", API).status_code == 403
        assert said(0, "add", "operator") == "state: enabled\nchanged: true\n"
        assert process.send("GET", API).status_code == 200
        source = process.add(ENTERED)
        assert said(0, "disable", "operator") == "state: disabled\nchanged: true\n"
        assert process.send("GET", API).status_code == 403
        assert process.send("DELETE", f"{API}/{source['id']}").status_code == 403
        assert said(3, "add", "operator").startswith("refused: the identity is disabled")
        assert said(0, "enable", "operator") == "state: enabled\nchanged: true\n"
        assert process.send("GET", API).status_code == 200
        assert said(0, "show", "operator") == (
            "state: enabled\nprincipals: 0\nsources: 0\nlisted: true\n"
        )
