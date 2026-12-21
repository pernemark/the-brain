"""M05-5 criteria 2 and 3: the App private key and the App JWT (decisions 3 and 4).

Every key is generated at test time (``app_support``); none is committed.
"""

from __future__ import annotations

import datetime as dt
import pickle
import re
from typing import Any

import pytest
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.x509.oid import NameOID

from brain.connectors.github import ConfigInvalid
from brain.connectors.github.app_jwt import AppKey, load_key, sign_jwt
from brain.connectors.github.jwt_policy import assemble, claims, signing_input
from brain.core.connector_api import SecretUnavailable
from tests.connectors.github.app_support import (
    APP_ID,
    KEY_CANARY,
    NOW,
    KeyReads,
    app_rig,
    bearer,
    ec_pem,
    ed25519_pem,
    iso,
    jwt_parts,
    minted,
    pem,
    pem_body_runs,
    public_pem,
    rsa_key,
    verify_jwt,
)
from tests.connectors.github.rest_support import Clock

pytestmark = pytest.mark.anyio
SEGMENT = re.compile(r"[A-Za-z0-9_-]+")


def certificate_pem() -> str:
    key = rsa_key()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic.example.test")])
    start = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(start)
        .not_valid_after(start + dt.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


ACCEPTED = {
    "2048-pkcs1": lambda: pem(rsa_key(2048), "pkcs1"),
    "2048-pkcs8": lambda: pem(rsa_key(2048), "pkcs8"),
    "4096-pkcs1": lambda: pem(rsa_key(4096), "pkcs1"),
    "4096-pkcs8": lambda: pem(rsa_key(4096), "pkcs8"),
}
REFUSED = {
    "1024": lambda: pem(rsa_key(1024)),
    "1536": lambda: pem(rsa_key(1536)),
    "4104": lambda: pem(rsa_key(4104)),
    "exponent-3": lambda: pem(rsa_key(2048, 3)),
    "encrypted-pkcs8": lambda: pem(rsa_key(2048), "pkcs8", b"synthetic-passphrase"),
    "ec-p256": ec_pem,
    "ed25519": ed25519_pem,
    "public-key": public_pem,
    "certificate": certificate_pem,
    "empty-pem": lambda: "-----BEGIN RSA PRIVATE KEY-----\n-----END RSA PRIVATE KEY-----\n",
    "canary": lambda: (
        f"-----BEGIN RSA PRIVATE KEY-----\n{KEY_CANARY}\n-----END RSA PRIVATE KEY-----\n"
    ),
    "garbage": lambda: f"not a key {KEY_CANARY}",
}


def chain(error: BaseException) -> list[str]:
    texts: list[str] = []
    seen: BaseException | None = error
    while seen is not None:
        texts += [str(seen), repr(seen), *(repr(arg) for arg in seen.args)]
        seen = seen.__cause__ or seen.__context__
    return texts


@pytest.mark.parametrize("make", ACCEPTED.values(), ids=ACCEPTED.keys())
def test_accepted_keys(make: Any) -> None:
    text = make()
    built = app_rig([], reads=KeyReads(key=text))
    key = load_key(built.source)
    assert type(key) is AppKey
    assert repr(key) == str(key) == "<AppKey>"
    for run in pem_body_runs(text)[:: len(text) // 8]:
        assert run not in repr(key)
    with pytest.raises(TypeError):
        pickle.dumps(key)


@pytest.mark.parametrize("make", REFUSED.values(), ids=REFUSED.keys())
def test_refused_keys(make: Any) -> None:
    text = make()
    built = app_rig([], reads=KeyReads(key=text))
    with pytest.raises(ConfigInvalid) as raised:
        load_key(built.source)
    error = raised.value
    assert error.reason == "private_key"
    assert error.__cause__ is None
    assert error.__context__ is None
    assert error.__suppress_context__ is True
    texts = chain(error)
    for text_found in texts:
        assert KEY_CANARY not in text_found
        for run in pem_body_runs(text)[:: max(1, len(text) // 16)]:
            assert run not in text_found


def test_missing_secret_propagates() -> None:
    built = app_rig([], reads=KeyReads())
    source = built.source_with({**dict(built.source.config), "private_key_ref": "other_key"})
    with pytest.raises(SecretUnavailable):
        load_key(source)


async def test_key_read_once_per_provider() -> None:
    """Three mints by one provider read the key once; never at construction; never from cache."""
    clock = Clock()
    reads = KeyReads()
    built = app_rig(
        [
            minted(expires_at=iso(NOW + 3600)),
            minted(expires_at=iso(NOW + 3600 + 3300)),
            minted(expires_at=iso(NOW + 3600 + 6600)),
        ],
        reads=reads,
        clock=clock,
    )
    provider = built.provider()
    assert reads.count == 0
    await provider.credential()
    assert reads.count == 1
    clock.now += 3300
    await provider.credential()
    clock.now += 3300
    await provider.credential()
    assert len(built.posts()) == 3
    assert reads.count == 1
    cached = built.provider()
    await cached.credential()
    assert reads.count == 1
    assert len(built.posts()) == 3


def test_claims_and_header() -> None:
    signed = signing_input(1_800_000_000.9, APP_ID)
    header, body = signed.decode("ascii").split(".")
    for segment in (header, body):
        assert SEGMENT.fullmatch(segment)
    assert claims(1_800_000_000.9, APP_ID) == {
        "iat": 1_799_999_940,
        "exp": 1_800_000_540,
        "iss": APP_ID,
    }
    assert assemble(b"a.b", b"\xff\xfe") == "a.b.__4"


async def test_jwt_of_a_mint() -> None:
    clock = Clock(now=1_800_000_000.9)
    built = app_rig([minted()], clock=clock)
    await built.provider().credential()
    (post,) = built.posts()
    jwt = bearer(post)
    assert jwt is not None
    segments = jwt.split(".")
    assert len(segments) == 3
    for segment in segments:
        assert SEGMENT.fullmatch(segment), "unpadded base64url"
    header, body, signature, signed = jwt_parts(jwt)
    assert list(header.items()) == [("alg", "RS256"), ("typ", "JWT")]
    assert list(body.items()) == [("iat", 1_799_999_940), ("exp", 1_800_000_540), ("iss", APP_ID)]
    assert type(body["iss"]) is int
    assert verify_jwt(jwt) == body
    public = rsa_key().public_key()
    pss = padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.MAX_LENGTH)
    with pytest.raises(InvalidSignature):
        public.verify(signature, signed, pss, hashes.SHA256())
    with pytest.raises(InvalidSignature):
        public.verify(signature, signed, padding.PKCS1v15(), hashes.SHA1())


def test_two_times_two_jwts() -> None:
    built = app_rig([])
    key = load_key(built.source)
    first = sign_jwt(key, NOW, APP_ID)
    second = sign_jwt(key, NOW + 1, APP_ID)
    assert repr(first) == repr(second)  # both redacted
    assert first.reveal() != second.reveal()
    verify_jwt(first.reveal())
    verify_jwt(second.reveal())


async def test_two_mints_two_jwts() -> None:
    clock = Clock()
    built = app_rig(
        [minted(expires_at=iso(NOW + 3600)), minted(expires_at=iso(NOW + 7200))], clock=clock
    )
    provider = built.provider()
    await provider.credential()
    clock.now += 3300
    await provider.credential()
    jwts = [bearer(hop) for hop in built.posts()]
    assert len(jwts) == 2
    assert jwts[0] != jwts[1]
