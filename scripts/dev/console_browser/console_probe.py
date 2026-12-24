"""Runs inside ``brain``, given to ``python -c``: who finds the synthetic issue
(``docs/work/M13-13.md`` decision 6). Arguments: the source's id, the word, the tracker's URL, its
group.

One process with one ``DecisionCache`` answers every question, so the question after the removal
meets the decisions of the one before it. Each line on standard input is a question; the answer is
one JSON line. The subjects: ``granted`` holds the tracker's group, ``other`` another group,
``signed_in`` is any signed-in user of the tracker."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.config import Settings
from brain.connectors.jira.instance import instance_key
from brain.connectors.jira.principal_policy import authenticated_principal, group_principal
from brain.core.db import connection_kwargs
from brain.core.principals import Subject
from brain.permissions import evaluator
from brain.permissions.decision_cache import CacheKey, key_for
from brain.permissions.scope_policy import EffectiveScope
from brain.search.document_search import search_documents
from brain.search.opensearch_client import OpenSearchClient

SOURCE, WORD, URL, GROUP = UUID(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
ISSUE = "20001"


class Probe:
    def __init__(self, settings: Settings, conn: Any, client: OpenSearchClient) -> None:
        self.settings, self.conn, self.client = settings, conn, client
        self.freshness = evaluator.freshness_from_settings(settings)
        self.cache = evaluator.cache_from_settings(settings)
        self.granted_key: CacheKey | None = None
        instance = instance_key(URL)
        principals = {
            "granted": group_principal(instance, GROUP),
            "other": group_principal(instance, "synthetic-others"),
            "signed_in": authenticated_principal(instance),
        }
        self.subjects = {
            name: Subject("user", f"synthetic-{name}", [principal])
            for name, principal in principals.items()
            if principal is not None
        }
        assert len(self.subjects) == 3

    def scope(self, subject: Subject) -> EffectiveScope:
        """The source is in the scope of every question, whatever its state."""
        return EffectiveScope(frozenset({SOURCE}), subject.principals, narrowed=False)

    async def answer(self) -> dict[str, Any]:
        """The searches come first, so nothing before them has asked anew."""
        warm = self.granted_key is not None and self._cached_visible(self.granted_key)
        found: dict[str, Any] = {}
        for name, subject in self.subjects.items():
            results = await search_documents(
                self.conn,
                subject,
                self.scope(subject),
                WORD,
                limit=10,
                freshness=self.freshness,
                client=self.client,
                alias=self.settings.search_index,
                embedder=None,
                cache=self.cache,
            )
            found[name] = [str(hit.asset.id) for hit in results.hits]
        rows = await self.conn.execute(
            "SELECT id, external_id, deleted_at IS NULL FROM assets WHERE source_id = %s", (SOURCE,)
        )
        assets = {external: (asset, live) for asset, external, live in await rows.fetchall()}
        ids = [asset for asset, _ in assets.values()]
        visible: dict[str, Any] = {}
        reason: dict[str, Any] = {}
        for name, subject in self.subjects.items():
            seen = await evaluator.visible(
                self.conn,
                subject,
                self.scope(subject),
                ids,
                freshness=self.freshness,
                cache=self.cache,
            )
            visible[name] = sorted(external for external, (a, _) in assets.items() if a in seen)
            if ISSUE in assets:
                decision = await evaluator.decide(
                    self.conn,
                    subject,
                    self.scope(subject),
                    assets[ISSUE][0],
                    freshness=self.freshness,
                    cache=self.cache,
                )
                reason[name] = decision.reason
        if self.granted_key is None and reason.get("granted") == "visible":
            await self._remember(assets[ISSUE][0])
        return {
            "found": found,
            "visible": visible,
            "reason": reason,
            "issue": str(assets[ISSUE][0]) if ISSUE in assets else None,
            "live_assets": sorted(external for external, (_, live) in assets.items() if live),
            "assets": sorted(assets),
            "index": await self.client.index_mapping(self.settings.search_index) is not None,
            "warm": warm,
        }

    async def _remember(self, issue: UUID) -> None:
        subject = self.subjects["granted"]
        (facts,) = await evaluator.facts_for(self.conn, [issue])
        self.granted_key = key_for(subject.principals, self.scope(subject), facts, self.freshness)

    def _cached_visible(self, key: CacheKey) -> bool:
        decision = self.cache.get(key, datetime.now(UTC))
        return decision is not None and decision.visible


async def main() -> None:
    settings = Settings()
    client = OpenSearchClient(settings)
    try:
        async with await psycopg.AsyncConnection.connect(
            **connection_kwargs(settings), autocommit=True
        ) as conn:
            probe = Probe(settings, conn, client)
            while await asyncio.to_thread(sys.stdin.readline):
                print(json.dumps(await probe.answer()), flush=True)
    finally:
        await client.aclose()


asyncio.run(main())
