"""The graph corpus of the ``related`` leak suite (M09-11): canaries, subjects, ``public_view`` and
the builder of one synthetic graph.

SYNTHETIC FIXTURES. Every source, asset, title, path, key, qualifier and principal here is made
up for these tests: ``docs/...`` paths, ``url:https://example.test/...`` keys, ``github:team/...``
groups, the user ``sam`` and the service ``indexer``. No real name, host or document.

Canaries (decision 3). Each hidden asset carries one canary in its title and another in its
path; each hidden relationship carries one in its ``object_key`` (an ``asset:`` key carries the
object's id instead) and each hidden evidence row one in its ``qualifier``. ``canary(role, n)``
makes them: at least 15 characters, at least three letters from ``g`` to ``z`` (so never inside a
UUID, a hex digest, a number, an ISO timestamp or a JSON literal), unique in the session, and
never inside another canary (a fixed-width number closed by a letter run). Anchors hold integers
only and are never canaries. Hidden ids are searched as ``str(UUID)``, its upper case and
``uuid.hex``.

M10-6 may import this module read-only and run the same graphs through the HTTP operation.
"""

from __future__ import annotations

import dataclasses
import itertools
import json
import string
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from brain.core.catalog import evidence
from brain.core.principals import Subject, parse_principal
from brain.extraction.anchors import LineAnchor
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope
from brain.relationships import store, traversal
from brain.relationships.claims import Claim
from brain.relationships.related_types import Related
from tests.relationships.support import AConn, Doc, new_revision, scalar

WINDOW = 86_400
FRESHNESS = Freshness(WINDOW)
READERS = "github:team/readers"
EDITORS = "github:team/editors"
OTHERS = "github:team/others"
LINK = frozenset({"link"})
EMBEDDING = frozenset({"embedding"})

# ``s`` of the work file. ``INDEXER`` is the service the platform-principal case names; ``OLGA``
# holds every group the corpus grants, so she sees each part that ``s`` may not.
SAM = Subject("user", "sam", [parse_principal(READERS), parse_principal(EDITORS)])
INDEXER = Subject("service", "indexer", [parse_principal(READERS), parse_principal(EDITORS)])
OLGA = Subject("user", "olga", [parse_principal(p) for p in (READERS, EDITORS, OTHERS)])
PLATFORM_PRINCIPALS = ("user:id/sam", "service:name/indexer")

# ---- canaries --------------------------------------------------------------------------------

_NUMBERS = itertools.count(1)
_ISSUED: list[str] = []
_OUTSIDE_HEX = frozenset(set(string.ascii_letters) - set("abcdefABCDEF"))


def canary(role: str, n: int) -> str:
    """The canary number ``n`` of ``role`` (``role`` is a word of letters)."""
    return f"RelLeakQZ-{role}-{n:06d}-QZend"


def new_canary(role: str) -> str:
    """A canary not issued before in this session."""
    made = canary(role, next(_NUMBERS))
    _ISSUED.append(made)
    return made


def issued() -> tuple[str, ...]:
    return tuple(_ISSUED)


def canary_problems(values: Sequence[str]) -> list[str]:
    """Every breach of the four rules of decision 3 among ``values``."""
    problems = []
    for value in values:
        if len(value) < 15:
            problems.append(f"short: {value}")
        if sum(char in _OUTSIDE_HEX for char in value) < 3:
            problems.append(f"too few letters outside hex: {value}")
    if len(set(values)) != len(values):
        problems.append("not unique")
    unique = sorted(set(values))
    for one in unique:
        problems.extend(
            f"{one} inside {other}" for other in unique if one != other and one in other
        )
    return problems


def id_forms(value: UUID) -> tuple[str, str, str]:
    return (str(value), str(value).upper(), value.hex)


# ---- outputs ---------------------------------------------------------------------------------


def public_view(result: Related) -> str:
    """Every field of ``result`` as JSON, except ``fresh_until`` (decision 5)."""
    fields = dataclasses.asdict(result)
    del fields["fresh_until"]
    return json.dumps(fields, default=str, sort_keys=True)


def full_text(result: Related) -> str:
    """Every field (``fresh_until`` included) and every ``repr`` reachable from ``result``."""
    reprs = [repr(result), *map(repr, result.nodes), *map(repr, result.conflicts)]
    for edge in result.edges:
        reprs += [repr(edge), *(repr(row) for row in edge.evidence)]
        reprs += [repr(row.asset) for row in edge.evidence]
    fields = json.dumps(dataclasses.asdict(result), default=str, sort_keys=True)
    return "\n".join([fields, *reprs])


def leaks(text: str, canaries: Iterable[str], ids: Iterable[UUID]) -> list[str]:
    """The canaries and id forms of ``ids`` that occur in ``text``."""
    found = [value for value in canaries if value in text]
    found += [form for value in ids for form in id_forms(value) if form in text]
    return found


# ---- the builder -----------------------------------------------------------------------------


def url(name: str) -> str:
    return f"url:https://example.test/{name}"


@dataclass
class Part:
    """The hidden part of one case, each value with the hop ctl1 shows it at."""

    canaries: list[tuple[str, int]] = field(default_factory=list)
    assets: list[tuple[UUID, int]] = field(default_factory=list)
    rels: list[tuple[UUID, int]] = field(default_factory=list)
    rows: list[tuple[UUID, int]] = field(default_factory=list)

    def all_canaries(self) -> list[str]:
        return [value for value, _ in self.canaries]

    def shown_by_control(self, depth: int) -> tuple[list[str], list[UUID]]:
        """What ctl1 must show: everything at a hop of at most ``depth``."""
        texts = [value for value, hop in self.canaries if hop <= depth]
        ids = [value for kind in (self.assets, self.rels, self.rows) for value, hop in kind]
        hops = [hop for kind in (self.assets, self.rels, self.rows) for _, hop in kind]
        return texts, [value for value, hop in zip(ids, hops, strict=True) if hop <= depth]


