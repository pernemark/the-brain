"""What the console's read routes never show (M13-5 criterion 13, decision 10)."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from brain.core.secret_refs import Secret
from brain.core.source_secrets import store
from tests.operations.console_support import (
    LIST,
    UNKNOWN,
    ActiveConnections,
    add,
    approve,
    build_console,
    configure,
    directories,
    own,
)
from tests.operations.support import NOW, AConn, job, operator, run, settings
from tests.operations.test_leaks import Capture, canary, held_texts, leaked, response_text

pytestmark = pytest.mark.anyio


@pytest.fixture
def capture() -> Iterator[Capture]:
    handler = Capture()
    # The test's own client logs the address it asks for; the app must not.
    handler.addFilter(lambda record: record.name not in ("httpx", "httpcore"))
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


class Faulty:
    """The bindings query fails with a canary in the database's own error text."""

    def __init__(self, inner: Any, mark: str) -> None:
        self._inner, self._mark = inner, mark

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if "FROM source_secret_bindings" in str(query):
            await self._inner.execute("SELECT %s::int", (self._mark,))
        return await self._inner.execute(query, params)


async def test_only_the_name_and_the_settings_leave_and_only_in_a_200(
    db_url: str, aconn: AConn, tmp_path: Path, capture: Capture
) -> None:
    shown = {"name": canary(), "setting": canary()}
    hidden = {
        key: canary()
        for key in ("credential", "counts", "payload", "last_error", "checkpoint", "title", "fault")
    }
    base = tmp_path / canary()
    hidden["directory"] = base.name
    base.mkdir()
    changes = directories(base)
    await operator(aconn)
    source_id = await add(aconn, shown["name"], schedule="* * * * *")
    await configure(aconn, source_id, {"token_ref": own(source_id), "url": shown["setting"]})
    await approve(aconn, source_id, own(source_id))
    store(settings(**changes), source_id, "token", Secret(hidden["credential"]))
    counts = {hidden["counts"]: 1, "error_class": f"{hidden['counts']} text"}
    await run(aconn, source_id, "backfill", "failed", NOW - timedelta(hours=1), counts=counts)
    due = NOW - timedelta(minutes=1)
    payload = {"x": hidden["payload"]}
    await job(
        aconn, "sync", "failed", due, key="k", payload=payload, last_error=hidden["last_error"]
    )
    await aconn.execute(
        "INSERT INTO sync_checkpoints (source_id, checkpoint, updated_at) VALUES (%s, %s, now())",
        (source_id, json.dumps(hidden["checkpoint"])),
    )
    await aconn.execute(
        "INSERT INTO assets (source_id, external_id, path, title) VALUES (%s, 'e', 'p', %s)",
        (source_id, hidden["title"]),
    )
    console = build_console(db_url, **changes)
    broken = build_console(
        db_url,
        fake=console.fake,
        connections=ActiveConnections(db_url, wrap=lambda conn: Faulty(conn, hidden["fault"])),
        **changes,
    )
    lost = build_console(
        db_url, fake=console.fake, secrets_dir=base / "secrets", source_secrets_dir=base / "absent"
    )
    token = console.token()
    hidden["token"] = token
    detail = f"{LIST}/{source_id}"
    good = [await each.get(path, token) for each in (console, lost) for path in (LIST, detail)]
    assert [each.status_code for each in good] == [200] * 4
    assert leaked(list(shown.values()), [good[0].text]) == [shown["name"]]
    assert leaked(list(shown.values()), [good[1].text]) == list(shown.values())
    refused = [
        await console.get(path, asked)
        for path in (LIST, detail)
        for asked in ("wrong-token", console.token("user"))
    ]
    refused += [await console.get(f"{LIST}/{hidden['title']}", token)]
    refused += [await console.get(f"{LIST}/{UNKNOWN}", token)]
    refused += [await broken.get(path, token) for path in (LIST, detail)]
    assert [each.status_code for each in refused] == [401, 403, 401, 403, 404, 404, 503, 503]
    everything = [*shown.values(), *hidden.values()]
    assert leaked(list(hidden.values()), [response_text(each) for each in good]) == []
    assert leaked(everything, [response_text(each) for each in refused]) == []
    # The controls: the failure and the unreadable directory were logged.
    assert any("InvalidTextRepresentation" in text for text in capture.texts)
    assert any("credential directory not readable" in text for text in capture.texts)
    assert leaked(everything, capture.texts) == []
    assert not any(source_id.hex in text for text in capture.texts)
    held = [text for each in (console, broken, lost) for text in held_texts(each.app)]
    assert any("<CredentialDirectory>" in text for text in held)  # the control
    assert leaked(everything, held) == []


async def test_a_request_is_logged_with_its_template_and_status_only(
    db_url: str, aconn: AConn, capture: Capture
) -> None:
    await operator(aconn)
    source_id = await add(aconn, "synthetic")
    console = build_console(db_url)
    capture.texts.clear()
    await console.get(f"{LIST}/{source_id}")
    logged = [json.loads(text) for text in capture.texts if text.startswith('{"')]
    (record,) = [each for each in logged if each.get("msg") == "request"]
    assert record["route"] == "/api/sources/{source_id:operator_rest}"
    assert record["status"] == 200
    assert not any("synthetic" in text for text in capture.texts)


def test_no_repr_of_the_parts_shows_a_value() -> None:
    """The objects that hold facts between the reads and the answer."""
    from brain.core.source_secrets import Held
    from brain.operations.console_answer_calc import Directory, SourceFacts

    mark = canary()
    found: Any = type("Overview", (), {"id": UNKNOWN})()
    parts = [Held(frozenset({mark}), True), SourceFacts(found, {"a": mark}, {"b": mark})]
    parts += [Directory(True, {})]
    assert mark not in repr(parts) + "".join(map(str, parts))
