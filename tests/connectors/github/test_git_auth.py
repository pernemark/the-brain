"""M05-4 criterion 8: the Git credential (decision 7), in token mode and in GitHub App mode.

Synthetic only: the token ``synthetic-github-token-0001``, the installation tokens
``synthetic-installation-token-000N`` and an RSA key generated in the test (M05-5's
``app_support``); the mint is replayed (M05-5's fixture shape), never sent.
"""

from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github import (
    AppGitCredentials,
    GitCredentials,
    GitHubClient,
    GitHubConnector,
    TokenGitCredentials,
)
from brain.connectors.github.app_credentials import InstallationTokens
from brain.connectors.github.client_factory import default_client_factory
from brain.connectors.github.git_auth import default_git_credentials
from brain.connectors.github.sync_config_policy import SyncSettings, parse_settings
from brain.core.connector_api import (
    Checkpoint,
    Credential,
    ItemRef,
    PermissionUnknown,
    Secret,
    SecretUnavailable,
    Source,
)
from brain.core.fetch_values import authorization
from tests.connectors.github.app_support import (
    TOKEN as INSTALLATION_TOKEN,
)
from tests.connectors.github.app_support import (
    KeyReads,
    iso,
    mint_answer,
    minted,
    sync_app_config,
)
from tests.connectors.github.git_support import (
    GitRig,
    SyncRecorder,
    git,  # noqa: F401
    git_run,
    git_url,
    name_of,
    off,
    repository,
    served,
)
from tests.connectors.github.rest_support import GHES, NOW, TOKEN, Clock, Reads
from tests.connectors.github.sync_support import (
    Ticks,
    config,
    permission_exchanges,
    record,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
GHES_ORIGIN = "https://ghes.example.test"


def basic(token: str) -> str:
    return "Basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()


def remotes(tmp_path: Path, web: str = "https://github.com") -> dict[str, Path]:
    return {git_url(name_of(1001), web): tmp_path / "1001.git"}


async def one_repository(tmp_path: Path) -> None:
    await repository(tmp_path / "1001.git", [{b"a.md": b"synthetic\n"}])


# --- token mode -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("api_url", "web"), [("https://api.github.com", "https://github.com"), (GHES, GHES_ORIGIN)]
)
async def test_basic_for_web_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_url: str, web: str
) -> None:
    await one_repository(tmp_path)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    settings = config(api_url=api_url)
    built = git_run(
        tmp_path, served(record(1001), api=api_url), remotes(tmp_path, web), settings=settings
    )
    await built.connector.discover(built.source)
    ((_, _, _, credential),) = recorder.calls
    assert credential is not None
    assert credential.origin == web
    assert authorization(credential) == basic(TOKEN)
    # The GHES form with its port kept: built directly (the fetch layer refuses that API port).
    port = TokenGitCredentials(built.source, "https://ghes.example.test:8443")
    found = await port.credential()
    assert found.origin == "https://ghes.example.test:8443"
    assert authorization(found) == basic(TOKEN)
    assert TOKEN not in repr(port)
    assert TOKEN not in repr(found)


async def test_read_on_first_use(tmp_path: Path) -> None:
    await one_repository(tmp_path)
    reads = Reads()
    GitHubConnector()
    built = git_run(tmp_path, served(off(1001)), remotes(tmp_path), reads=reads)
    assert reads.count == 0  # building reads nothing
    await built.connector.discover(built.source)  # no sync: the REST client's one read
    without_sync = reads.count
    assert without_sync == 1
    synced = git_run(
        tmp_path,
        served(record(1001), record(1002)),
        {**remotes(tmp_path), git_url(name_of(1002)): tmp_path / "1001.git"},
        reads=reads,
    )
    reads.count = 0
    await synced.connector.discover(synced.source)  # two syncs: one more read in all
    assert reads.count == without_sync + 1
    provider = TokenGitCredentials(synced.source, "https://github.com")
    reads.count = 0
    assert reads.count == 0  # built: nothing read
    await provider.credential()
    await provider.credential()
    assert reads.count == 1


async def test_credential_reaches_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    await one_repository(tmp_path)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    built = git_run(tmp_path, served(record(1001)), remotes(tmp_path))
    await built.connector.discover(built.source)
    await built.connector.changes(built.source, None)
    assert len(recorder.calls) == 2
    for _key, _url, _branches, credential in recorder.calls:
        assert credential is not None
        assert credential.origin == "https://github.com"
        assert authorization(credential) == basic(TOKEN)


