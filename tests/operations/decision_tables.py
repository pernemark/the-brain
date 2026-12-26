"""Each table of the migrations: whether it holds what a person decided, so that nothing reads it
again from somewhere after the database went back (``docs/work/M12-84.md``, "What an older database
has lost" and criterion 6). It stands here and not in ``brain.operations``, whose modules may not
name most of these tables.

**A new migration with a table is red until the table is here.** Ask of it: when an older copy of
the database is put in place, does it bring back something that a person had changed since? Then
``decisions save`` has to hold it, and ``compare`` to name it.
"""

from __future__ import annotations

from typing import Final

SAVED: Final = {
    "sources": "settings, schedules, off, removed",
    "source_secret_bindings": "which credentials a connector may read",
    "collections": "retired",
    "service_identities": "on or off",
    "service_identity_principals": "by which principals it reads",
    "service_identity_sources": "over which sources it reads",
}
"""``decisions save`` reads these, and a person mends them."""

EMPTIED: Final = {"operator_requests": "confirmed, rejected or withdrawn; `sources-off` empties it"}

_CATALOG: Final = "the next sync and the reconcile bring it, by the settings of the source"
_DERIVED: Final = "made from the catalog and the content by the jobs"
_HARMLESS: Final = "says nothing about a source, a caller or an item"

NOT_DECIDED: Final = {
    **dict.fromkeys(("assets", "asset_revisions", "asset_changes"), _CATALOG),
    "permission_evidence": "the reconcile reads the rights again",
    **dict.fromkeys(("sync_checkpoints", "sync_runs"), _CATALOG),
    **dict.fromkeys(("coverage_items", "coverage_sources"), _CATALOG),
    "search_index_entries": "`rebuild_index`",
    **dict.fromkeys(("code_index_snapshots", "code_index_files"), "the next `code_index` job"),
    "content_objects": "`content_check`",
    **dict.fromkeys(("extractions", "revision_extractions", "extraction_parts"), _DERIVED),
    "extraction_stalls": _DERIVED,
    **dict.fromkeys(("relationships", "relationship_evidence", "relationship_vectors"), _DERIVED),
    **dict.fromkeys(("relationship_inferences", "relationship_links"), _DERIVED),
    "jobs": "a job of a source that is off does nothing, and the syncs run again",
    **dict.fromkeys(("job_costs", "purge_record", "brain_instance"), _HARMLESS),
    "schema_migrations": "`migrate upgrade`",
}
