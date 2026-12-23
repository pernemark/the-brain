"""Every logger of the installed SMB library and its authentication package is silenced
(``docs/work/M04-20.md`` decision 9; criterion 4's mutation "leave a logger out")."""

from __future__ import annotations

import logging
import re
from importlib.util import find_spec
from pathlib import Path

import pytest

from brain.core.library_logs import QUIET_LOGGERS, quiet_library_logs


def _package(name: str) -> Path:
    spec = find_spec(name)  # finds the package without importing it
    assert spec is not None
    assert spec.origin is not None
    return Path(spec.origin).parent


def _loggers(package: str) -> set[str]:
    """Each module that calls ``getLogger(__name__)``; a literal logger name fails the test."""
    root = _package(package)
    found: set[str] = set()
    for path in root.rglob("*.py"):
        text = path.read_text("utf-8")
        assert not re.search(r"getLogger\(\s*[\"']", text), path
        if re.search(r"getLogger\(\s*__name__\s*\)", text):
            relative = path.relative_to(root.parent).with_suffix("")
            parts = relative.parts[:-1] if relative.name == "__init__" else relative.parts
            found.add(".".join(parts))
    return found


@pytest.mark.parametrize("package", ["smbprotocol", "spnego"])
def test_every_logger_of_the_package_is_silenced(package: str) -> None:
    names = _loggers(package)
    assert names
    assert names <= set(QUIET_LOGGERS)


def test_the_ntlm_logger_is_silenced() -> None:
    quiet_library_logs()
    logger = logging.getLogger("spnego._ntlm")
    assert "spnego._ntlm" in QUIET_LOGGERS
    assert logger.level > logging.CRITICAL
    assert not logger.filter(logging.makeLogRecord({"name": "spnego._ntlm", "msg": "x"}))
