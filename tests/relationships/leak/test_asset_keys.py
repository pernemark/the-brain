"""M09-11 criterion 9 (carry-over (c), decision 6): ``asset:`` keys round-trip, and only the
canonical spelling ``"asset:" + str(UUID)`` naming exactly the verified object is shown.

Claims are written with ``store.record``; SYNTHETIC assets.
"""

from __future__ import annotations

from uuid import UUID

import pytest

from brain.core.principals import Subject
from tests.relationships.leak.graph_corpus import (
    OLGA,
    OTHERS,
    SAM,
    Graph,
    full_text,
    id_forms,
    link,
)
from tests.relationships.support import AConn, Doc, new_enabled_source

pytestmark = pytest.mark.anyio


def spellings(obj: UUID, other: UUID) -> dict[str, str]:
    """Every non-canonical way to name ``obj`` (and one naming another visible asset)."""
    return {
        "upper": f"asset:{str(obj).upper()}",
        "braces": f"asset:{{{obj}}}",
        "urn": f"asset:urn:uuid:{obj}",
        "hex": f"asset:{obj.hex}",
        "trailing-space": f"asset:{obj} ",
        "another-asset": f"asset:{other}",
    }


async def world(conn: AConn) -> tuple[Graph, Doc, Doc, Doc, Doc]:
    graph = Graph(conn)
    graph.sources = [await new_enabled_source(conn)]
    source = graph.sources[0]
    subject, obj, other = [await graph.doc(source, n) for n in ("subject", "object", "other")]
    hidden = await graph.doc(source, "hidden", hidden_hop=1, grant=[OTHERS])
    graph.say(subject, link(subject, f"asset:{obj.asset_id}", obj))
    for n, key in enumerate(spellings(obj.asset_id, other.asset_id).values()):
        graph.say(subject, link(subject, key, obj, n=n + 2))
    graph.say(subject, link(subject, f"asset:{hidden.asset_id}", hidden, n=20))
    await graph.flush()
    return graph, subject, obj, other, hidden


@pytest.mark.parametrize("who", ["sam", "olga"])
async def test_only_the_canonical_key_is_shown(aconn: AConn, who: str) -> None:
    graph, subject, obj, _, hidden = await world(aconn)
    viewer: Subject = SAM if who == "sam" else OLGA
    scope = graph.scope(subject=viewer)
    for root in (subject, obj):  # outgoing from the subject, incoming at the object
        result = await graph.call(root.asset_id, subject=viewer, scope=scope, depth=1)
        canonical = [e for e in result.edges if e.object_asset_id == obj.asset_id]
        (edge,) = canonical
        assert edge.object_key == f"asset:{edge.object_asset_id}" == f"asset:{obj.asset_id}"
        assert edge.subject_asset_id == subject.asset_id
        expected = {f"asset:{obj.asset_id}"}
        if root is subject and who == "olga":
            expected.add(f"asset:{hidden.asset_id}")
        assert {e.object_key for e in result.edges} == expected


async def test_the_spellings_are_dropped_even_for_olga(aconn: AConn) -> None:
    graph, subject, obj, other, hidden = await world(aconn)
    scope = graph.scope(subject=OLGA)
    result = await graph.call(subject.asset_id, subject=OLGA, scope=scope, depth=1)
    shown = sorted(e.object_key for e in result.edges)
    assert shown == sorted([f"asset:{obj.asset_id}", f"asset:{hidden.asset_id}"])
    assert not set(shown) & set(spellings(obj.asset_id, other.asset_id).values())


async def test_a_hidden_object_id_appears_in_no_form(aconn: AConn) -> None:
    graph, subject, obj, _, hidden = await world(aconn)
    result = await graph.call(subject.asset_id, depth=1)
    assert [e.object_key for e in result.edges] == [f"asset:{obj.asset_id}"]
    text = full_text(result)
    assert [form for form in id_forms(hidden.asset_id) if form in text] == []
