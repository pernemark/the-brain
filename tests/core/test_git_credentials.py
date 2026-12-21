"""Credentials and no data in errors, logs or ``repr`` s (M05-7 criterion 7).

The canary ``LEAK-CANARY-GIT`` is the credential's secret, then a URL path, a branch name, a key
and an error body; it reaches no argument list, file, log record, exception or ``repr``.
"""

from __future__ import annotations

import base64
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
import trustme

from brain.core.connector_errors import ConnectorError, FetchRefused, MirrorFailed
from brain.core.fetch_values import Credential
from brain.core.log import JsonFormatter
from brain.core.secret_refs import Secret
from brain.testing.fake_git import add_commits, make_repository
from tests.core.git_servers import Behaviour, git_server
from tests.core.git_support import (
    HOST,
    RecordingRunner,
    ca,  # noqa: F401
    ca_file,
    entry,
    files_under,
    git,  # noqa: F401
    pinned,
    server_tls,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
CANARY = "LEAK-CANARY-GIT"


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.setFormatter(JsonFormatter())
        self.records: list[logging.LogRecord] = []
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)
        self.lines.append(self.format(record))


@pytest.fixture
def capture() -> Iterator[Capture]:
    handler = Capture()
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


def texts_of(error: BaseException | None) -> list[str]:
    texts: list[str] = []
    seen = 0
    while error is not None and seen < 10:
        texts += [str(error), repr(error), repr(error.args)]
        texts += [repr(error.__cause__), repr(error.__context__)]
        error = error.__cause__ or error.__context__
        seen += 1
    return texts


def record_texts(capture: Capture) -> list[str]:
    texts = list(capture.lines)
    for record in capture.records:
        texts += [record.getMessage(), repr(record.args), repr(vars(record))]
    return texts


def assert_clean(texts: list[str], *needles: str) -> None:
    for text in texts:
        for needle in needles:
            assert needle.lower() not in text.lower()


@pytest.fixture
async def served(tmp_path: Path) -> tuple[Path, list[str]]:
    served = tmp_path / "served"
    served.mkdir()
    ids = await make_repository(served / "repo.git", [{b"a": b"1"}])
    return served, ids


async def test_credential_sent_to_its_origin_only_through_the_environment(
    ca: trustme.CA,  # noqa: F811
    tmp_path: Path,
    served: tuple[Path, list[str]],
    capture: Capture,
) -> None:
    root, ids = served
    with git_server(root, tls=server_tls(ca)) as server:
        origin = f"https://{HOST}:{server.port}"
        runner = RecordingRunner()
        rig = pinned(
            tmp_path / "m",
            allow=[entry(HOST, server.port)],
            ca_path=ca_file(ca, tmp_path),
            runner=runner,
        )
        (tmp_path / "m").mkdir()
        url = server.url(HOST, "repo.git")
        bearer = Credential.bearer(origin, Secret(CANARY))
        assert await rig.store.sync("r1", url, branches=["main"], credential=bearer) == {
            "main": ids[0]
        }
        assert server.requests
        assert {seen.authorization for seen in server.requests} == {f"Bearer {CANARY}"}
        server.requests.clear()
        await add_commits(root / "repo.git", [{b"b": b"2"}])
        basic = Credential.basic(origin, "x-access-token", Secret(CANARY))
        await rig.store.sync("r1", url, branches=["main"], credential=basic)
        token = base64.b64encode(f"x-access-token:{CANARY}".encode()).decode()
        assert {seen.authorization for seen in server.requests} == {f"Basic {token}"}
        # Only the environment of the remote calls holds it, for the exact origin.
        for call in runner.calls:
            assert all(CANARY not in str(arg) for arg in call.argv)
            assert all(
                not isinstance(arg, bytes) or CANARY.encode() not in arg for arg in call.argv
            )
            held = {k: v for k, v in call.env.items() if CANARY in v or token in v}
            if held:
                assert call.env["GIT_CONFIG_COUNT"] == "1"
                assert call.env["GIT_CONFIG_KEY_0"] == f"http.{origin}/.extraHeader"
                assert set(held) == {"GIT_CONFIG_VALUE_0"}
        # No file under the mirror root holds it.
        for path in files_under(tmp_path / "m"):
            data = path.read_bytes()
            assert CANARY.encode() not in data
            assert token.encode() not in data
        mirror = await rig.store.open("r1")
        assert mirror is not None
        value = await mirror.commit(ids[0])
        assert_clean([repr(rig.store), repr(mirror), repr(value), str(value)], CANARY)
        # A refused remote (401) with the credential: the error and the log are clean.
        server.behaviour.status = 401
        with pytest.raises(MirrorFailed) as info:
            await rig.store.sync("r1", url, branches=["main"], credential=bearer)
        assert info.value.reason == "denied"
        assert_clean(texts_of(info.value), CANARY, token, HOST, "repo.git")
    assert_clean(record_texts(capture), CANARY, token)


