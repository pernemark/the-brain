"""Tests of how scripts/dev/console_browser/console_stack.py reads a command's output (M12-34), with
synthetic commands and a stub of ``docker`` on the path, and of how console_tracker.py writes its
log (M12-80). No Docker.

Run: uv run python -m pytest scripts/dev/test_console_stack.py -q  (outside `testpaths`, so CI runs
it by name in the `static` job).
"""

from __future__ import annotations

import json
import shutil
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "console_browser"))

import console_stack

# It writes each text of the command line to its stream and flushes it, so the order is fixed.
SAY = """
import sys
for name, text in zip(sys.argv[1::2], sys.argv[2::2]):
    stream = sys.stdout if name == "out" else sys.stderr
    print(text, file=stream, flush=True)
"""

# `docker`: the rendering of the project, and for everything else what STUB_OUT and STUB_ERR hold.
DOCKER = f"""#!{sys.executable}
import os, sys
if "config" in sys.argv:
    sys.stderr.write(os.environ.get("STUB_ERR", ""))
    sys.stderr.flush()
    print('{{"name": "synthetic"}}')
    sys.exit(0)
for name, stream in (("STUB_OUT", sys.stdout), ("STUB_ERR", sys.stderr)):
    stream.write(os.environ.get(name, ""))
    stream.flush()
"""


def say(*pairs: str, status: int = 0) -> bytes:
    script = f"{SAY}sys.exit({status})"
    return console_stack.run(sys.executable, "-c", script, *pairs)


@pytest.fixture
def stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> console_stack.Stack:
    docker = tmp_path / "docker"
    docker.write_text(DOCKER)
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    return console_stack.Stack(tmp_path, "synthetic-word", "synthetic-group")


@pytest.mark.parametrize(
    "pairs",
    [("out", "answer", "err", "a log line"), ("err", "a log line", "out", "answer")],
    ids=["error-output-last", "error-output-first"],
)
def test_run_gives_standard_output_alone(pairs: tuple[str, ...]) -> None:
    assert say(*pairs) == b"answer\n"


def test_a_command_that_fails_shows_both_streams() -> None:
    with pytest.raises(console_stack.Failed) as failed:
        say("out", "what it answered", "err", "why it stopped", status=3)
    text = str(failed.value)
    assert text.startswith("exit 3: ")
    # The error also shows the command, which holds both texts: what the command said follows it.
    said = text.partition(" ...: ")[2]
    assert "output: what it answered" in said
    assert "error output: why it stopped" in said


def test_the_answer_of_a_script_is_not_a_log_line(
    stack: console_stack.Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STUB_OUT", "an earlier line\nrefused: address\n")
    monkeypatch.setenv("STUB_ERR", "fetch refused\n")
    assert stack.python("worker", "console_fetch.py", "platform") == "refused: address"


def test_a_script_without_an_answer_shows_the_end_of_its_error_output(
    stack: console_stack.Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STUB_ERR", "too early" + "." * 600 + "the reason\n")
    with pytest.raises(console_stack.Failed) as failed:
        stack.python("worker", "console_fetch.py", "platform")
    text = str(failed.value)
    assert "console_fetch.py in worker printed no answer" in text
    assert "the reason" in text
    assert "too early" not in text


def test_the_log_of_a_container_holds_both_streams(
    stack: console_stack.Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STUB_OUT", "on standard output\n")
    monkeypatch.setenv("STUB_ERR", "on standard error\n")
    assert stack.log("synthetic-id") == b"on standard output\non standard error\n"


def test_a_warning_is_not_part_of_the_rendering(
    stack: console_stack.Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STUB_ERR", "synthetic warning\n")
    assert stack.rendered() == {"name": "synthetic"}


class Writes:
    """A standard output that keeps each write by itself."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    def write(self, text: str) -> int:
        self.texts.append(text)
        return len(text)

    def flush(self) -> None:
        pass


def test_the_tracker_writes_each_record_in_one_piece(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The module reads the file `credential` beside it when it is loaded, so a copy is loaded.
    source = Path(__file__).parent / "console_browser" / "console_tracker.py"
    copy = Path(shutil.copy(source, tmp_path))
    (tmp_path / "credential").write_text("made-up-credential")
    spec = spec_from_file_location("console_tracker_copy", copy)
    assert spec is not None
    assert spec.loader is not None
    tracker = module_from_spec(spec)
    spec.loader.exec_module(tracker)
    handler = tracker.Handler.__new__(tracker.Handler)
    handler.client_address = ("192.0.2.1", 50000)
    out = Writes()
    monkeypatch.setattr(sys, "stdout", out)

    handler._record("GET", "/synthetic", 200, "right")
    handler.log_error("not HTTP")

    assert len(out.texts) == 2, out.texts
    assert all(text.endswith("\n") and text.count("\n") == 1 for text in out.texts)
    assert [json.loads(text)["status"] for text in out.texts] == [200, 400]
