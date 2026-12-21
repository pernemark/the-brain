"""The raw counts stay unreachable outside the allowed packages (amendment M03-4 prep 4).

The rule itself is ``check_coverage_counts`` of ``tests/test_architecture.py`` (lane ``core``),
imported, never copied. No service is needed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.permissions import views
from tests.test_architecture import SRC_ROOT, build_tree, check_coverage_counts

CALLER_PACKAGES = (
    "api",
    "search",
    "extraction",
    "connectors",
    "operations",
    "mcp",
    "relationships",
)

FLAGGED = {
    "import of the operator module": "from brain.core.coverage import counts\n",
    "module from the core package": "from brain.core import coverage\n",
    "core as a package": "import brain.core\n",
    "the operator view": 'Q = "SELECT total FROM coverage_counts WHERE source_id = %s"\n',
    "the state table": 'Q = "SELECT state FROM coverage_items WHERE asset_id = %s"\n',
    "dynamic import": (
        "import importlib\n\ndef load(name):\n    return importlib.import_module(name)\n"
    ),
}

ALLOWED = {
    "the module": (
        "from brain.permissions import views\n\n"
        "async def counts(conn, s, sc, src, f):\n"
        "    return await views.visible_counts(conn, s, sc, src, freshness=f)\n"
    ),
    "the names": "from brain.permissions.views import VisibleCounts, visible_counts\n",
}


@pytest.mark.parametrize("package", CALLER_PACKAGES)
@pytest.mark.parametrize("case", sorted(FLAGGED))
def test_every_way_to_the_raw_counts_is_flagged(tmp_path: Path, package: str, case: str) -> None:
    root = build_tree(
        tmp_path, {f"{package}/__init__.py": "", f"{package}/reader.py": FLAGGED[case]}
    )
    found = check_coverage_counts(root)
    assert found, case
    assert {v.path for v in found} == {f"brain/{package}/reader.py"}


@pytest.mark.parametrize("package", CALLER_PACKAGES)
@pytest.mark.parametrize("case", sorted(ALLOWED))
def test_the_filtered_counts_are_reachable(tmp_path: Path, package: str, case: str) -> None:
    root = build_tree(
        tmp_path, {f"{package}/__init__.py": "", f"{package}/reader.py": ALLOWED[case]}
    )
    assert check_coverage_counts(root) == []


def test_the_real_tree_has_no_violation() -> None:
    assert check_coverage_counts(SRC_ROOT) == []


def test_views_reads_neither_the_operator_view_nor_the_operator_module() -> None:
    source = (SRC_ROOT / "permissions" / "views.py").read_text(encoding="utf-8")
    assert "coverage_counts" not in source
    assert "brain.core.coverage" not in source


def test_no_public_name_of_views_mentions_coverage() -> None:
    public = [name for name in vars(views) if not name.startswith("_")]
    assert {"visible_counts", "VisibleCounts", "visible_assets", "get_asset"} <= set(public)
    assert not [name for name in public if "coverage" in name.lower()]
