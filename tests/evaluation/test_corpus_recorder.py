"""M11-2, criteria 2, 5 and 6: the recorder takes people out of every field and of running text,
and its way to the network stops where it must. It runs against a server on loopback only."""

from __future__ import annotations

import re
import sys
import threading
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from tests.evaluation.personal_data import findings

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "dev"))

import corpus_mail  # noqa: E402
import corpus_record  # noqa: E402
import corpus_rules  # noqa: E402
import corpus_sources  # noqa: E402
from corpus_fetch import Fetcher, Refused  # noqa: E402
from corpus_people import People  # noqa: E402

# Made-up people.
NAME, LOGIN, MAIL = "Åse Bjørnstad-Prévost", "asebjorn", "ase.bjornstad@corp.test"
KEY = "8aa980885b0000000000000000000001"
TRACES = ("Åse", "Bjørnstad", "Prévost", "Aase", "Bjoernstad", "asebjorn", "corp.test", KEY)
FORMS = (
    f"{NAME} wrote this. Ask Åse or Mr. Bjørnstad-Prévost, @{LOGIN} [~{LOGIN}].\n"
    f"Aase Bjoernstad-Prevost <{MAIL}> ({MAIL.replace('@', ' at ').replace('.', ' dot ')})\n"
    f"{unicodedata.normalize('NFD', NAME)} has /home/{LOGIN}/x and a fork "
    f"https://github.com/{LOGIN}/fork, gist.github.com/{LOGIN}/0123abcd, "
    f'people.apache.org/~{LOGIN} <ri:user ri:userkey="{KEY}"/>'
)


def _left(text: str) -> list[str]:
    plain = unicodedata.normalize("NFC", text)
    return [trace for trace in TRACES if trace in plain]


def _people() -> People:
    people = People()
    people.know(name=NAME, login=LOGIN, email=MAIL, key=KEY)
    return people


def _mail(sender: str, subject: str, body: str) -> bytes:
    return (
        "From dev@list.test Mon Jan  5 10:00:00 2026\n"
        f"From: {sender}\nSubject: {subject}\n"
        "Content-Type: text/plain; charset=utf-8\n\n"
        f"{body}\n"
    ).encode()


def test_names_in_every_field_and_in_running_text_come_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    people = People()
    mbox = _mail(f'"{NAME} (Jira)" <{MAIL}>', "[jira] [Created] (ABC-1) x", "hello")
    mbox += _mail(f"{LOGIN} <{MAIL}>", "x", f"Reporter: {NAME}\n")
    for message in corpus_mail.messages(mbox):
        corpus_mail.learn(message, people)
    people.know(name=NAME, login=LOGIN, key=KEY)

    ticket = corpus_mail.Ticket("ABC-1", FORMS, FORMS, {"Resolution": "Fixed"}, {"7": FORMS})
    thread = {"number": 3, "kind": "issue", "title": FORMS, "body": FORMS, "comments": {"9": FORMS}}
    code = f"// Copyright 2020 {NAME}\n// by {NAME} <{MAIL}>, {LOGIN}\n"
    repo = corpus_rules.REPOSITORIES[0]
    monkeypatch.setattr(corpus_rules, "REPOSITORIES", (repo,))
    monkeypatch.setattr(corpus_sources, "files_at", lambda *_: {"A.java": code, "a.md": FORMS})
    monkeypatch.setattr(
        corpus_sources, "removed_file", lambda *_: ("B.java", "0" * 40, f"// {NAME}\n")
    )
    page = {
        "id": "5",
        "title": FORMS,
        "ancestors": [{"id": "4"}],
        "version": {"number": 2},
        "body": {"storage": {"value": FORMS}},
    }
    parts = [
        *corpus_record._github(people, {repo.name: Path()}, {repo.name: [thread]}),
        corpus_record._jira(people, [ticket]),
        corpus_record._wiki(people, [page]),
    ]
    written = {path: data.decode() for part in parts for path, data in part.files.items()}
    assert len(written) == 6
    copyright_line = f"// Copyright 2020 {NAME}\n"
    for path, text in written.items():
        assert _left(text.replace(copyright_line, "")) == [], path
        assert findings(text.replace(copyright_line, "")) == [], path
    source = written[f"github/{repo.name}/tree/A.java"]
    assert source.startswith(copyright_line)
    numbers = set(re.findall(r"Person (\d{4})", " ".join(written.values())))
    assert len(numbers) == 1  # the same person, the same made-up one
    # The check is not empty: what is left in is seen.
    assert _left(FORMS)
    assert findings(FORMS)


@dataclass
class _Server:
    answers: dict[str, list[tuple[int, dict[str, str], bytes]]]
    asked: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    host: str = ""