class Fixed:
    """A Git provider double: a fixed credential, counted."""

    def __init__(self) -> None:
        self.calls = 0

    async def credential(self) -> Credential:
        self.calls += 1
        return Credential.basic("https://github.com", "x-access-token", Secret("synthetic-seam"))


async def test_provider_seam(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    await one_repository(tmp_path)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    fixed = Fixed()

    def factory(_source: Source, _settings: SyncSettings) -> GitCredentials:
        return fixed

    reads = Reads()
    built = git_run(
        tmp_path, served(record(1001)), remotes(tmp_path), reads=reads, git_credentials=factory
    )
    await built.connector.discover(built.source)
    assert fixed.calls == 1
    ((_, _, _, credential),) = recorder.calls
    assert credential is not None
    assert authorization(credential) == basic("synthetic-seam")
    assert reads.count == 1  # the REST client's read only


# --- App mode ----------------------------------------------------------------------------------


def live_minted(
    token: str = INSTALLATION_TOKEN, api: str = "https://api.github.com", times: int = 1
) -> Any:
    """A mint answer valid for an hour of the real clock (the default connector's clock)."""
    return minted(token, expires_at=iso(time.time() + 3600), api=api, times=times)


def app_run(
    tmp_path: Path,
    exchanges: list[Any],
    *,
    api_url: str = "https://api.github.com",
    web: str = "https://github.com",
    connector: Any = None,
    reads: KeyReads | None = None,
) -> GitRig:
    return git_run(
        tmp_path,
        exchanges,
        remotes(tmp_path, web),
        settings=sync_app_config(config(api_url=api_url)),
        reads=KeyReads() if reads is None else reads,
        connector=connector,
    )


def posts(built: GitRig) -> int:
    return sum(1 for hop in built.transport.sent if hop.method == "POST")


@pytest.mark.parametrize(
    ("api_url", "web"), [("https://api.github.com", "https://github.com"), (GHES, GHES_ORIGIN)]
)
async def test_app_basic_for_web_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_url: str, web: str
) -> None:
    await one_repository(tmp_path)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    reads = KeyReads()
    exchanges = [live_minted(api=api_url), *served(record(1001), api=api_url)]

    def default(_client: Any, ticks: Ticks) -> GitHubConnector:
        return GitHubConnector(now=ticks)  # the default factories: one cache

    built = app_run(tmp_path, exchanges, api_url=api_url, web=web, connector=default, reads=reads)
    await built.connector.discover(built.source)
    ((_, _, _, credential),) = recorder.calls
    assert credential is not None
    assert credential.origin == web
    assert authorization(credential) == basic(INSTALLATION_TOKEN)
    assert reads.count == 1  # the App key, once; ``token_ref`` is not configured nor read
    assert posts(built) == 1


async def test_app_no_mint_without_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    await one_repository(tmp_path)
    used: list[int] = []
    original = AppGitCredentials.credential

    async def counted(self: AppGitCredentials) -> Credential:
        used.append(1)
        return await original(self)

    monkeypatch.setattr(AppGitCredentials, "credential", counted)
    reads = KeyReads()
    connector = GitHubConnector()
    assert reads.count == 0
    value = record(1001)
    exchanges = [
        live_minted(),
        *permission_exchanges(1001, value, [], []),
        *served(off(1001), off(1002)),
    ]

    def same(_client: Any, _ticks: Ticks) -> GitHubConnector:
        return connector

    built = app_run(tmp_path, exchanges, connector=same, reads=reads)
    with pytest.raises(PermissionUnknown):  # M05-13: no mirror yet, and permissions never sync
        await built.connector.permissions(built.source, ItemRef("repo/1001/file/a.md"))
    await built.connector.changes(built.source, None)  # disabled repositories only
    sha = "a" * 40
    await built.connector.changes(built.source, Checkpoint(f"v3:git:1001:{sha}:{sha}:1"))
    await built.connector.discover(built.source)  # disabled repositories only: no sync
    assert used == []
    assert posts(built) == 1  # the REST calls' one token
    assert reads.count == 1
    with pytest.raises(Exception):  # noqa: B017,PT011 - any error: the point is no Git mint
        await built.connector.fetch(built.source, ItemRef(f"repo/1001/commit/{sha}"))
    assert used == []


