"""The GitHub App JWT's encoding (``docs/work/M05-5.md`` decision 4). Pure: no I/O, no key.

- header exactly ``{"alg":"RS256","typ":"JWT"}``;
- claims exactly ``{"iat":<now-60>,"exp":<now+540>,"iss":<app_id>}``, where ``now`` is the clock
  floored to a whole second and ``iss`` the App ID as a JSON integer (the back-dating covers clock
  drift; GitHub refuses an ``exp`` more than 10 minutes ahead);
- compact JSON (``separators=(",", ":")``, that key order), unpadded base64url.

``app_jwt`` signs :func:`signing_input` (RSASSA-PKCS1-v1_5, SHA-256) and :func:`assemble` joins the
signature on. Nothing here sees a key or keeps a JWT.
"""

from __future__ import annotations

import base64
import json

HEADER: dict[str, object] = {"alg": "RS256", "typ": "JWT"}
BACKDATE_SECONDS = 60
EXPIRES_AFTER_SECONDS = 540


def b64url(data: bytes) -> str:
    """``data`` in base64url without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _segment(value: dict[str, object]) -> str:
    return b64url(json.dumps(value, separators=(",", ":")).encode("ascii"))


def claims(now: float, app_id: int) -> dict[str, object]:
    """The claims for a JWT signed at ``now`` (seconds since the epoch) for ``app_id``."""
    second = int(now // 1)
    return {"iat": second - BACKDATE_SECONDS, "exp": second + EXPIRES_AFTER_SECONDS, "iss": app_id}


def signing_input(now: float, app_id: int) -> bytes:
    """``<header>.<claims>``, the bytes the signature covers."""
    return f"{_segment(HEADER)}.{_segment(claims(now, app_id))}".encode("ascii")


def assemble(signed: bytes, signature: bytes) -> str:
    """The compact JWT: the signing input, a dot and the signature."""
    return f"{signed.decode('ascii')}.{b64url(signature)}"
