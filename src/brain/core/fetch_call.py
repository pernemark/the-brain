"""The arguments of one ``Fetcher.request`` call, checked by exact type (``docs/work/M04-1.md`` 1).

A value outside the rules is a connector bug: :class:`InvalidValue` with fixed text naming the
argument, never its value. The policy checks of the values (URL, headers, credential origin) come
after, in ``brain.core.fetch_client``, as :class:`FetchRefused`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from brain.core.connector_errors import FetchRefused, InvalidValue
from brain.core.exact_types import is_exactly
from brain.core.fetch_settings import FetchPolicy
from brain.core.fetch_values import MAX_REQUEST_BODY, Credential
from brain.core.media_types import is_media_type

METHODS = ("GET", "HEAD", "POST")
_RANGE = re.compile(r"[!#$%&'*+.^_`|~0-9a-z-]+/(?:\*|[!#$%&'*+.^_`|~0-9a-z-]+)")

Headers = tuple[tuple[str, str], ...]


@dataclass(frozen=True, repr=False)
class Call:
    method: str
    url: object
    headers: Headers
    body: bytes
    credential: Credential | None
    accept: tuple[str, ...] | None
    max_bytes: int
    timeout: float
    max_redirects: int

    def __repr__(self) -> str:
        return f"<Call {self.method}>"


def check_method(method: object) -> str:
    if type(method) is not str:
        raise InvalidValue("method must be a str")
    if method not in METHODS:
        raise FetchRefused("method")
    return method


def check_headers(headers: object) -> Headers:
    if headers is None:
        return ()
    if is_exactly(headers, dict):
        assert isinstance(headers, dict)  # for the type checker: exact already
        pairs: list[object] = list(headers.items())
    elif is_exactly(headers, tuple):
        assert isinstance(headers, tuple)  # for the type checker: exact already
        pairs = list(headers)
    else:
        raise InvalidValue("headers must be a dict or a tuple of pairs")
    checked: list[tuple[str, str]] = []
    for pair in pairs:
        if (
            not is_exactly(pair, tuple)
            or not isinstance(pair, tuple)
            or len(pair) != 2
            or type(pair[0]) is not str
            or type(pair[1]) is not str
        ):
            raise InvalidValue("headers must be pairs of str")
        checked.append((pair[0], pair[1]))
    return tuple(checked)


def check_accept(accept: object) -> tuple[str, ...] | None:
    if accept is None:
        return None
    if not is_exactly(accept, tuple) or not isinstance(accept, tuple) or not accept:
        raise InvalidValue("accept must be a non-empty tuple of media ranges")
    for item in accept:
        if type(item) is not str or _RANGE.fullmatch(item) is None or item.startswith("*"):
            raise InvalidValue("accept must hold lower-case media ranges")
        if not item.endswith("/*") and not is_media_type(item):
            raise InvalidValue("accept must hold lower-case media ranges")
    return accept


def lower_int(value: object, upper: int, lowest: int, what: str) -> int:
    if value is None:
        return upper
    if type(value) is not int or not isinstance(value, int) or not lowest <= value <= upper:
        raise InvalidValue(f"{what} may only lower the source's limit")
    return value


def lower_timeout(value: object, upper: float) -> float:
    if value is None:
        return upper
    if not is_exactly(value, int, float) or not isinstance(value, int | float):
        raise InvalidValue("timeout may only lower the source's limit")
    if not 0 < value <= upper:
        raise InvalidValue("timeout may only lower the source's limit")
    return float(value)


def check_call(
    policy: FetchPolicy,
    method: object,
    url: object,
    *,
    headers: object,
    body: object,
    credential: object,
    accept: object,
    max_bytes: object,
    timeout: object,
    max_redirects: object,
) -> Call:
    checked_method = check_method(method)
    if body is not None:
        if type(body) is not bytes or checked_method != "POST":
            raise InvalidValue("body must be bytes, with POST only")
        if len(body) > MAX_REQUEST_BODY:
            raise InvalidValue("body is larger than MAX_REQUEST_BODY")
    if credential is not None and type(credential) is not Credential:
        raise InvalidValue("credential must be a Credential")
    assert credential is None or isinstance(credential, Credential)  # for the type checker
    return Call(
        method=checked_method,
        url=url,
        headers=check_headers(headers),
        body=body if type(body) is bytes else b"",
        credential=credential,
        accept=check_accept(accept),
        max_bytes=lower_int(max_bytes, policy.max_bytes, 1, "max_bytes"),
        timeout=lower_timeout(timeout, policy.total_timeout),
        max_redirects=lower_int(max_redirects, policy.max_redirects, 0, "max_redirects"),
    )
