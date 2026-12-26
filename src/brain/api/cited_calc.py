"""What the catalog facts of a revision can show (pure, no I/O; ``docs/work/M10-3.md``).

Who may see the asset was decided by whoever read the facts (``brain.permissions``). This module
only says whether an answer can cite it and writes its envelope item, for ``related`` and
``search``.
"""

from __future__ import annotations

from brain.api.citation_policy import Citation, InvalidCitation, cite
from brain.api.envelope import CitedItem
from brain.extraction.anchors import Anchor
from brain.permissions.revision_facts import RevisionFacts


def citation(facts: RevisionFacts, anchor: Anchor | None) -> Citation | None:
    """The citation of the revision of ``facts``, or ``None`` when it has no usable link: that of
    an older revision is the asset's, never the one captured with it (``citation_policy``)."""
    return cite(
        revision_link=facts.revision_link,
        asset_link=facts.asset.canonical_url,
        source_revision=facts.source_revision,
        revision_id=facts.revision_id,
        captured_at=facts.captured_at,
        anchor=anchor,
        current=facts.revision_id == facts.asset.current_revision_id,
    )


def citable(facts: RevisionFacts) -> bool:
    """Whether an answer may show the asset of ``facts`` at that revision."""
    try:
        return citation(facts, None) is not None
    except InvalidCitation:
        return False


def item(
    facts: RevisionFacts, anchor: Anchor | None = None, content: str | None = None
) -> CitedItem:
    """The envelope item of one asset: without an anchor and content, the item of a node."""
    return CitedItem(
        asset=facts.asset,
        revision_id=facts.revision_id,
        source_revision=facts.source_revision,
        captured_at=facts.captured_at,
        revision_link=facts.revision_link,
        anchor=anchor,
        content=content,
        newer_at_source=facts.newer_at_source,
        inferred=False,
    )
