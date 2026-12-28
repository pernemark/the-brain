"""What a bearer token of a secret file must look like, and its digest: the rules that the
operator's token (``brain.core.operator_token``) and the callers' (``brain.core.caller_tokens``)
share.

A usable token is 32 to 4 096 characters in the form of a bearer token. It is never normalised:
case, spaces and Unicode forms count.
"""

from __future__ import annotations

import hashlib
import re
from datetime import timedelta
from typing import Final

from brain.core.identity import MAX_CREDENTIAL_LENGTH

MIN_TOKEN_LENGTH: Final = 32
# Short: it bounds any caller object that is kept by mistake. A caller is made per request.
CALLER_LIFETIME: Final = timedelta(seconds=60)

_BEARER_FORM = re.compile(r"[A-Za-z0-9._~+/-]+=*")


def digest(token: str) -> bytes:
    """The SHA-256 of ``token``."""
    # `surrogatepass`: a lone surrogate has a digest like any other text, so it is compared too.
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).digest()


def usable(token: str) -> bool:
    return (
        MIN_TOKEN_LENGTH <= len(token) <= MAX_CREDENTIAL_LENGTH
        and _BEARER_FORM.fullmatch(token) is not None
    )