@contextmanager
def _serving(answers: dict[str, list[tuple[int, dict[str, str], bytes]]]) -> Iterator[_Server]:
    state = _Server(answers)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            state.asked.append((self.path, dict(self.headers.items())))
            queue = state.answers.get(self.path, [(404, {}, b"")])
            status, headers, body = queue.pop(0) if len(queue) > 1 else queue[0]
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.host = f"127.0.0.1:{server.server_address[1]}"
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(10)


@contextmanager
def _fetcher(tmp_path: Path, hosts: set[str], waits: list[float]) -> Iterator[Fetcher]:
    fetcher = Fetcher(frozenset(hosts), tmp_path, scheme="http", pause=0.5, sleep=waits.append)
    fetcher.max_bytes = 100
    try:
        yield fetcher
    finally:
        assert fetcher.client is not None
        fetcher.client.close()


def test_it_pauses_names_itself_and_waits_as_long_as_it_is_told(tmp_path: Path) -> None:
    answers = {"/page": [(429, {"Retry-After": "7"}, b""), (200, {}, b"text")]}
    waits: list[float] = []
    with _serving(answers) as server, _fetcher(tmp_path, {server.host}, waits) as fetcher:
        assert fetcher.get(f"http://{server.host}/page") == b"text"
        assert fetcher.get(f"http://{server.host}/page") == b"text"  # kept: not asked again
    assert [path for path, _ in server.asked] == ["/robots.txt", "/page", "/page"]
    assert waits == [0.5, 7.0, 0.5]
    for _, headers in server.asked:
        assert headers["User-Agent"] == "corpus-recorder"
        assert not {"Authorization", "Cookie", "From", "Referer"} & set(headers)


@pytest.mark.parametrize(
    "answers",
    [
        {"/page": [(302, {"Location": "http://localhost:1/page"}, b"")]},
        {"/page": [(200, {}, b"x" * 101)]},
        {"/page": [(429, {"Retry-After": "3600"}, b"")]},
        {"/page": [(503, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, b"")]},
        {"/page": [(503, {"Retry-After": "1"}, b"")]},
        {"/page": [(200, {}, b"<title>Just a moment...</title>")]},
        {"/page": [(202, {}, b"")]},
        {"/page": [(401, {}, b"")]},
        {"/robots.txt": [(200, {}, b"User-agent: *\nDisallow: /\n")]},
        {"/robots.txt": [(500, {}, b"")]},
    ],
    ids=[
        "other-host",
        "over-the-bound",
        "long-wait",
        "a-wait-as-a-date",
        "stays-busy",
        "browser-challenge",
        "no-page",
        "asks-who",
        "robots-disallows",
        "robots-fails",
    ],
)
def test_it_stops(
    tmp_path: Path, answers: dict[str, list[tuple[int, dict[str, str], bytes]]]
) -> None:
    with (
        _serving(answers) as server,
        _fetcher(tmp_path, {server.host}, []) as fetcher,
        pytest.raises(Refused),
    ):
        fetcher.get(f"http://{server.host}/page")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "url", ["http://other.test/x", "https://HOST/x", "http://user:pass@HOST/x"]
)
def test_it_asks_only_listed_hosts_without_a_user(tmp_path: Path, url: str) -> None:
    with (
        _serving({}) as server,
        _fetcher(tmp_path, {server.host}, []) as fetcher,
        pytest.raises(Refused),
    ):
        fetcher.get(url.replace("HOST", server.host))
    assert server.asked == []


def test_it_takes_no_credential_and_keeps_names_outside_the_repository(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    with pytest.raises(SystemExit):
        corpus_record.main(["--help"])
    options = set(re.findall(r"--[a-z-]+", capsys.readouterr().out))
    assert options == {"--help", "--cache", "--out", "--names"}
    inside = str(ROOT / "evaluation" / "cache")
    with pytest.raises(SystemExit):
        corpus_record.main(["--cache", inside, "--out", str(tmp_path)])
    with pytest.raises(SystemExit):
        corpus_record.main(
            ["--cache", str(tmp_path), "--out", str(tmp_path), "--names", str(ROOT / "n.txt")]
        )


def test_nothing_but_this_test_imports_the_recorder() -> None:
    imports = re.compile(r"(?m)^\s*(?:import|from)\s+corpus_\w+")
    found = {
        path.relative_to(ROOT).as_posix()
        for top in ("src", "tests", "scripts", "migrations")
        for path in (ROOT / top).rglob("*.py")
        if imports.search(path.read_text(encoding="utf-8")) and not path.name.startswith("corpus_")
    }
    assert found == {"tests/evaluation/test_corpus_recorder.py"}
    for name in ("Dockerfile", "compose.yaml", ".github/workflows/ci.yml"):
        assert "corpus_" not in (ROOT / name).read_text(encoding="utf-8")
