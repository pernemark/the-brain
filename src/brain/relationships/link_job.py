"""The ``link_relationships`` pipeline job: explicit references become relationships, and keys are
resolved to assets across sources (M09-8, D10).

Level-triggered and idempotent. Every pending current fetched revision of a live asset of the job's
source is parsed and recorded by one ``store.record``, in one transaction with its parse record,
which replaces the asset's earlier parse records; then the relationships the run concerns are
resolved. A refused file is a record, not a failure. A revision with a blob that is needed and
cannot be read is set aside (M09-14): nothing is written for it, so it stays pending, and the run
goes on and completes. A store that cannot be reached or a database error fails the job, which is
retried. The job enqueues nothing, and nothing it writes is shown without the permission decision
of ``traversal.related``.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from uuid import UUID

from brain.core.engine_env import Env
from brain.core.job_types import Job
from brain.core.pipeline_trigger import trigger_payload
from brain.extraction import extract_job
from brain.relationships import link_calc, link_parse, link_resolve, link_store, store
from brain.relationships.claims import RevisionRef

JOB_KIND = "link_relationships"
JOB_AFTER = extract_job.JOB_KIND
METHOD_VERSION = 4  # 4: unquoted links and numeric character references (M12-67)
PAGE = 500

_log = logging.getLogger(__name__)


async def _link_revision(
    env: Env,
    conn: link_store.AConn,
    pending: link_store.Pending,
    project_keys: frozenset[str],
    keys_digest: str,
) -> None:
    found = await link_parse.parse_revision(env, conn, pending, project_keys)
    ref = RevisionRef(pending.asset_id, pending.revision_id)
    # Together: the evidence and the parse record must never disagree. The asset lock of
    # ``store.record`` is held until both are written.
    async with conn.transaction():
        done = await store.record(conn, ref, link_calc.LINK_METHODS, found.claims)
        if done.status != "stale":  # else the new revision is parsed by the next run
            await link_store.put_link(
                conn,
                pending,
                extraction_id=found.extraction_id,
                keys_digest=keys_digest,
                method_version=METHOD_VERSION,
                file_parser=found.file_parser,
                refused=found.refused,
                truncated=found.truncated,
            )


async def _link_source(env: Env, source_id: UUID) -> None:
    async with env.connect() as conn:
        if not await link_store.source_enabled(conn, source_id):
            return
        project_keys, keys_digest = await link_store.tracker_keys(conn)
        after: UUID | None = None
        while page := await link_store.pending_page(
            conn,
            source_id,
            after,
            keys_digest=keys_digest,
            method_version=METHOD_VERSION,
            limit=PAGE,
        ):
            for pending in page:
                try:
                    await _link_revision(env, conn, pending, project_keys, keys_digest)
                except link_parse.SetAsideError as aside:
                    fields = {
                        "source_id": str(source_id),
                        "revision_id": str(pending.revision_id),
                        "reason": aside.reason,
                    }
                    _log.warning("link_parse_set_aside", extra={"fields": fields})
            after = page[-1].revision_id
        await link_resolve.resolve_source(conn, source_id)


def build_handler(env: Env) -> Callable[[Job], Awaitable[None]]:
    """The handler of ``link_relationships`` jobs."""

    async def handle(job: Job) -> None:
        await _link_source(env, trigger_payload(job).source_id)

    return handle
