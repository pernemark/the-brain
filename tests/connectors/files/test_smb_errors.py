"""No canary in any log record or exception of the SMB backend, and no exception chain
(``docs/work/M04-20.md`` criterion 4, "Credentials").

``LEAK-CANARY-SMB-<n>`` is the wrong password, the unknown user, file and directory names, a
file's content; a descriptor's canary is a SID. Every error path of criteria 3 to 9 is driven with
a ``DEBUG`` handler on the root logger and ``brain.core.log.configure`` applied.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest

from brain.config import Settings
from brain.connectors.files import FileShareConnector
from brain.connectors.files import smb_wire as w
from brain.connectors.files.backend import BackendError, open_backend
from brain.core import log
from brain.core.connector_api import ConnectorError, ItemRef, PermissionUnknown, Source
from tests.connectors.files import smb_frames, smb_support, support
from tests.connectors.files.nt_encode import EVERYONE, deny
from tests.connectors.files.smb_nt import FILE_READ, NtArea, nt_area
from tests.connectors.files.smb_relay import Relay
from tests.connectors.files.smb_support import Wires
from tests.connectors.files.test_errors import Records

pytestmark = pytest.mark.anyio
CANARY = "LEAK-CANARY-SMB-"
CANARY_SID = "S-1-5-21-998877661-998877662-998877663-4242"
CANARIES = (CANARY, "998877661", CANARY.encode("utf-16-le").decode("latin-1"))


@pytest.fixture
def records() -> Iterator[Records]:
    """``log.configure`` as a process runs it, then a DEBUG handler beside it."""
    root = logging.getLogger()
    saved, level = list(root.handlers), root.level
    log.configure(Settings.model_validate({"log_level": "DEBUG"}))
    handler = Records()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        root.handlers[:] = saved
        root.setLevel(level)


@pytest.fixture
def area() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"{CANARY}{uuid.uuid4().hex[:8]}") as made:
        yield made


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    return smb_support.count_wires(monkeypatch)


def _clean(error: BaseException, records: Records) -> None:
    assert error.__cause__ is None
    assert error.__context__ is None
    texts = [str(error), repr(error), repr(error.args)]
    for record in records.records:
        texts += [record.getMessage(), repr(record.args), str(record.exc_text), record.name]
        assert not record.exc_info
    for text in texts:
        for canary in CANARIES:
            assert canary not in text


async def _raises(call: Callable[[], Awaitable[Any]], records: Records) -> None:
    with pytest.raises(ConnectorError) as raised:
        await call()
    _clean(raised.value, records)


async def _all_methods(src: Source, ref: ItemRef, records: Records) -> None:
    connector = FileShareConnector()
    await _raises(lambda: connector.discover(src), records)
    await _raises(lambda: connector.changes(src, None), records)
    await _raises(lambda: connector.fetch(src, ref), records)
    await _raises(lambda: connector.permissions(src, ref), records)


def _tree(area: NtArea) -> dict[str, ItemRef]:
    area.directory(CANARY + "1")
    names = {"file": CANARY + "2", "inner": CANARY + "1/" + CANARY + "3", "denied": CANARY + "4"}
    for name in names.values():
        area.file(name, EVERYONE, CANARY_SID, data=(CANARY + "content").encode() * 4)
    area.grant(names["denied"], EVERYONE, more=[deny(CANARY_SID, FILE_READ)])
    return {key: ItemRef(area.external_id(name), name) for key, name in names.items()}


async def test_configuration_and_connection_errors(
    area: NtArea, records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = _tree(area)["file"]
    for change in (
        {"share": CANARY + "$"},
        {"share_path": f"a/../{CANARY}"},
        {"host": CANARY + "HOST"},
        {"principal_host": CANARY + "/x"},
    ):
        base = smb_support.smb_source(area.stand, area.name)
        config = {**base.config, **change}
        bad = Source(base.id, "files", config, base.secrets, fetcher=base.fetcher)
        await _all_methods(bad, ref, records)
    for src in (
        smb_support.smb_source(area.stand, area.name, password=CANARY + "password"),
        smb_support.smb_source(area.stand, area.name, user=CANARY + "user"),
        smb_support.smb_source(area.stand, area.name, share=CANARY + "share"),
        smb_support.smb_source(area.stand, area.name + "/" + CANARY + "missing"),
        smb_support.smb_source(area.stand, area.name, allow=False),
    ):
        await _all_methods(src, ref, records)
    monkeypatch.setenv("LM_COMPAT_LEVEL", CANARY + "level")
    await _all_methods(area.source(), ref, records)


async def test_item_errors(area: NtArea, records: Records, wires: Wires) -> None:
    refs = _tree(area)
    connector = FileShareConnector()
    small = area.source(limit=10)
    await _raises(lambda: connector.fetch(small, refs["file"]), records)
    src = area.source()
    for path in (CANARY + "1", CANARY + "gone", CANARY + "1/" + CANARY + "gone", CANARY + "%"):
        ref = ItemRef(refs["file"].external_id, path)
        await _raises(lambda ref=ref: connector.fetch(src, ref), records)  # type: ignore[misc]
        await _raises(lambda ref=ref: connector.permissions(src, ref), records)  # type: ignore[misc]
    await _raises(lambda: connector.permissions(src, refs["denied"]), records)
    # the platform's own account may not read a file whose DACL is empty
    area.writer.set_dacl(CANARY + "2", [])
    await _raises(lambda: connector.fetch(src, refs["file"]), records)


@pytest.mark.parametrize("request_name", smb_support.REQUESTS[:4])
@pytest.mark.parametrize("failure", ["status", "failure", "library", "garbage"])
async def test_wire_errors(
    area: NtArea, records: Records, wires: Wires, request_name: str, failure: str
) -> None:
    """Each request of the backend fails in turn, also with an exception carrying a canary."""
    refs = _tree(area)
    src = area.source()

    def fail(name: str, args: tuple[Any, ...], result: Any) -> Any:
        if name != request_name or (name == "create" and CANARY not in str(args[0])):
            return result
        if failure == "status":
            raise w.WireStatus(0xC000_009C)
        if failure == "failure":
            raise w.WireFailure
        if failure == "library" or name == "create":
            raise RuntimeError(CANARY + "library")
        return CANARY.encode() * 3

    wires.afters.append(fail)
    connector = FileShareConnector()
    if request_name == "read":
        if failure != "garbage":
            await _raises(lambda: connector.fetch(src, refs["inner"]), records)
        return
    if request_name == "query_directory":
        await _raises(lambda: connector.discover(src), records)
        await _raises(lambda: connector.changes(src, None), records)
        return
    await _all_methods(src, refs["inner"], records)


async def test_a_refused_frame(area: NtArea, records: Records, wires: Wires) -> None:
    """The receive guard's refusal, with a canary in the refused plaintext frame."""
    _tree(area)
    with Relay(area.stand.host, area.stand.port) as relay:
        forged = smb_frames.framed(
            smb_frames.header(smb_frames.QUERY_DIRECTORY) + CANARY.encode("utf-16-le") * 4
        )

        def arm(name: str, args: tuple[Any, ...]) -> None:
            if name == "query_directory":
                relay.edit = lambda at, frame: forged

        wires.hooks.append(arm)
        src = smb_support.smb_source(area.stand, area.name, port=relay.port)
        with pytest.raises(BackendError) as raised:
            async with open_backend(src) as backend:
                await backend.list_directory(())
        _clean(raised.value, records)
        await _raises(lambda: FileShareConnector().discover(src), records)


async def test_success_logs_no_canary(area: NtArea, records: Records) -> None:
    refs = _tree(area)
    src = area.source()
    await support.discover(src)
    await support.full_pass(src)
    await support.fetch(src, refs["inner"])
    await FileShareConnector().permissions(src, refs["inner"])
    with pytest.raises(PermissionUnknown) as raised:
        await FileShareConnector().permissions(src, refs["denied"])
    _clean(raised.value, records)
