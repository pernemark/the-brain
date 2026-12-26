"""What the console's writes never show (M13-6 criterion 15), and the records they leave (decision
21). Canaries only, all synthetic."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.core import source_secrets
from brain.core.catalog import source_removal
from brain.core.connector_api import ConnectorError, Source
from brain.core.log import JsonFormatter
from tests.operations.console_support import ActiveConnections
from tests.operations.console_write_support import ENTERED, Bench, make_bench, posted, seen, stated
from tests.operations.support import AConn
from tests.operations.test_leaks import Capture, canary, held_texts, leaked, response_text

pytestmark = pytest.mark.anyio
RECORDS = ("brain.operations.console", "brain.operations.onboard")


class Records(Capture):
    """Also keeps the records themselves."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        super().emit(record)
        self.records.append(record)

    def told(self) -> list[tuple[str, dict[str, Any]]]:
        """The console's and onboarding's records, oldest first; then forgets them."""
        found = [
            (record.getMessage(), record.__dict__["fields"])
            for record in self.records
            if record.name in RECORDS
        ]
        self.records.clear()
        return found


@pytest.fixture
def capture() -> Iterator[Records]:
    handler = Records()
    handler.setFormatter(JsonFormatter())
    # The tests' own client logs the address it asks for; the app must not.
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


