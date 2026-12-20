import json
import logging
from collections.abc import Iterator

import pytest

from brain.config import Settings
from brain.core.log import configure, request_id_var


@pytest.fixture
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


def _lines(out: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in out.splitlines() if line]


@pytest.mark.usefixtures("restore_logging")
def test_one_json_object_per_line_with_required_keys(capsys: pytest.CaptureFixture[str]) -> None:
    configure(Settings(log_level="INFO"))
    logging.getLogger("brain.test").info("hello %s", "world")
    (entry,) = _lines(capsys.readouterr().out)
    assert set(entry) == {"ts", "level", "logger", "msg"}
    assert entry["level"] == "INFO"
    assert entry["logger"] == "brain.test"
    assert entry["msg"] == "hello world"
    assert isinstance(entry["ts"], str)


@pytest.mark.usefixtures("restore_logging")
def test_request_id_included_when_set(capsys: pytest.CaptureFixture[str]) -> None:
    configure(Settings())
    token = request_id_var.set("req-123")
    try:
        logging.getLogger("brain.test").info("in request")
    finally:
        request_id_var.reset(token)
    logging.getLogger("brain.test").info("outside")
    inside, outside = _lines(capsys.readouterr().out)
    assert inside["request_id"] == "req-123"
    assert "request_id" not in outside


@pytest.mark.usefixtures("restore_logging")
def test_level_filters_and_repeated_configure_does_not_duplicate(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure(Settings(log_level="WARNING"))
    configure(Settings(log_level="WARNING"))
    logger = logging.getLogger("brain.test")
    logger.info("hidden")
    logger.warning("shown")
    (entry,) = _lines(capsys.readouterr().out)
    assert entry["msg"] == "shown"


@pytest.mark.usefixtures("restore_logging")
def test_newlines_in_messages_cannot_forge_log_lines(capsys: pytest.CaptureFixture[str]) -> None:
    configure(Settings())
    logging.getLogger("brain.test").info('a\n{"msg": "forged"}\r\nb')
    out = capsys.readouterr().out
    assert len(out.splitlines()) == 1
    (entry,) = _lines(out)
    assert entry["msg"] == 'a\n{"msg": "forged"}\r\nb'


@pytest.mark.usefixtures("restore_logging")
def test_exception_text_is_not_logged(capsys: pytest.CaptureFixture[str]) -> None:
    configure(Settings())
    try:
        raise RuntimeError("secret-sentinel-text")
    except RuntimeError:
        logging.getLogger("brain.test").exception("failed")
    out = capsys.readouterr().out
    assert "secret-sentinel-text" not in out
    (entry,) = _lines(out)
    assert entry["exc_type"] == "RuntimeError"
