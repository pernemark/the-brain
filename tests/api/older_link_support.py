"""What the answer to an older revision says of a place (M10-18 criteria 1 and 2). Synthetic only.

Over the rig of an engine test and the two readers of ``tests/mcp/older_support.py``, so every
answer is the one of the route and of the tool ``read`` in both protocol modes, byte for byte.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from brain.api.citation_policy import captured_text
from tests.mcp.older_support import AFTER, BEFORE, Readers, extract


async def told_of_now(
    seen: Readers, ext: str, older: str, *, text: str, link: str, former: Sequence[str]
) -> None:
    """Both readers get ``text`` for the revision ``older``, cited with ``link``. All else is what
    the catalog says of the item now and of that revision. No name of ``former`` is in an answer.

    The scene is worth nothing unless the catalog still has the link of before with that revision,
    so that is looked at first.
    """
    await extract(seen.rig)
    asset, source, path, title, revision, captured, stored, current = await seen.rig.one(
        "SELECT a.id, a.source_id, a.path, a.title, r.id, r.fetched_at, r.canonical_url, "
        "a.current_revision_id FROM assets a JOIN asset_revisions r ON r.asset_id = a.id "
        "WHERE a.source_id = %s AND a.external_id = %s AND r.source_revision = %s",
        seen.rig.source_id,
        ext,
        older,
    )
    assert revision != current
    assert stored != link
    assert all(name in stored for name in former)
    for who in (AFTER, BEFORE):
        body = await seen.body(who, ext, older)
        for name in former:
            assert name.encode() not in body, f"the answer to {who} names a former place"
        found = json.loads(body)
        assert (found["status"], found["next"], found["missing"]) == ("ok", None, [])
        (result,) = found["results"]
        assert text in result["content"]
        assert result == {
            "asset": str(asset),
            "source": str(source),
            "path": path,
            "title": title,
            "citation": {
                "link": link,
                "revision": older,
                "revision_id": str(revision),
                "captured_at": captured_text(captured),
                "anchor": None,
            },
            "warnings": ["stale"],
            "content": result["content"],
        }
        now = await seen.body(who, ext)
        assert not any(name.encode() in now for name in former)
        assert json.loads(now)["results"][0]["path"] == path
