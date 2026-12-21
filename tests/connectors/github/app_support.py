"""Helpers of the M05-5 GitHub App tests: generated keys, synthetic secrets, mint exchanges, rigs.

Synthetic data only. No private key is committed: every key is generated here at test time with
``cryptography`` and handed to the ``SecretReader`` in memory. App and installation ids are made-up
numbers; tokens are visibly synthetic (``synthetic-installation-token-0001``); the hosts are
``api.github.com`` (replayed, never reached) and ``ghes.example.test``. The fetch layer runs for
real over the replay transport, so nothing opens a socket.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa

from brain.connectors.github import (
    AppCredentials,
    GitHubClient,
    InstallationTokens,
    default_client_factory,
)
from brain.connectors.github.api_config_policy import api_base
from brain.connectors.github.app_config_policy import AppSettings
from brain.core.connector_api import Credential, SecretReader, Source
from brain.core.fetch_adapters import Hop
from brain.core.fetch_values import authorization
from brain.core.log import JsonFormatter
from brain.testing.fake_connector import make_source
from brain.testing.fake_fetch import Exchange, Replayed, ReplayTransport, load_exchanges
from brain.testing.fake_fetch import replay_fetcher as _replay_fetcher
from tests.connectors.github.rest_support import JSON, Clock

FIXTURES = Path(__file__).parent / "fixtures" / "app"
API = "https://api.github.com"
GHES = "https://ghes.example.test/api/v3"
GHES_ORIGIN = "https://ghes.example.test"
APP_ID = 1001
INSTALLATION_ID = 2002
KEY_NAME = "github_app_key"
KEY_NAME_2 = "github_app_key_2"
TOKEN = "synthetic-installation-token-0001"
TOKEN2 = "synthetic-installation-token-0002"
TOKEN_CANARY = "LEAK-CANARY-GITHUB-INSTALLATION-TOKEN"
KEY_CANARY = "LEAK-CANARY-GITHUB-APP-KEY"
NOW = 1_800_000_000.0


def mint_url(api: str = API, installation_id: int = INSTALLATION_ID) -> str:
    return f"{api}/app/installations/{installation_id}/access_tokens"


def iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def token_body(token: str = TOKEN, expires_at: Any = None, **extra: Any) -> bytes:
    value: dict[str, Any] = {
        "token": token,
        "expires_at": iso(NOW + 3600) if expires_at is None else expires_at,
        "permissions": {"metadata": "read"},
        "repository_selection": "all",
    }
    value.update(extra)
    return json.dumps(value).encode("utf-8")


def minted(
    token: str = TOKEN,
    *,
    expires_at: Any = None,
    api: str = API,
    installation_id: int = INSTALLATION_ID,
    times: int = 1,
) -> Exchange:
    """A 201 mint answer (``expires_at`` an ISO string, default an hour after :data:`NOW`)."""
    return Exchange(
        "POST",
        mint_url(api, installation_id),
        201,
        JSON,
        token_body(token, expires_at),
        times=times,
    )


def mint_answer(
    status: int,
    headers: tuple[tuple[str, str], ...] = (),
    data: bytes = b"",
    *,
    api: str = API,
    times: int = 1,
) -> Exchange:
    return Exchange("POST", mint_url(api), status, headers, data, times=times)


def fixture(name: str) -> list[Exchange]:
    return load_exchanges(FIXTURES / name)


# --- keys (generated at test time, never committed) -------------------------------------------


@cache
def _generated(bits: int, exponent: int) -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=exponent, key_size=bits)


def rsa_key(bits: int = 2048, exponent: int = 65537) -> rsa.RSAPrivateKey:
    """A generated RSA key, one per size and exponent for the whole test session."""
    return _generated(bits, exponent)


def pem(key: Any, form: str = "pkcs1", password: bytes | None = None) -> str:
    encoding = serialization.Encoding.PEM
    fmt = (
        serialization.PrivateFormat.TraditionalOpenSSL
        if form == "pkcs1"
        else serialization.PrivateFormat.PKCS8
    )
    crypt: serialization.KeySerializationEncryption = (
        serialization.NoEncryption()
        if password is None
        else serialization.BestAvailableEncryption(password)
    )
    return str(key.private_bytes(encoding, fmt, crypt).decode("ascii"))


@cache
def default_pem() -> str:
    return pem(rsa_key(2048))


def ec_pem() -> str:
    return pem(ec.generate_private_key(ec.SECP256R1()), "pkcs8")


def ed25519_pem() -> str:
    return pem(ed25519.Ed25519PrivateKey.generate(), "pkcs8")


def public_pem(key: rsa.RSAPrivateKey | None = None) -> str:
    public = (key or rsa_key()).public_key()
    return public.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("ascii")


def pem_body_runs(text: str, run: int = 32) -> list[str]:
    """Every ``run``-character piece of the PEM's base64 body (for leak checks)."""
    body = "".join(line for line in text.splitlines() if not line.startswith("-----"))
    return [body[start : start + run] for start in range(0, len(body) - run + 1)]