async def test_app_one_cache(tmp_path: Path) -> None:
    await one_repository(tmp_path)

    def default(_client: Any, ticks: Ticks) -> GitHubConnector:
        return GitHubConnector(now=ticks)

    # REST, then a sync, on one instance: one POST.
    built = app_run(tmp_path, [live_minted(), *served(record(1001))], connector=default)
    await built.connector.discover(built.source)
    assert posts(built) == 1
    # A sync, then REST, through one cache: one POST.
    clock = Clock()
    tokens = InstallationTokens()
    git_factory = default_git_credentials(tokens, clock=clock, sleep=clock.sleep)
    client_factory = default_client_factory(tokens, clock=clock, sleep=clock.sleep)
    other = app_run(tmp_path, [minted(), *served(record(1001))])
    git_provider = git_factory(other.source, _settings(other.source))
    first = await git_provider.credential()
    client: GitHubClient = client_factory(other.source)
    await client.get_object(("repositories", 1001))
    assert posts(other) == 1
    assert authorization(first) == basic(INSTALLATION_TOKEN)
    # Two instances: two POSTs.
    two = app_run(tmp_path, [live_minted(times=2), *served(record(1001))])
    for _ in range(2):
        await GitHubConnector().discover(two.source)
    assert posts(two) == 2


def _settings(source: Source) -> SyncSettings:
    return parse_settings(source.config)


async def test_app_refresh_and_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    await one_repository(tmp_path)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    clock = Clock()
    tokens = InstallationTokens()

    def shared(_client: Any, ticks: Ticks) -> GitHubConnector:
        return GitHubConnector(
            now=ticks,
            client_factory=default_client_factory(tokens, clock=clock, sleep=clock.sleep),
            git_credentials=default_git_credentials(tokens, clock=clock, sleep=clock.sleep),
        )

    second_token = "synthetic-installation-token-0002"
    later = minted(second_token, expires_at=iso(NOW + 3300 + 3600))
    exchanges = [minted(), later, *served(record(1001))]
    built = app_run(tmp_path, exchanges, connector=shared)
    await built.connector.discover(built.source)
    clock.now += 3300  # at refresh_at (expiry less the 300-second margin)
    await built.connector.discover(built.source)
    tokens_seen = [authorization(call[3]) for call in recorder.calls if call[3] is not None]
    assert tokens_seen == [basic(INSTALLATION_TOKEN), basic(second_token)]
    assert posts(built) == 2
    # A failed mint raises, caches nothing and is replaced by no other credential.
    recorder.calls.clear()
    failing_tokens = InstallationTokens()
    failing = app_run(
        tmp_path,
        [mint_answer(401), *served(record(1001))],
        connector=lambda _c, ticks: GitHubConnector(
            now=ticks,
            client_factory=default_client_factory(failing_tokens, clock=clock, sleep=clock.sleep),
            git_credentials=default_git_credentials(failing_tokens, clock=clock, sleep=clock.sleep),
        ),
    )
    with pytest.raises(Exception) as raised:  # noqa: PT011 - checked below
        await failing.connector.discover(failing.source)
    assert not isinstance(raised.value, SecretUnavailable)
    assert len(failing_tokens) == 0
    assert recorder.calls == []


async def test_app_client_factory_seam(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    await one_repository(tmp_path)
    recorder = SyncRecorder()
    recorder.install(monkeypatch)
    clock = Clock()

    def given(_client: Any, ticks: Ticks) -> GitHubConnector:
        # A client_factory of its own (its own cache), and no git_credentials.
        factory = default_client_factory(InstallationTokens(), clock=clock, sleep=clock.sleep)
        return GitHubConnector(now=ticks, client_factory=factory)

    second = "synthetic-installation-token-0002"
    exchanges = [minted(), live_minted(second), *served(record(1001))]
    built = app_run(tmp_path, exchanges, connector=given)
    await built.connector.discover(built.source)
    ((_, _, _, credential),) = recorder.calls
    assert credential is not None
    assert credential.origin == "https://github.com"
    assert authorization(credential) == basic(second)  # the instance's own cache minted it
    assert posts(built) == 2
