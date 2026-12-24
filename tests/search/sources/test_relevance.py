"""One question over five source types finds the evidence (``docs/work/M08-8.md`` criteria 1 to 5
and 8): each source synced through its real connector from its fake, extracted and indexed by the
worker's handlers, and asked through ``combined_search.search``. Synthetic data only.

**Relevant** is a floor for a small corpus, not the M11 measure: every essential item of a question
is among the first ten results, and a question's only essential item is the first.
"""

from __future__ import annotations

from collections import Counter

import pytest

from brain.extraction.anchor_calc import parse_anchor
from brain.extraction.anchors import PageAnchor, SectionAnchor, SheetAnchor, SlideAnchor
from tests.search.sources import corpus
from tests.search.sources.corpus import ITEMS
from tests.search.sources.questions import NOT_ALLOWED, QUESTIONS, WEB_QUESTION, Question
from tests.search.sources.world import World, is_code

pytestmark = pytest.mark.anyio

# The classes criterion 4 counts: what the source holds, and the anchors of a document.
KINDS = {"web": "web", "confluence": "wiki", "jira": "issue", "github": "issue", "files": "file"}
ANCHORS = {PageAnchor: "page", SlideAnchor: "slide", SheetAnchor: "sheet", SectionAnchor: "section"}


async def test_the_world_holds_every_item_live_extracted_and_indexed(
    sources_world: World,
) -> None:
    world = sources_world
    keys = await world.keys()
    assert sorted(keys.values()) == sorted(ITEMS)
    state = {
        row[0]: row[1:]
        for row in await world.rows(
            "SELECT a.id, a.deleted_at IS NULL, r.crawl_status, l.outcome, e.chunks "
            "FROM assets a "
            "JOIN asset_revisions r ON r.id = a.current_revision_id "
            "LEFT JOIN revision_extractions l ON l.revision_id = r.id "
            "LEFT JOIN search_index_entries e ON e.asset_id = a.id AND e.revision_id = r.id"
        )
    }
    wrong = {
        key: state.get(asset)
        for asset, key in keys.items()
        if state.get(asset) is None
        or state[asset][:3] != (True, "fetched", "extracted")
        or not state[asset][3]
    }
    assert not wrong
    total, without_vector = await world.chunks()
    assert total >= len(ITEMS)
    assert not without_vector
    assert not await world.rows("SELECT kind, state FROM jobs WHERE state <> 'succeeded'")
    code = await world.rows("SELECT asset_id FROM code_index_files")
    assert {key for key in ITEMS if is_code(key)} <= {keys[row[0]] for row in code}
    types = await world.rows("SELECT connector_type, count(*) FROM sources GROUP BY 1")
    assert dict(types) == Counter(corpus.TYPES.values())


async def _answers(world: World, question: Question, *, vectors: bool) -> list[str]:
    """The keys found for the question by the first asker, best first."""
    keys = await world.keys()
    found = await world.ask(question.text, vectors=vectors)
    return [keys.get(hit.facts.asset.id, hit.facts.asset.path) for hit in found.hits]


@pytest.mark.parametrize("vectors", [False, True], ids=["keywords", "vectors"])
async def test_every_essential_item_is_found(sources_world: World, vectors: bool) -> None:
    """Without an embedder this is the claim; with the stand-in, whose vectors have no meaning,
    the essential items are still among the first ten."""
    problems = []
    for question in QUESTIONS:
        found = await _answers(sources_world, question, vectors=vectors)
        wanted = [key for key, _ in question.essential]
        missing = [key for key in wanted if key not in found]
        if missing:
            problems.append(f"{question.key}: missing {missing}, found {found}")
        elif not vectors and len(wanted) == 1 and found[0] != wanted[0]:
            problems.append(f"{question.key}: {wanted[0]} is not first, found {found}")
    assert not problems, "\n".join(problems)


async def test_every_expected_hit_stands_at_its_anchor(sources_world: World) -> None:
    world = sources_world
    keys = await world.keys()
    checked: Counter[str] = Counter()
    for question in QUESTIONS:
        found = await world.ask(question.text)
        hits = {keys.get(hit.facts.asset.id): hit for hit in found.hits}
        for key, anchor in question.essential:
            hit = hits[key]
            assert await world.stands(hit, key, anchor), (question.key, key, hit.pieces)
            _, revision = await world.content(hit.facts.asset.id)
            ((link,),) = await world.rows(
                "SELECT canonical_url FROM assets WHERE id = %s", hit.facts.asset.id
            )
            assert (hit.facts.source_revision, hit.facts.asset.canonical_url) == (revision, link)
            assert link
            kind = "code" if is_code(key) else KINDS[corpus.source_type(key)]
            checked[kind] += 1
            if found_class := ANCHORS.get(type(parse_anchor(anchor))):
                checked[found_class] += 1
    wanted = ("web", "wiki", "issue", "file", "code", "page", "slide", "sheet", "section")
    assert not [name for name in wanted if not checked[name]], checked


async def test_questions_of_several_sources_get_items_of_both(sources_world: World) -> None:
    several = [q for q in QUESTIONS if len({corpus.source_type(key) for key, _ in q.essential}) > 1]
    assert len(several) >= 3
    keys = await sources_world.keys()
    for question in several:
        found = await sources_world.ask(question.text)
        wanted = {key for key, _ in question.essential}
        got = {keys.get(hit.facts.asset.id) for hit in found.hits} & wanted
        types = {corpus.source_type(key) for key in got if key is not None}
        assert types == {corpus.source_type(key) for key in wanted}, question.key


def _words(text: str) -> list[str]:
    return ["".join(c for c in word.lower() if c.isalnum()) for word in text.split()]


def _runs(text: str, length: int) -> set[tuple[str, ...]]:
    words = [word for word in _words(text) if word]
    return {tuple(words[i : i + length]) for i in range(len(words) - length + 1)}


def test_the_table_is_honest() -> None:
    """No question copies eight words in a row, each source type has two questions and two near
    misses that share a word with a question and answer none."""
    assert len(QUESTIONS) >= 12
    essential = {key for question in QUESTIONS for key, _ in question.essential}
    per_type: Counter[str] = Counter()
    for question in QUESTIONS:
        per_type.update({corpus.source_type(key) for key, _ in question.essential})
        for key, _ in question.essential:
            assert not _runs(question.text, 8) & _runs(ITEMS[key].text, 8), (question.key, key)
    types = set(corpus.TYPES.values())
    assert all(per_type[name] >= 2 for name in types), per_type
    asked = {word for question in QUESTIONS for word in _words(question.text)}
    near: Counter[str] = Counter()
    for key, item in ITEMS.items():
        if item.near:
            assert key not in essential, key
            assert asked & set(_words(item.text)), key
            near[corpus.source_type(key)] += 1
    assert all(near[name] >= 2 for name in types), near
    # Every source type has an item the first asker may not see, answering a question that is
    # asked (the web one through the service identities).
    hidden = {corpus.source_type(key) for key, item in ITEMS.items() if item.hidden}
    assert hidden == types
    assert set(NOT_ALLOWED.values()) | {WEB_QUESTION} <= {question.key for question in QUESTIONS}