# --- JWT checks -----------------------------------------------------------------------------


def unb64(segment: str) -> bytes:
    assert "=" not in segment
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def jwt_parts(jwt: str) -> tuple[dict[str, Any], dict[str, Any], bytes, bytes]:
    """Header, claims (decoded keeping key order), signature and signing input of ``jwt``."""
    header, claims, signature = jwt.split(".")
    return (
        json.loads(unb64(header)),
        json.loads(unb64(claims)),
        unb64(signature),
        f"{header}.{claims}".encode("ascii"),
    )


def verify_jwt(jwt: str, key: rsa.RSAPrivateKey | None = None) -> dict[str, Any]:
    """The claims of ``jwt`` after its PKCS1v15 SHA-256 signature verifies with ``key``."""
    _, claims, signature, signed = jwt_parts(jwt)
    (key or rsa_key()).public_key().verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())
    return claims


def bearer(hop: Any) -> str | None:
    value = hop.header("Authorization")
    if value is None:
        return None
    assert value.startswith("Bearer ")
    return str(value.removeprefix("Bearer "))


# --- secrets, sources and rigs ----------------------------------------------------------------


@dataclass
class KeyReads:
    """A secret reader over the synthetic App key that counts reads."""

    key: str | None = None
    count: int = 0
    names: tuple[str, ...] = (KEY_NAME, KEY_NAME_2)

    def read(self, name: str) -> str:
        self.count += 1
        if name not in self.names:
            raise KeyError("no such synthetic secret")
        return default_pem() if self.key is None else self.key

    def reader(self) -> SecretReader:
        return SecretReader(self.read)


def app_config(api_url: str = API, **changes: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "api_url": api_url,
        "app_id": APP_ID,
        "installation_id": INSTALLATION_ID,
        "private_key_ref": KEY_NAME,
    }
    value.update(changes)
    return value


class Transport(ReplayTransport):
    """The replay transport, suspending once per hop as a network send would; with ``tick``,
    every hop sent moves ``clock`` that many seconds."""

    def __init__(self, exchanges: list[Exchange], clock: Clock | None = None, tick: float = 0):
        super().__init__(exchanges)
        self.clock = clock
        self.tick = tick

    async def send(self, hop: Hop) -> Replayed:
        if self.clock is not None:
            self.clock.now += self.tick
        await asyncio.sleep(0)  # a real suspension, so concurrent callers interleave here
        return await super().send(hop)


def replay_fetcher(transport: ReplayTransport, source_id: UUID) -> Any:
    return _replay_fetcher(transport, source_id=source_id)


@dataclass
class AppRig:
    transport: ReplayTransport
    source: Source
    clock: Clock
    reads: KeyReads
    tokens: InstallationTokens = field(default_factory=InstallationTokens)

    def provider(self, source: Source | None = None) -> AppCredentials:
        built = self.source if source is None else source
        api = api_base(built.config["api_url"])
        settings = AppSettings(
            built.config["app_id"], built.config["installation_id"], built.config["private_key_ref"]
        )
        return AppCredentials(
            built, api, settings, tokens=self.tokens, clock=self.clock, sleep=self.clock.sleep
        )

    def client(self, source: Source | None = None) -> GitHubClient:
        build = default_client_factory(self.tokens, clock=self.clock, sleep=self.clock.sleep)
        return build(self.source if source is None else source)

    def source_with(self, config: dict[str, Any], source_id: UUID | None = None) -> Source:
        """Another source over the same transport and reads (``source_id`` new by default)."""
        found = source_id or uuid4()
        return make_source(
            "github",
            config,
            self.reads.reader(),
            replay_fetcher(self.transport, found),
            source_id=found,
        )

    def posts(self) -> list[Any]:
        return [hop for hop in self.transport.sent if hop.method == "POST"]

    def gets(self) -> list[Any]:
        return [hop for hop in self.transport.sent if hop.method == "GET"]


