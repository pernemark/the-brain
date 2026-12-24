"""The marks and the log of this suite find what they look for (M10-6 criterion 2). No service."""

from __future__ import annotations

import base64
import logging
from urllib.parse import quote
from uuid import uuid4

import pytest

from tests.api.leak.marks import leaks, named
from tests.api.leak.oracle import every_log
from tests.search.leak.canaries import canary


def _quoted(value: str) -> str:
    return "".join(f"%{byte:02X}" for byte in value.encode())


@pytest.mark.parametrize("lead", ["", "a", "ab"])
def test_every_form_is_found(lead: str) -> None:
    mark, identifier = canary("form"), uuid4()
    for hidden in (mark, identifier):
        text = str(hidden)
        plain = (lead + text + "z").encode()
        written = [
            plain.decode(),
            plain.decode().upper(),
            plain.hex(),
            plain.hex().upper(),
            quote(plain.decode(), safe=""),
            _quoted(plain.decode()),
            _quoted(plain.decode()).lower(),
            base64.b64encode(plain).decode(),
            base64.urlsafe_b64encode(plain).decode(),
        ]
        for form in written:
            assert leaks(f'{{"x":"{form}"}}', [hidden]) == [hidden], form
            assert named(form, {hidden: "it"}) != [], form
    assert leaks(identifier.hex, [identifier]) == [identifier]
    assert leaks(base64.b64encode(identifier.bytes).decode(), [identifier]) == [identifier]


def test_nothing_else_is_found() -> None:
    mark, other = canary("form"), canary("other")
    assert leaks(f"{other} {uuid4()} {mark[:-1]}", [mark, uuid4()]) == []


def test_a_quieted_logger_is_heard_and_quiet_again() -> None:
    """The level is set on each logger, so what an earlier test did to one does not matter."""
    logger = logging.getLogger("httpx")
    level = logger.level
    logger.setLevel(logging.CRITICAL)
    try:
        with every_log() as log:
            logger.debug("heard")
            assert [record.getMessage() for record in log.take()] == ["heard"]
        assert logger.level == logging.CRITICAL
    finally:
        logger.setLevel(level)
