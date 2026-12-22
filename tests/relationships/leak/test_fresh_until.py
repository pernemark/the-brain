"""M09-11 criterion 7 (decision 5): ``fresh_until`` is a lower bound, never an observable.

It is never later than the exact D-j minimum over the shown assets (root, nodes and evidence
assets), computed here from the permission evidence times; it equals that minimum when the walk
fits one ``verify_hits`` batch and no hidden edge brings a visible asset into it; it is ``None``
for ``EMPTY``. SYNTHETIC graphs.
"""

from __future__ import annotations

import ast
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import brain.relationships
from brain.relationships.related_types import EMPTY, Related
from tests.relationships.leak.cases import EVIDENCE_ROLES, build_case
from tests.relationships.leak.graph_corpus import OTHERS, WINDOW, Graph, link, url
from tests.relationships.support import AConn, new_enabled_source

PACKAGE = Path(brain.relationships.__file__).parent


async def exact_minimum(conn: AConn, result: Related) -> datetime:
    shown = {node.id for node in result.nodes}
    shown |= {row.asset.id for edge in result.edges for row in edge.evidence}
    cursor = await conn.execute(
        "SELECT min(e.read_at) FROM assets a JOIN permission_evidence e "
        "ON e.id = a.current_evidence_id WHERE a.id = ANY(%s)",
        (list(shown),),
    )
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] is not None
    earliest: datetime = row[0]
    return earliest + timedelta(seconds=WINDOW)


@pytest.mark.anyio
@pytest.mark.parametrize("role", EVIDENCE_ROLES)
async def test_never_later_than_the_minimum_over_shown_assets(aconn: AConn, role: str) -> None:
    case = await build_case(aconn, role, "revoked", 2)
    whole = await case.graph.call(case.root.asset_id)
    assert whole.fresh_until == await exact_minimum(aconn, whole)  # one batch, nothing hidden
    await case.switch_on()
    hidden = await case.graph.call(case.root.asset_id)
    assert hidden.fresh_until is not None
    assert hidden.fresh_until <= await exact_minimum(aconn, hidden)


@pytest.mark.anyio
async def test_a_visible_asset_brought_in_by_a_hidden_edge_only_lowers_it(aconn: AConn) -> None:
    """V is visible and verified in the batch, though only a hidden edge reaches it: its older
    evidence may lower the bound, never raise it (D-j, accepted in the M09-10 review)."""
    graph = Graph(aconn)
    graph.sources = [await new_enabled_source(aconn)]
    source = graph.sources[0]
    v = await graph.doc(source, "v", hidden_hop=1)  # the earliest read of the graph
    root, a = await graph.doc(source, "root"), await graph.doc(source, "a")
    h = await graph.doc(source, "h", hidden_hop=1, grant=[OTHERS])
    graph.say(root, link(root, url("a"), a))
    graph.say(h, link(root, url("v"), v))
    await graph.flush()
    result = await graph.call(root.asset_id, depth=1)
    assert [node.id for node in result.nodes] == [root.asset_id, a.asset_id]
    assert result.fresh_until is not None
    assert result.fresh_until < await exact_minimum(aconn, result)


def test_none_for_empty() -> None:
    assert EMPTY.fresh_until is None
    assert repr(EMPTY) == "<Related>"


def test_fresh_until_is_named_only_where_it_is_made() -> None:
    word = re.compile(r"\bfresh_until\b")
    naming = sorted(p.name for p in PACKAGE.glob("*.py") if word.search(p.read_text()))
    assert naming == ["related_types.py", "traversal.py"]
    for path in PACKAGE.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "__repr__":
                assert not word.search(ast.unparse(node)), path.name
            if isinstance(node, ast.Call):
                func = ast.unparse(node.func)
                if re.search(r"\b(log|logger|logging|warn|print)\b", func):
                    assert not word.search(ast.unparse(node)), path.name
        assert "logging" not in {
            a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
        }