async def test_credential_refused_before_git(tmp_path: Path) -> None:
    runner = RecordingRunner()
    rig = pinned(
        tmp_path,
        allow=[entry(HOST, 8080), entry(HOST, 8443)],
        runner=runner,
    )
    url = f"https://{HOST}:8443/org/repo.git"
    for credential in (
        Credential.bearer("https://other.test:8443", Secret(CANARY)),
        Credential.bearer(f"https://{HOST}:8444", Secret(CANARY)),
        Credential.bearer(f"http://{HOST}:8443", Secret(CANARY)),
        CANARY,
    ):
        with pytest.raises(FetchRefused) as info:
            await rig.store.sync("r1", url, branches=["main"], credential=credential)
        assert info.value.reason == "credential"
        assert_clean(texts_of(info.value), CANARY)
    # Plain http to an allow-listed host, but without plain_http_credentials.
    plain = Credential.bearer(f"http://{HOST}:8080", Secret(CANARY))
    with pytest.raises(FetchRefused) as info:
        await rig.store.sync(
            "r1", f"http://{HOST}:8080/org/repo.git", branches=["main"], credential=plain
        )
    assert info.value.reason == "credential"
    assert runner.calls == []
    assert rig.resolver.calls == []


async def test_plain_http_credential_when_allowed(
    tmp_path: Path, served: tuple[Path, list[str]]
) -> None:
    root, ids = served
    with git_server(root) as server:
        rig = pinned(tmp_path / "m", allow=[entry(HOST, server.port, plain_http_credentials=True)])
        (tmp_path / "m").mkdir()
        url = server.url(HOST, "repo.git", scheme="http")
        plain = Credential.bearer(f"http://{HOST}:{server.port}", Secret(CANARY))
        assert await rig.store.sync("r1", url, branches=["main"], credential=plain) == {
            "main": ids[0]
        }
        assert {seen.authorization for seen in server.requests} == {f"Bearer {CANARY}"}


async def test_canary_in_url_branch_key_and_error_body(
    ca: trustme.CA,  # noqa: F811
    tmp_path: Path,
    served: tuple[Path, list[str]],
    capture: Capture,
) -> None:
    root, _ = served
    behaviour = Behaviour()
    errors: list[BaseException] = []
    with git_server(root, tls=server_tls(ca), behaviour=behaviour) as server:
        rig = pinned(
            tmp_path / "m", allow=[entry(HOST, server.port)], ca_path=ca_file(ca, tmp_path)
        )
        (tmp_path / "m").mkdir()
        url = server.url(HOST, "repo.git")
        cases = [
            ("r1", server.url(HOST, f"{CANARY}.git"), ["main"]),
            ("r1", url, [CANARY]),
            (CANARY.lower(), server.url(HOST, "missing.git"), ["main"]),
        ]
        for key, target, branches in cases:
            try:
                await rig.store.sync(key, target, branches=branches)
            except ConnectorError as exc:
                errors.append(exc)
        behaviour.error_body = f"fatal: {CANARY} {url}\n".encode() * 100
        with pytest.raises(ConnectorError) as info:
            await rig.store.sync("r1", url, branches=["main"])
        errors.append(info.value)
        behaviour.error_body = None
        behaviour.status = 403
        behaviour.error_body = f"remote: {CANARY}\n".encode()
        with pytest.raises(ConnectorError) as info:
            await rig.store.sync("r1", url, branches=["main"])
        errors.append(info.value)
    assert len(errors) >= 3
    texts = [text for error in errors for text in texts_of(error)]
    assert_clean(texts, CANARY, HOST, "repo.git", "missing.git")
    lines = record_texts(capture)
    assert_clean(lines, CANARY, HOST, "repo.git", "missing.git")
    git_records = [r for r in capture.records if r.name == "brain.core.git"]
    assert git_records
    for record in git_records:
        fields = getattr(record, "fields", {})
        assert set(fields) == {"source_id", "reason", "operation"}
