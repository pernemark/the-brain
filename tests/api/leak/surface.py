"""How the suite asks: a run, a question and the whole answer. The routes are one
:class:`Surface`; the MCP server (M10-8) is another, over the same world and the same oracle.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Literal, Protocol
from uuid import UUID

from brain.core.principals import SubjectKind
from tests.api.read_support import Reads

Operation = Literal["search", "related", "read"]
# The request id is fixed by ``Reads``; the ASGI transport sends no ``Date``. Both may differ.
_FREE = (b"x-request-id", b"date")


@dataclass(frozen=True)
class Run:
    """Who asks, and for which sources: ``None`` names none, so all of the entitlement."""

    who: str
    sources: str | None = None
    kind: SubjectKind = "user"
    # Sent in place of a valid credential.
    credential: str | None = None

    def over(self, *sources: UUID) -> Run:
        return replace(self, sources=",".join(map(str, sources)))


@dataclass(frozen=True)
class Question:
    operation: Operation
    item: UUID | str | None = None
    params: tuple[tuple[str, str], ...] = ()


def search(query: str, **params: str) -> Question:
    return Question("search", None, (("query", query), *params.items()))


def related(item: UUID | str, **params: str) -> Question:
    return Question("related", item, tuple(params.items()))


def read(item: UUID | str, **params: str) -> Question:
    return Question("read", item, tuple(params.items()))


@dataclass(frozen=True)
class Answer:
    """Everything a client gets, but for the request id and the date."""

    status: int
    headers: tuple[tuple[bytes, bytes], ...]
    body: bytes = field(repr=False)

    @property
    def text(self) -> str:
        return self.body.decode() + repr(self.headers)


def token_of(reads: Reads, run: Run) -> str:
    """The caller's one token, for as long as the process of ``reads`` is served: a real client
    sends the same one until it expires, so what a process kept by it would be given again.

    It is kept with the process, by all that it states: the kind and the name. The groups of a user
    are not in it: they come from the mapping, and a change of them is seen with the same token."""
    if run.credential:
        return run.credential
    issued: dict[tuple[SubjectKind, str], str] = vars(reads).setdefault("issued", {})
    caller = run.kind, run.who
    if caller not in issued:
        issued[caller] = reads.token(*caller)
    return issued[caller]


class Surface(Protocol):
    async def ask(self, run: Run, question: Question) -> Answer: ...


class HttpSurface:
    """The routes of ``create_app``."""

    def __init__(self, reads: Reads) -> None:
        self.reads = reads

    async def ask(self, run: Run, question: Question) -> Answer:
        path = f"/{question.operation}"
        if question.item is not None:
            path += f"/{question.item}"
        token = token_of(self.reads, run)
        response = await self.reads.get(
            path, token, sources=run.sources, params=dict(question.params)
        )
        headers = tuple(pair for pair in response.headers.raw if pair[0].lower() not in _FREE)
        return Answer(response.status_code, headers, response.content)
