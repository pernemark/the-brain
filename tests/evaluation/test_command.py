"""``python -m brain.evaluation`` against a small local stand-in for the read API (M11-6
criteria 2 and 4). Synthetic data only; loopback only."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

from brain.evaluation import http_retriever
from brain.evaluation.__main__ import main
from brain.evaluation.command_config import load_config
from brain.evaluation.run_record import load_run
from brain.evaluation.scorecard import render_json, score
from brain.evaluation.tasks import load_tasks
from tests.evaluation.support import link, task_text, write

CANARY = "CANARY-token-0123456789"
ASSET = "00000000-0000-4000-8000-000000000001"


def result(content: str | None = "alpha text", **citation: Any) -> dict[str, Any]:
    cited = {"link": link("one"), "revision": "r1", "anchor": "lines=1", **citation}
    return {"asset": ASSET, "citation": cited, "content": content}


def envelope(*results: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"warnings": [], "results": list(results), **more}


@dataclass
class Api:
    """What ``/search`` and ``/read`` answer, and every request that came."""

    search: tuple[int, Any] = field(default_factory=lambda: (200, envelope(result())))
    read: tuple[int, Any] = field(
        default_factory=lambda: (200, envelope(result("alpha text\n"), status="ok", next=None))
    )
    silent: bool = False
    limited: int = 0
    redirect: str | None = None
    extracted: tuple[int, Any] | None = None  # what /read answers with ``form``, if not ``read``
    whole: tuple[int, Any] | None = None  # what /read answers without a range, if not ``read``
    seen: list[tuple[str, dict[str, str], str]] = field(default_factory=list)


@contextmanager
def serving(api: Api) -> Iterator[str]:
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            parts = urlsplit(self.path)
            params = dict(parse_qsl(parts.query))
            api.seen.append((parts.path, params, self.headers.get("Authorization", "")))
            if api.silent:
                done.wait(5)
                return
            if api.redirect is not None and not parts.path.startswith("/away"):
                self.send_response(302)
                self.send_header("Location", api.redirect)
                self.end_headers()
                return
            status, body = api.search if parts.path == "/search" else api.read
            if parts.path != "/search" and api.extracted and params.get("form") == "extracted":
                status, body = api.extracted
            if parts.path != "/search" and api.whole and "range" not in params:
                status, body = api.whole
            if api.limited:
                api.limited -= 1
                status, body = 429, {}
            data = json.dumps(body).encode()
            self.send_response(status)
            if status == 429:
                self.send_header("Retry-After", "0")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        done.set()
        server.shutdown()
        server.server_close()


def files(tmp_path: Path, address: str, token: str = CANARY) -> list[str]:
    tasks, out = tmp_path / "tasks", tmp_path / "out"
    tasks.mkdir()
    out.mkdir()
    write(tasks, "t1", task_text(origin="synthetic"))
    (tmp_path / "token").write_text(token + "\n")
    (tmp_path / "manifest.toml").write_text(
        f'format = 1\ncorpus = "synthetic-test"\norigin = "synthetic"\nlinks = ["{link("one")}"]\n'
    )
    (tmp_path / "config.toml").write_text(
        f'format = 1\naddress = "{address}"\nmanifest = "manifest.toml"\n'
        '[tokens]\nplanner = "token"\n'
    )
    return [str(tasks), str(tmp_path / "config.toml"), str(out)]


def card(tmp_path: Path) -> Any:
    return json.loads((tmp_path / "out" / "scorecard.json").read_bytes())


def outputs(tmp_path: Path) -> str:
    return "".join(p.read_text() for p in sorted((tmp_path / "out").iterdir()))


def test_a_whole_answer_that_opens_is_not_failed(tmp_path: Path) -> None:
    api = Api(limited=1)  # a 429 is waited for
    with serving(api) as address:
        assert main(files(tmp_path, address)) == 0
    assert card(tmp_path)["failed_queries"]["count"] == 0
    assert card(tmp_path)["retrieval"]["found"] == 1
    reads = [seen for seen in api.seen if seen[0] == f"/read/{ASSET}"]
    assert [params for _, params, _ in reads] == [{"revision": "r1", "range": "lines=1"}]
    assert {auth for _, _, auth in api.seen} == {f"Bearer {CANARY}"}


AT = {"revision": "r1", "range": "lines=1"}
EXTRACTED = AT | {"form": "extracted"}


def text(content: str) -> tuple[int, Any]:
    return 200, envelope(result(content), status="ok", next=None)


def reads_of(api: Api) -> list[dict[str, str]]:
    return [params for path, params, _ in api.seen if path.startswith("/read/")]


def test_a_passage_of_the_extracted_text_stands_at_the_anchor(tmp_path: Path) -> None:
    """``lines=`` of an HTML page gives its source; the passage is of its extracted text."""
    api = Api(read=text("<b>alpha</b> text"), extracted=text("alpha text"))
    with serving(api) as address:
        assert main(files(tmp_path, address)) == 0
    assert card(tmp_path)["failed_queries"]["count"] == 0
    assert reads_of(api) == [AT, EXTRACTED]


@pytest.mark.parametrize(
    ("extracted", "error"),
    [
        (text("other words"), "ExcerptNotInText"),
        ((404, {}), "HitNotOpened"),
        ((200, envelope(result("x"), status="unreadable", next=None)), "HitNotOpened"),
    ],
)
def test_a_passage_is_looked_for_nowhere_else(
    extracted: tuple[int, Any], error: str, tmp_path: Path
) -> None:
    """It stands elsewhere in the item (the whole of it holds it), which is not asked for."""
    api = Api(read=text("<b>alpha</b> text"), extracted=extracted, whole=text("alpha text"))
    with serving(api) as address:
        assert main(files(tmp_path, address)) == 1
    assert card(tmp_path)["failed_queries"]["queries"] == [
        {"task": "t1", "index": 0, "error": error}
    ]
    assert reads_of(api) == [AT, EXTRACTED]


def test_the_pieces_of_the_extracted_text_are_asked_with_the_form(tmp_path: Path) -> None:
    first = (200, envelope(result("alpha "), status="ok", next=6))

    class Pieces(Api):
        @property
        def extracted(self) -> tuple[int, Any]:
            return first if "start" not in self.seen[-1][1] else text("text")

        @extracted.setter
        def extracted(self, value: object) -> None:
            pass

    api = Pieces(read=text("<b>alpha</b> text"))
    with serving(api) as address:
        assert main(files(tmp_path, address)) == 0
    assert reads_of(api) == [AT, EXTRACTED, EXTRACTED | {"start": "6"}]


def uncited() -> dict[str, Any]:
    made = result()
    del made["citation"]
    return made


FAULTS: dict[str, tuple[dict[str, Any], str]] = {
    "a hit that read does not open": ({"read": (404, {})}, "HitNotOpened"),
    "a revision that is not there": (
        {"read": (200, envelope(result("x"), status="revision_unavailable", next=None))},
        "HitNotOpened",
    ),
    "an excerpt that is not in the text": (
        {"read": (200, envelope(result("other words"), status="ok", next=None))},
        "ExcerptNotInText",
    ),
    "scope_incomplete": (
        {"search": (200, envelope(result()) | {"warnings": ["scope_incomplete"]})},
        "IncompleteAnswer",
    ),
    "partial_source": (
        {"search": (200, envelope(result()) | {"warnings": ["partial_source"]})},
        "IncompleteAnswer",
    ),
    "a 500": ({"search": (500, {})}, "ApiRefused"),
    "no answer": ({"silent": True}, "ApiUnreachable"),
    "a hit without a citation": ({"search": (200, envelope(uncited()))}, "HitWithoutCitation"),
}


@pytest.mark.parametrize("case", FAULTS)
def test_each_fault_fails_the_task_and_is_named(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    changes, error = FAULTS[case]
    real = http_retriever.HttpRetriever
    monkeypatch.setattr(
        "brain.evaluation.__main__.HttpRetriever",
        lambda address, tokens: real(address, tokens, timeout=0.2),
    )
    with serving(Api(**changes)) as address:
        assert main(files(tmp_path, address)) == 1
    assert card(tmp_path)["failed_queries"]["queries"] == [
        {"task": "t1", "index": 0, "error": error}
    ]
    # run.json says it too, so that it scores the same again.
    recorded = load_run((tmp_path / "out" / "run.json").read_bytes())
    again = score(load_tasks(tmp_path / "tasks"), recorded, origin="synthetic")
    assert render_json(again) == (tmp_path / "out" / "scorecard.json").read_bytes()
    assert f"`t1` query 0: {error}" in (tmp_path / "out" / "scorecard.md").read_text()
    assert "failed queries: 1" in capsys.readouterr().out


@pytest.mark.parametrize("changes", [{}, {"search": (500, {})}, {"read": (401, {})}])
def test_the_token_is_in_no_output_log_or_repr(
    changes: dict[str, Any],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    with serving(Api(**changes)) as address:
        main(files(tmp_path, address))
    config = load_config(tmp_path / "config.toml")
    shown = capsys.readouterr()
    everything = [
        outputs(tmp_path),
        shown.out,
        shown.err,
        repr(config),
        repr(http_retriever.HttpRetriever(address, config.tokens)),
        *(f"{r.getMessage()} {r.__dict__}" for r in caplog.records),
    ]
    assert not [text for text in everything if CANARY in text]


def test_a_hit_outside_the_manifest_is_exit_2_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Api(search=(200, envelope(result(link=link("elsewhere")))))
    with serving(api) as address:
        assert main(files(tmp_path, address)) == 2
    assert "a hit is not of the corpus of the manifest" in capsys.readouterr().err
    assert not list((tmp_path / "out").iterdir())


def test_no_proxy_is_taken_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api, proxy = Api(), Api()
    with serving(api) as address, serving(proxy) as through:
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(name, through)
            monkeypatch.setenv(name.lower(), through)
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        assert main(files(tmp_path, address)) == 0
    assert api.seen
    assert not proxy.seen


@pytest.mark.parametrize(
    "address",
    ["http://a:b", "http://[::", "http://[]", "http://xn--a", "http://:80", "http://a:99999"],
)
def test_a_malformed_address_is_exit_2_with_fixed_text(
    address: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(files(tmp_path, address)) == 2
    said = capsys.readouterr().err
    assert said == "the address must be an http or https URL without credentials\n"


def test_a_redirect_is_not_followed(tmp_path: Path) -> None:
    api = Api(redirect="/away")
    with serving(api) as address:
        assert main(files(tmp_path, address)) == 1
    assert {path for path, _, _ in api.seen} == {"/search"}


def test_a_bad_token_file_or_usage_is_exit_2_without_its_content(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = files(tmp_path, "http://127.0.0.1:1", token=f"{CANARY} two")
    assert main(argv) == 2
    assert main(argv[:2]) == 2
    assert CANARY not in capsys.readouterr().err