def app_rig(
    exchanges: list[Exchange] | ReplayTransport,
    *,
    config: dict[str, Any] | None = None,
    reads: KeyReads | None = None,
    clock: Clock | None = None,
) -> AppRig:
    transport = exchanges if isinstance(exchanges, ReplayTransport) else Transport(exchanges)
    clock = clock or Clock()
    reads = reads or KeyReads()
    source_id = uuid4()
    source = make_source(
        "github",
        app_config() if config is None else config,
        reads.reader(),
        replay_fetcher(transport, source_id),
        source_id=source_id,
    )
    return AppRig(transport, source, clock, reads)


def credential_token(credential: Credential) -> str:
    """The token a credential carries, as the transport would write it (tests only)."""
    return str(authorization(credential).removeprefix("Bearer "))


# --- the refused App settings (M05-5 criterion 1) ---------------------------------------------

_MISSING = object()
APP_KEYS = ("app_id", "installation_id", "private_key_ref")
APP_VALUES: dict[str, Any] = {
    "app_id": APP_ID,
    "installation_id": INSTALLATION_ID,
    "private_key_ref": KEY_NAME,
}
BAD_IDS: tuple[tuple[str, Any], ...] = (
    ("true", True),
    ("0", 0),
    ("minus-1", -1),
    ("2-53", 2**53),
    ("str", "123"),
    ("float", 1.0),
)


def sync_app_config(base: dict[str, Any], *, token: bool = False, **changes: Any) -> dict[str, Any]:
    """``base`` (an M05-3 settings dict) in App mode: the App keys, ``token_ref`` only when
    ``token``; ``changes`` set a key, or drop it when given ``_MISSING``."""
    value = {key: given for key, given in base.items() if key != "token_ref"}
    value.update(APP_VALUES)
    if token:
        value["token_ref"] = base["token_ref"]
    for key, given in changes.items():
        if given is _MISSING:
            value.pop(key, None)
        else:
            value[key] = given
    return value


def refused_app_settings(base: dict[str, Any]) -> dict[str, tuple[dict[str, Any], str]]:
    """Every refused App combination of criterion 1, as ``{id: (settings, reason)}``."""
    found: dict[str, tuple[dict[str, Any], str]] = {
        "auth-neither": (
            {key: given for key, given in base.items() if key != "token_ref"},
            "auth",
        ),
        "auth-all-and-token": (sync_app_config(base, token=True), "auth"),
        "unknown-app_secret_ref": (sync_app_config(base, app_secret_ref="x_ref"), "settings"),
        "unknown-client_id": (sync_app_config(base, client_id="synthetic-client"), "settings"),
        "private_key_ref-int": (sync_app_config(base, private_key_ref=7), "auth"),
    }
    subsets = [
        (APP_KEYS[0],),
        (APP_KEYS[1],),
        (APP_KEYS[2],),
        (APP_KEYS[0], APP_KEYS[1]),
        (APP_KEYS[0], APP_KEYS[2]),
        (APP_KEYS[1], APP_KEYS[2]),
    ]
    for kept in subsets:
        dropped = {key: _MISSING for key in APP_KEYS if key not in kept}
        for token in (False, True):
            name = f"auth-only-{'-'.join(kept)}{'-and-token' if token else ''}"
            found[name] = (sync_app_config(base, token=token, **dropped), "auth")
    for key in ("app_id", "installation_id"):
        for label, bad in BAD_IDS:
            found[f"{key}-{label}"] = (sync_app_config(base, **{key: bad}), key)
    return found


# --- log capture and leak checks --------------------------------------------------------------


@contextmanager
def captured_logs() -> Iterator[io.StringIO]:
    """Every log record, at ``DEBUG`` on the root logger, through the platform's JSON formatter."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.setLevel(logging.DEBUG)
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield stream
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


def error_texts(error: BaseException) -> list[str]:
    """``str``, ``repr`` and ``args`` of ``error`` and of every error in its cause and context."""
    texts: list[str] = []
    seen: set[int] = set()
    pending: list[BaseException | None] = [error]
    while pending:
        found = pending.pop()
        if found is None or id(found) in seen:
            continue
        seen.add(id(found))
        texts += [str(found), repr(found), *(repr(arg) for arg in found.args)]
        pending += [found.__cause__, found.__context__]
    return texts