class Graph:
    """One synthetic graph on one autocommit connection, read with a fixed clock."""

    def __init__(self, conn: AConn) -> None:
        self.conn = conn
        self.now = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=1)
        self.part = Part()
        self.sources: list[UUID] = []
        self._ticks = 0
        self._claims: dict[tuple[Doc, frozenset[str]], list[Claim]] = {}

    def clock(self) -> datetime:
        return self.now

    def read_at(self) -> datetime:
        """A permission read time, later than every earlier one and fresh at ``now``."""
        self._ticks += 1
        return self.now - timedelta(seconds=900 - self._ticks)

    def stale_at(self) -> datetime:
        """A read time stale by one second at ``now``."""
        return self.now - timedelta(seconds=WINDOW + 1)

    async def doc(
        self,
        source: UUID,
        name: str,
        *,
        hidden_hop: int | None = None,
        grant: Sequence[str] | None = (READERS,),
    ) -> Doc:
        """An asset with a current ``fetched`` revision. A hidden one carries two canaries."""
        if hidden_hop is None:
            title, path = f"Synthetic {name}", f"docs/synthetic/{name}.md"
        else:
            title, path = new_canary("title"), f"docs/{new_canary('path')}.md"
            self.part.canaries += [(title, hidden_hop), (path[5:-3], hidden_hop)]
        asset_id = UUID(
            str(
                await scalar(
                    self.conn,
                    "INSERT INTO assets (source_id, external_id, path, title) "
                    "VALUES (%s, %s, %s, %s) RETURNING id",
                    (source, f"synthetic-{uuid4()}", path, title),
                )
            )
        )
        made = Doc(asset_id, await new_revision(self.conn, asset_id))
        if hidden_hop is not None:
            self.part.assets.append((asset_id, hidden_hop))
        if grant is not None:
            await evidence.record(self.conn, asset_id, "known", list(grant), self.read_at())
        return made

    def say(self, on: Doc, claim: Claim, methods: frozenset[str] = LINK) -> None:
        self._claims.setdefault((on, methods), []).append(claim)

    async def flush(self) -> None:
        """Write every claim said, one ``store.record`` per evidence asset and method set."""
        for (on, methods), claims in self._claims.items():
            recorded = await store.record(self.conn, on.ref, methods, claims)
            assert recorded.status == "written"
        self._claims.clear()

    async def rel(self, subject: Doc, key: str) -> UUID:
        return UUID(
            str(
                await scalar(
                    self.conn,
                    "SELECT id FROM relationships WHERE subject_asset_id = %s AND object_key = %s",
                    (subject.asset_id, key),
                )
            )
        )

    async def rows(self, rel: UUID, on: Doc | None = None) -> list[UUID]:
        on_id = None if on is None else on.asset_id
        cursor = await self.conn.execute(
            "SELECT id FROM relationship_evidence WHERE relationship_id = %s "
            "AND (%s::uuid IS NULL OR evidence_asset_id = %s) ORDER BY id",
            (rel, on_id, on_id),
        )
        return [UUID(str(row[0])) for row in await cursor.fetchall()]

    async def hidden_ids(self) -> list[UUID]:
        """Every hidden id, with every revision any hidden asset has now."""
        assets = [value for value, _ in self.part.assets]
        cursor = await self.conn.execute(
            "SELECT id FROM asset_revisions WHERE asset_id = ANY(%s)", (assets,)
        )
        revisions = [UUID(str(row[0])) for row in await cursor.fetchall()]
        others = [value for kind in (self.part.rels, self.part.rows) for value, _ in kind]
        return [*assets, *revisions, *others]

    def scope(self, *sources: UUID, subject: Subject = SAM) -> EffectiveScope:
        named = sources if len(sources) > 0 else self.sources
        return EffectiveScope(frozenset(named), subject.principals, False)

    async def call(
        self,
        root: UUID,
        *,
        subject: Subject = SAM,
        scope: EffectiveScope | None = None,
        conn: Any = None,
        cache: DecisionCache | None = None,
        depth: int = traversal.MAX_DEPTH,
        limit: int = 100,
        freshness: Freshness = FRESHNESS,
    ) -> Related:
        """``related`` with a new ``DecisionCache`` unless one is given.

        Every default is chosen with ``is None``: ``DecisionCache`` defines ``__len__``, so an
        empty shared cache is falsy and ``cache or ...`` would replace it with a new one.
        """
        return await traversal.related(
            self.conn if conn is None else conn,
            subject,
            self.scope(subject=subject) if scope is None else scope,
            root,
            predicates=None,
            depth=depth,
            limit=limit,
            freshness=freshness,
            cache=DecisionCache(max_seconds=3600) if cache is None else cache,
            clock=self.clock,
        )


def line(n: int) -> LineAnchor:
    return LineAnchor(n, n)


def link(
    subject: Doc,
    key: str,
    obj: Doc | None,
    *,
    qualifier: str | None = None,
    n: int = 1,
    predicate: str = "links_to",
    method: str = "link",
) -> Claim:
    """One synthetic claim (``score`` 0.5 for an inferred method)."""
    score = 0.5 if method in ("embedding", "co_reference") else None
    target = None if obj is None else obj.asset_id
    return Claim(subject.asset_id, predicate, key, target, line(n), method, qualifier, score)
