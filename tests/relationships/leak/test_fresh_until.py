"""M09-11 criterion 7 (decision 5): ``fresh_until`` is a lower bound, never an observable.

It is never later than the exact D-j minimum over the shown assets (root, nodes and evidence
assets), computed here from the permission evidence times; it equals that minimum when the walk
fits one ``verify_hits`` batch and no hidden edge brings a visible asset into it; it is ``None``
for ``EMPTY``. SYNTHETIC graphs.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import brain.relationships
from brain.relationships.related_types import EMPTY, Related
from tests.relationships.leak import log_guard
from tests.relationships.leak.cases import EVIDENCE_ROLES, build_case
from tests.relationships.leak.graph_corpus import OTHERS, WINDOW, Graph, link, url
from tests.relationships.leak.log_guard import (
    LOGGERS,
    NAMERS,
    WALK_IMPORTERS,
    modules,
    refusals,
)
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
@pytest.mark.usefixtures("set_read_off")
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


@pytest.mark.anyio
@pytest.mark.usefixtures("set_read_on")
async def test_with_the_set_read_a_hidden_edge_leaves_it_at_the_minimum(aconn: AConn) -> None:
    """The set read leaves the hidden edge out before anything is verified, so V is not."""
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
    assert result.fresh_until == await exact_minimum(aconn, result)


def test_none_for_empty() -> None:
    assert EMPTY.fresh_until is None
    assert repr(EMPTY) == "<Related>"


def refused(package: Path) -> dict[str, set[str]]:
    found = {
        name: refusals(name, source, package.parent) for name, source in modules(package).items()
    }
    return {name: reasons for name, reasons in found.items() if reasons}


def test_fresh_until_is_named_only_where_it_is_made() -> None:
    assert modules(PACKAGE).keys() >= NAMERS | LOGGERS | WALK_IMPORTERS
    assert refused(PACKAGE) == {}


@pytest.mark.parametrize(
    ("name", "source", "refusal"),
    [
        ("traversal.py", "import logging", "logger"),
        ("store.py", "import logging as x", "logger"),
        ("store.py", "from logging import getLogger", "logger"),
        ("store.py", "from brain.core import log", "logger"),
        ("store.py", 'importlib.import_module("logging")', "logger"),
        ("link_job.py", "from brain.relationships.traversal import related", "walk"),
        ("link_job.py", "from brain.relationships import related_types", "walk"),
        ("link_job.py", "from .related_types import Related", "walk"),
        ("link_job.py", '_log.warning("x", extra={"fields": {"v": r.fresh_until}})', "logged"),
        ("link_job.py", "self._logger.info(r.fresh_until)", "logged"),
        ("link_job.py", "print(r.fresh_until)", "logged"),
        ("infer_job.py", "from brain.relationships import traversal", "walk"),
        ("infer_job.py", '_log.warning("x", extra={"fields": {"v": r.fresh_until}})', "logged"),
        ("embedding_inference.py", "import logging", "logger"),
    ],
)
def test_the_guard_refuses(name: str, source: str, refusal: str) -> None:
    assert refusal in refusals(name, source)


def test_three_modules_need_the_exception_for_constants(monkeypatch: pytest.MonkeyPatch) -> None:
    """M09-16 criterion 1: who imports a module with a logger, each to read constants only."""
    monkeypatch.setattr(log_guard, "_only_constants", lambda tree, bound: False)
    three = ("infer_job.py", "link_job.py", "link_parse.py")
    assert refused(PACKAGE) == {name: {"borrowed"} for name in three}


# M09-16: each addition to a real, accepted module, and the one refusal it gives.
JOB = "brain.relationships.link_job"
EXTRACT = "brain.extraction.extract_job"
BORROWED = [
    ("traversal.py", f"from {JOB} import _log"),
    ("traversal.py", f"from {EXTRACT} import _log as say"),
    ("traversal.py", f"from {JOB} import JOB_KIND"),
    ("traversal.py", "from .link_job import JOB_KIND"),
    ("traversal.py", "from brain.relationships import link_job"),
    ("traversal.py", "from brain.relationships import link_job as j\nj.handler(j.JOB_KIND)"),
    ("traversal.py", "from brain.core import worker"),
    ("traversal.py", "from brain.no_such_module import thing"),
    ("infer_job.py", "link_job._log.info(x)"),
    ("infer_job.py", "job = link_job"),
    ("infer_job.py", "link_job.JOB_KIND = x"),
    ("infer_job.py", "from brain.core import log"),
    ("link_parse.py", "extract_job.build_handler"),
    ("link_parse.py", "extract_job.LOG.info(x)"),
    ("link_parse.py", "extract_job.__LOGGER.info(x)"),
    # The module it comes from has no logger of its own.
    ("traversal.py", "from brain.relationships.store import logger"),
    ("traversal.py", "from brain.relationships.store import _LOG as say"),
    ("traversal.py", "store_reads._log.info(x)"),
    ("traversal.py", "from brain.relationships import link_parse\nlink_parse.extract_job._log"),
]
PACKAGES = [
    ("link_job.py", "from brain import relationships"),
    ("link_job.py", "from brain.relationships import *"),
    ("link_job.py", "from . import *"),
    ("link_job.py", "from brain import core"),
    ("link_job.py", "import brain.relationships.claims"),
    ("link_job.py", "import brain.relationships as r"),
    ("link_job.py", "import brain.core"),
    ("link_job.py", "import brain"),
    ("link_job.py", "from .. import relationships"),
    ("link_job.py", "from ... import brain"),
    ("link_job.py", "from brain.relationships.link_parse import *"),
]
DYNAMIC = [
    ("link_job.py", 'import_module(".traversal", "brain.relationships")'),
    ("link_job.py", "importlib.import_module(name)"),
    ("link_job.py", "__import__(name)"),
    ("link_job.py", "from importlib import import_module as load"),
    ("link_job.py", "import importlib.util as u"),
]


@pytest.mark.parametrize(
    ("name", "addition", "refusal"),
    [
        *((*case, "borrowed") for case in BORROWED),
        *((*case, "package") for case in PACKAGES),
        *((*case, "dynamic") for case in DYNAMIC),
        ("traversal.py", "_logger.handle(r.fresh_until)", "logged"),
    ],
)
def test_an_addition_gives_one_refusal(name: str, addition: str, refusal: str) -> None:
    source = (PACKAGE / name).read_text()
    assert refusals(name, source) == set()
    assert refusals(name, f"{source}\n{addition}\n") == {refusal}


@pytest.mark.parametrize(
    ("name", "addition"),
    [
        ("infer_job.py", "link_job.JOB_KIND"),
        ("link_job.py", "extract_job.JOB_KIND"),
        ("link_parse.py", "extract_job.EXTRACT_TIMEOUT"),
        ("co_reference.py", "math.log(x)"),
        ("traversal.py", "from .store_rows import AConn"),
    ],
)
def test_an_addition_is_accepted(name: str, addition: str) -> None:
    assert refusals(name, f"{(PACKAGE / name).read_text()}\n{addition}\n") == set()


def synthetic(tmp_path: Path, files: dict[str, str]) -> Path:
    """A copy of ``brain`` with these files added to, or appended to, its relationships package."""
    shutil.copytree(log_guard.BRAIN, tmp_path / "brain", ignore=shutil.ignore_patterns("*.pyc"))
    package = tmp_path / "brain" / "relationships"
    (package / "sub").mkdir()
    for name, source in files.items():
        with (package / name).open("a") as file:
            file.write(f"\n{source}\n")
    return package


@pytest.mark.parametrize("place", ["", "sub/"])
@pytest.mark.parametrize("file", ["traversal.py", "__init__.py"])
def test_a_subpackage_hides_nothing(tmp_path: Path, place: str, file: str) -> None:
    """M09-16 criterion 3: of the two modules of one file name, one has a logger."""
    files = {"sub/traversal.py": "", "sub/__init__.py": "", place + file: "import logging"}
    assert refused(synthetic(tmp_path, files)) == {place + file: {"logger"}}


def test_a_logger_is_found_in_the_source_of_a_subpackage(tmp_path: Path) -> None:
    files = {
        "sub/__init__.py": "import logging",
        "sub/quiet.py": "from ...core import log as x",
        "sub/plain.py": "",
        "claims.py": "from .sub import quiet\nquiet.run(x)",
        "errors.py": "from .sub.plain import run",
        "store.py": "from .sub import run",
    }
    assert refused(synthetic(tmp_path, files)) == {
        "sub/__init__.py": {"logger"},
        "sub/quiet.py": {"logger", "borrowed"},
        "claims.py": {"borrowed"},
        "store.py": {"borrowed"},
    }


@pytest.mark.parametrize(
    ("source", "refusal"),
    [
        ("from ..traversal import related", {"walk"}),
        ("from .. import related_types", {"walk"}),
        ("from ... import relationships", {"package"}),
        ("from ..link_job import JOB_KIND", {"borrowed"}),
        ("from ..claims import Claim", set()),
    ],
)
def test_a_relative_import_is_resolved_from_its_module(source: str, refusal: set[str]) -> None:
    assert refusals("sub/x.py", source) == refusal
