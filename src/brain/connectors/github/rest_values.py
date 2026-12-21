"""What ``GitHubClient.get_object`` returns (``docs/work/M05-2.md`` decision 9).

:class:`ApiObject` is the decoded body of a 200 and the response's ETag (None when absent or not
of the form ``(W/)?"[!#-~]{1,200}"``). :class:`NotModified` answers a 304 to a request that sent
an ETag; it carries no data. Neither ``repr`` shows a payload value or an ETag.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TypeGuard

_ETAG = re.compile(r'(?:W/)?"[!#-~]{1,200}"')


def etag_ok(value: object) -> TypeGuard[str]:
    """``value`` is exactly a ``str`` of the ETag form above."""
    return type(value) is str and _ETAG.fullmatch(value) is not None


@dataclass(frozen=True, repr=False)
class ApiObject:
    """The decoded JSON body of one object and its ETag."""

    data: object
    etag: str | None

    def __repr__(self) -> str:
        return "<ApiObject>"

    def __str__(self) -> str:
        return self.__repr__()


@dataclass(frozen=True, repr=False)
class NotModified:
    """The object is unchanged since the ETag sent. It carries no data, and it never renews the
    freshness of permission evidence (M05-3 re-reads evidence in full)."""

    def __repr__(self) -> str:
        return "<NotModified>"

    def __str__(self) -> str:
        return self.__repr__()