async def test_no_canary_leaves_but_where_the_contract_shows_it(
    db_url: str, aconn: AConn, tmp_path: Path, capture: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown = {"name": canary(), "setting": canary()}
    keys = ("credential", "second", "key", "text", "digest", "state", "directory", "error", "fault")
    hidden = {key: canary() for key in keys}
    base = tmp_path / hidden["directory"]
    base.mkdir()
    bench = await make_bench(db_url, aconn, base)
    hidden["token"] = token = bench.console.token()

    async def fails(_: Source) -> None:
        raise ConnectorError(hidden["error"])

    bench.connector.hook = fails
    good, refused = [], []

    async def done(method: str, path: str, body: object = None) -> dict[str, Any]:
        response = await bench.send(method, path, body, token=token)
        assert response.status_code < 300, response.text
        good.append(response)
        found: dict[str, Any] = response.json()
        return found

    async def no(status: int, method: str, path: str, body: object, at: Bench = bench) -> None:
        response = await at.send(method, path, body, token=token)
        assert response.status_code == status, response.text
        refused.append(response)

    config = {**ENTERED, "url": shown["setting"]}
    source = (await done("POST", "", bench.definition(shown["name"], config)))["source"]
    path = f"/{source['id']}"
    credential = f"{path}/credentials/token"
    entered = {**stated(source), "value": hidden["credential"]}
    source = (await done("PUT", credential, entered))["source"]
    body = {**stated(source), "references": ["console:token"]}
    source = (await done("POST", f"{path}/approve", body))["source"]
    await done("POST", f"{path}/test", seen(source))
    source = (await done("POST", f"{path}/enable", stated(source)))["source"]
    digest = stated(source)
    # Refusals: of every kind, with a canary wherever a request can carry one.
    odd = {hidden["key"]: hidden["text"]}
    for action in ("enable", "test"):
        await no(422, "POST", f"{path}/{action}", odd)
        await no(422, "POST", f"{path}/{action}", {**posted(source, action), **odd})
        wrong = {**posted(source, action), "expected_digest": hidden["digest"]}
        await no(409, "POST", f"{path}/{action}", wrong)
    await no(409, "POST", f"{path}/enable", {**digest, "shown_state": hidden["state"]})
    await no(422, "POST", f"{path}/enable", {**digest, "shown_state": [hidden["state"]]})
    await no(422, "POST", f"{path}/test", {**seen(source), "shown_state": hidden["state"]})
    await no(422, "PUT", credential, {**digest, "value": [hidden["credential"]]})
    await no(422, "PUT", credential, {**digest, "value": hidden["credential"] + "\0"})
    await no(422, "PUT", credential, {**digest, "value": hidden["credential"] * 3000})
    await no(413, "PUT", credential, {**digest, "value": hidden["credential"] * 30_000})
    await no(409, "PUT", credential, {**digest, "expected_digest": hidden["digest"], "value": "x"})
    await no(422, "PUT", f"{path}/credentials/other", {**digest, "value": hidden["credential"]})
    await no(422, "POST", f"{path}/approve", {**digest, "references": [hidden["text"]]})
    await no(422, "POST", f"{path}/approve", {**digest, "references": [f"ui.{hidden['text']}"]})
    for bad in (
        {"password": hidden["text"]},
        {"a_ref": f"console:{hidden['text']}"},
        {"a_ref": f"ui.{hidden['text']}"},
        {"a_ref": f"{hidden['text']}!"},
        {"url": f"https://u:{hidden['text']}@a.invalid"},
        {"text": f"{hidden['text']}\0"},
    ):
        await no(422, "POST", "", bench.definition(hidden["text"], bad))
        await no(422, "PUT", path, bench.edit(source, bad))
    for key in ("schedule", "connector_type"):
        await no(422, "POST", "", bench.definition("x", {}, **{key: hidden["text"]}))
    await no(409, "POST", "", bench.definition(shown["name"], {}))
    await no(404, "POST", f"/{hidden['text']}/enable", odd)
    await no(404, "PUT", f"{path}/credentials/{hidden['text']}", {})
    # Failures: of the store, of the database, of the directory.
    real = source_secrets.store

    def unstored(*_: Any) -> None:
        raise source_secrets.SourceSecretsUnavailable(hidden["fault"])

    monkeypatch.setattr(source_secrets, "store", unstored)
    await no(409, "PUT", credential, {**digest, "value": hidden["second"]})
    monkeypatch.setattr(source_secrets, "store", real)

    class Faulty:
        def __init__(self, inner: Any) -> None:
            self.inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

        async def execute(self, query: Any, params: Any = None) -> Any:
            if "FOR NO KEY UPDATE" in str(query):
                await self.inner.execute("SELECT %s::int", (hidden["fault"],))
            return await self.inner.execute(query, params)

    faulty = bench.rebuilt(connections=ActiveConnections(db_url, wrap=Faulty))
    await no(503, "PUT", credential, {**digest, "value": hidden["second"]}, faulty)
    lost = bench.rebuilt(source_secrets_dir=base / "absent")
    await no(409, "PUT", credential, {**digest, "value": hidden["second"]}, lost)

    marks = [*shown.values(), *hidden.values()]
    assert leaked(list(hidden.values()), [response_text(each) for each in good]) == []
    assert leaked(marks, [response_text(each) for each in refused]) == []
    assert any("ConnectorError" in text or "connector-error" in text for text in capture.texts)
    assert any("InvalidTextRepresentation" in text for text in capture.texts)  # the controls
    assert leaked(marks, capture.texts) == []
    held = [text for each in (bench, faulty, lost) for text in held_texts(each.console.app)]
    assert any("<ConsoleWriteRoutes>" in text for text in held)  # the control
    assert leaked(marks, held) == []
    stored = [text for rows in (await bench.everything()).values() for text in rows]
    assert leaked(marks, stored) == list(shown.values())
    assert leaked(marks, [f"{key}={value}" for key, value in os.environ.items()]) == []
    assert bench.file(source).read_text() == hidden["credential"]


async def test_each_write_leaves_one_record_after_its_commit(
    bench: Bench, capture: Records
) -> None:
    source = await bench.add("wiki", ENTERED)
    about = {"source_id": source["id"]}
    kind = {**about, "connector_type": bench.type}
    door = {"channel": "console", **about}

    def wrote(action: str, *, changed: bool = True) -> tuple[str, dict[str, Any]]:
        return "console write", {"action": action, "changed": changed, **door}

    def no(action: str, code: str) -> tuple[str, dict[str, Any]]:
        return "console write refused", {"action": action, "code": code, **door}

    assert capture.told() == [("source added", kind), ("source updated", kind), wrote("add")]
    source = await bench.store(source)
    assert capture.told() == [wrote("credential")]
    source = await bench.approve(source)
    assert capture.told() == [("source bound", {**kind, "bound": 1}), wrote("approve")]
    source = (await bench.post(source, "enable"))["source"]
    await bench.post(source, "enable")
    assert capture.told() == [
        ("source enabled", kind),
        wrote("enable"),
        wrote("enable", changed=False),
    ]
    await bench.post(source, "sync")
    await bench.post(source, "sync")
    assert capture.told() == [wrote("sync"), wrote("sync", changed=False)]
    edited = await bench.edited(source, {**ENTERED, "a": 1})
    assert capture.told() == [("source updated", kind), wrote("edit")]
    # An old approval goes in a commit of its own, and says so also when the request is refused.
    body = {**stated(edited), "value": " "}
    await bench.send("PUT", f"/{source['id']}/credentials/token", body)
    assert capture.told() == [("outdated approval removed", about), no("credential", "invalid")]
    await bench.store(edited)
    assert capture.told() == [wrote("credential")]
    await bench.post(source, "disable")
    await bench.post(source, "disable")
    assert capture.told() == [
        ("source disabled", kind),
        wrote("disable"),
        wrote("disable", changed=False),
    ]
    await bench.ok("DELETE", f"/{source['id']}")
    await bench.ok("DELETE", f"/{source['id']}")
    assert capture.told() == [wrote("remove"), wrote("remove", changed=False)]
    await bench.send("POST", f"/{source['id']}/sync", {})
    assert capture.told() == [no("sync", "removed")]
    await bench.send("POST", "/nothing/at-all", {})
    assert capture.told() == [
        ("console write refused", {"action": "unknown", "code": "not_found", "channel": "console"})
    ]


async def test_a_write_that_was_rolled_back_never_says_that_it_was_stored(
    bench: Bench, capture: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await bench.add("wiki", {})
    await bench.rows(
        "CREATE FUNCTION fail() RETURNS trigger LANGUAGE plpgsql AS "
        "$$BEGIN RAISE EXCEPTION 'canary-commit'; END$$"
    )
    await bench.rows(
        "CREATE CONSTRAINT TRIGGER fail AFTER INSERT OR UPDATE ON sources "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail()"
    )
    capture.told()
    for method, path, body, action, audited in (
        ("POST", "", bench.definition("other"), "add", True),
        ("PUT", f"/{source['id']}", bench.edit(source, {"a": 1}), "edit", True),
        ("POST", f"/{source['id']}/enable", stated(source), "enable", True),
        ("DELETE", f"/{source['id']}", None, "remove", False),
    ):
        assert (await bench.send(method, path, body)).status_code == 503
        told = capture.told()
        assert "console write" not in [message for message, _ in told]
        lost = [fields for message, fields in told if message == "console write not stored"]
        assert len(lost) == audited
        assert all(each["action"] == action and each["error"] == "RaiseException" for each in lost)
        assert all("source_id" in each for each in lost)
    # The second step of an addition is refused: the first one's audit record was wrong too.
    await bench.rows("DROP TRIGGER fail ON sources")
    await bench.send("POST", "", bench.definition("third", {**ENTERED, "password": "x"}))
    messages = [message for message, _ in capture.told()]
    assert messages == ["source added", "console write not stored", "console write refused"]
    monkeypatch.setattr(source_removal, "remove", None)
    assert (await bench.send("DELETE", f"/{source['id']}")).status_code == 503
    assert capture.told() == []
    assert json.dumps(await bench.rows("SELECT name FROM sources")) == '[["wiki"]]'
