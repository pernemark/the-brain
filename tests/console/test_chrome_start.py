"""The start of the browser (``docs/work/M12-119.md`` criteria 1 to 4), with small scripts in the
place of Chrome: a start that fails is tried once more and no more, says why, and leaves no process
and no directory behind."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.console import chrome
from tests.console.chrome import Browser, ChromeError, ChromeStartWarning, chrome_path
from tests.console.test_chrome import running_in
from tests.worker.console_process import until

LIMIT = 5.0
"""The start limit of these tests: a script has written what it says long before it."""
MUCH = "head -c 1048576 /dev/zero | tr '\\0' x >&2; echo >&2"
ENDS = {
    # The child closes the pipes: the end of the script alone ends the connection.
    "ends": ("sleep 60 3>&- 4>&- &", "exit 7", "had ended with code 7"),
    "hangs": ("sleep 60 &", "exec sleep 60", f"no answer in {LIMIT:g} s"),
}


@pytest.fixture
def temporary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where the browser makes its directories."""
    made = tmp_path / "temporary"
    made.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(made))
    return made


@pytest.fixture
def starts(monkeypatch: pytest.MonkeyPatch) -> list[subprocess.Popen[bytes]]:
    """Every process that is started."""
    made: list[subprocess.Popen[bytes]] = []
    real = subprocess.Popen

    def noted(*args: Any, **more: Any) -> subprocess.Popen[bytes]:
        made.append(real(*args, **more))
        return made[-1]

    monkeypatch.setattr(subprocess, "Popen", noted)
    return made


def script(path: Path, text: str) -> str:
    path.write_text(text)
    path.chmod(0o700)
    return str(path)


def nothing_left(temporary: Path, starts: list[subprocess.Popen[bytes]]) -> None:
    for process in starts:
        assert process.returncode is not None
        until(lambda group=process.pid: running_in(group) == [], 10)  # type: ignore[misc]
    assert list(temporary.iterdir()) == []


@pytest.mark.parametrize("how", ENDS)
def test_a_start_that_fails_is_tried_once_more_and_says_why(
    how: str,
    tmp_path: Path,
    temporary: Path,
    starts: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    child, end, said = ENDS[how]
    monkeypatch.setattr(chrome, "START_LIMIT", LIMIT)
    stand_in = script(
        tmp_path / "chrome", f"#!/bin/sh\n{child}\n{MUCH}\necho last words of $$ >&2\n{end}\n"
    )
    with pytest.raises(ChromeError, match="did not start, twice") as found:
        Browser(stand_in)
    assert len(starts) == 2
    text = str(found.value)
    first, second = text.split("\nSecond start: ")
    for part, process in zip((first, second), starts, strict=True):
        assert said in part
        assert part.rstrip().endswith(f"last words of {process.pid}")
        assert chrome.TAIL_LIMIT - 100 < part.count("x") <= chrome.TAIL_LIMIT
    nothing_left(temporary, starts)


def test_a_start_that_fails_once_gives_a_browser_and_a_warning(
    tmp_path: Path, temporary: Path, starts: list[subprocess.Popen[bytes]]
) -> None:
    """The second start is the real Chrome. The run makes errors of warnings, this one is none."""
    stand_in = script(
        tmp_path / "chrome",
        f"#!/bin/sh\nif [ ! -e '{tmp_path}/once' ]; then\n  : > '{tmp_path}/once'\n"
        f'  echo the first words >&2\n  exit 3\nfi\nexec "{chrome_path()}" "$@"\n',
    )
    with warnings.catch_warnings(record=True) as found:
        warnings.simplefilter("error")
        browser = Browser(stand_in)
    try:
        assert len(starts) == 2
        assert browser.version
        assert browser.call("Target.getTargets")["targetInfos"]
        [warning] = [each for each in found if each.category is ChromeStartWarning]
        assert "had ended with code 3" in str(warning.message)
        assert "the first words" in str(warning.message)
        assert len(list(temporary.iterdir())) == 1
    finally:
        browser.close()
    nothing_left(temporary, starts)


def answers_once(path: Path) -> str:
    """A browser that answers ``Browser.getVersion`` and ends at the next command."""
    return script(
        path,
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "os.read(3, 4096)\n"
        'os.write(4, b\'{"id": 1, "result": {"product": "stand-in"}}\\0\')\n'
        "os.read(3, 4096)\n"
        "sys.exit('words before the end')\n",
    )


def kill(browser: Browser) -> None:
    os.killpg(browser.process.pid, signal.SIGKILL)


@pytest.mark.parametrize("how", [lambda _: None, kill], ids=["by itself", "killed"])
def test_an_end_that_comes_later_says_why_and_is_not_tried_again(
    how: Callable[[Browser], None],
    tmp_path: Path,
    temporary: Path,
    starts: list[subprocess.Popen[bytes]],
) -> None:
    """It ends by itself at the next command, or is killed before it."""
    browser = Browser(answers_once(tmp_path / "chrome"))
    try:
        how(browser)
        with pytest.raises(ChromeError, match="Chrome ended; the process had ended") as found:
            browser.call("Page.navigate")
        killed = browser.process.returncode == -signal.SIGKILL
        assert ("words before the end" in str(found.value)) is not killed
        assert len(starts) == 1
    finally:
        browser.close()
    nothing_left(temporary, starts)


@pytest.mark.parametrize("kind", ["not there", "not a program"])
def test_what_cannot_be_executed_is_not_tried_again(
    kind: str, tmp_path: Path, temporary: Path, starts: list[subprocess.Popen[bytes]]
) -> None:
    path = str(tmp_path / "chrome")
    if kind == "not a program":
        script(tmp_path / "chrome", "not a program\n")
    with pytest.raises(ChromeError, match="cannot execute"):
        Browser(path)
    assert len(starts) == 1
    nothing_left(temporary, starts)
