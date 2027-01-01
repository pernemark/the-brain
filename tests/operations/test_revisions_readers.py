"""The table of every module whose statements name ``asset_revisions`` (M12-111 decision 1): why
each gives no text of a ``removed`` revision. A module that is added fails here until its statement
is looked at. Synthetic data only."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "brain"

FETCHED = "reads content only of a row that is `fetched`"
STATE = "takes ids or states, never content"
CURRENT = "the current revision, which is never removed"
REMOVAL = "the removal, the purge of blobs or the rights: a removed row is no reference"

# a `removed` row counts as not `fetched`, so the asset's old title and link are let go
NOT_FETCHED = "asks only whether a row is `fetched`; takes no content"
# the observation leaves a `removed` row as it is (`revisions.record`), also if it becomes current
FAILURE = "reads the id and status of the row of a failed observation; takes no content"
# a `removed` current revision is an item without text; title and link are the asset's own
NAME = "takes the source revision and status of the current row, never content or its link"

READERS = {
    "core/catalog/asset_row.py": NOT_FETCHED,
    "core/catalog/evidence.py": FETCHED,
    "core/catalog/failures.py": FAILURE,
    "core/catalog/held_content.py": FETCHED,
    "core/catalog/known.py": "leaves out `removed`, so that the item is fetched again",
    "core/catalog/links.py": "writes a link of no `removed` row",
    "core/catalog/lost_content.py": FETCHED,
    "core/catalog/purge.py": STATE,
    "core/catalog/replays.py": "compares a replayed change with the current row; gives no text",
    "core/catalog/revision_removal.py": REMOVAL,
    "core/catalog/revisions.py": "`record` and `is_fetched`: see the module",
    "core/catalog/shown_names.py": NAME,
    "core/catalog/snapshot.py": STATE,
    "core/catalog/stall_list.py": FETCHED,
    "core/content_ledger.py": REMOVAL,
    "core/content_purge.py": REMOVAL,
    "extraction/extraction_purge.py": REMOVAL,
    "extraction/extraction_stalls.py": FETCHED,
    "extraction/extraction_store.py": FETCHED,
    "extraction/parts_store.py": FETCHED,
    "extraction/records.py": FETCHED,
    "operations/database_grants_tables_policy.py": REMOVAL,
    "operations/gap_reads.py": FETCHED,
    "permissions/hidden_assets.py": FETCHED,
    "permissions/hit_verification.py": FETCHED,
    "permissions/revision_facts.py": FETCHED,
    "permissions/set_visibility.py": FETCHED,
    "relationships/inference_store.py": "evidence of a removed revision is deleted; else fetched",
    "relationships/link_resolve.py": FETCHED,
    "relationships/link_store.py": FETCHED,
    "relationships/store_reads.py": FETCHED,
    "relationships/store_rows.py": STATE,
    "search/code_manifest.py": FETCHED,
    "search/index_ledger.py": FETCHED,
}


def naming_the_table() -> set[str]:
    """The modules with a text, not a docstring, that names the table."""
    found = set()
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        documented = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
        if any(
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in documented
            and "asset_revisions" in node.value
            for node in ast.walk(tree)
        ):
            found.add(path.relative_to(SRC).as_posix())
    return found


def test_every_reader_of_the_revisions_is_in_the_table() -> None:
    assert naming_the_table() == set(READERS)
