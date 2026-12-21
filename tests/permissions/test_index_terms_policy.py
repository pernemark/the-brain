"""The pure index filter terms (M08-2 criteria 1 to 3): ``terms_for``, ``query_filter``,
``principal_term`` and the reference ``matches``. Table tests through the public functions; no
service is needed. Synthetic values only."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.core.principals import InvalidPrincipal, Subject
from brain.permissions.index_terms_policy import (
    FIELD_EVIDENCE,
    FIELD_FRESH_UNTIL,
    FIELD_SOURCE,
    FIELD_TERMS,
    FIELD_VERSION,
    MAX_QUERY_TERMS,
    TERMS_VERSION,
    IndexTerms,
    QueryFilter,
    matches,
    principal_term,
    query_filter,
    terms_for,
)
from brain.permissions.permission_policy import AssetFacts, Freshness
from brain.permissions.scope_policy import EMPTY_ENTITLEMENT, EffectiveScope, intersect
from tests.permissions.support import DAY, FRESHNESS, NOW, P, facts, user

SOURCE = UUID("00000000-0000-4000-8000-0000000000a1")
OTHER = UUID("00000000-0000-4000-8000-0000000000b2")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MS = timedelta(milliseconds=1)
US = timedelta(microseconds=1)
LAST = datetime.max.replace(tzinfo=UTC)


def ms(value: datetime) -> int:
    return (value - EPOCH) // MS


def own_scope(subject: Subject, *sources: UUID) -> EffectiveScope:
    return EffectiveScope(frozenset(sources or (SOURCE,)), subject.principals, narrowed=False)


# --- criterion 1: terms_for -------------------------------------------------------------------


def unusable() -> dict[str, tuple[AssetFacts, datetime]]:
    good = facts(SOURCE)
    return {
        "no evidence": (facts(SOURCE, status=None), NOW),
        "unknown": (facts(SOURCE, status="unknown"), NOW),
        "error": (facts(SOURCE, status="error"), NOW),
        "Known": (facts(SOURCE, status="Known"), NOW),
        "empty status": (facts(SOURCE, status=""), NOW),
        "naive read_at": (facts(SOURCE, read_at=NOW.replace(tzinfo=None) - MS), NOW),
        "read_at 1 us ahead": (facts(SOURCE, read_at=NOW + US), NOW),
        "read_at 1 day ahead": (facts(SOURCE, read_at=NOW + timedelta(days=1)), NOW),
        "naive now": (good, NOW.replace(tzinfo=None)),
        "unparsable principal": (facts(SOURCE, principals=("github:team/x ",)), NOW),
        "uppercase public": (facts(SOURCE, principals=("PUBLIC",)), NOW),
        "non-str principal": (dataclasses.replace(good, principals=(1,)), NOW),  # type: ignore[arg-type]
        "principals a list": (dataclasses.replace(good, principals=["github:team/x"]), NOW),  # type: ignore[arg-type]
    }


@pytest.mark.parametrize("case", sorted(unusable()))
def test_unusable_evidence_gives_empty_terms(case: str) -> None:
    given, now = unusable()[case]
    made = terms_for(given, FRESHNESS, now)
    assert made is not None
    assert made.terms == ()
    assert made.fresh_until_ms == 0
    assert made.version == TERMS_VERSION
    assert made.source == SOURCE


class LooseFacts(AssetFacts):
    pass


def test_a_deleted_asset_or_a_value_that_is_not_asset_facts_gives_none() -> None:
    good = facts(SOURCE)
    assert terms_for(facts(SOURCE, deleted=True), FRESHNESS, NOW) is None
    assert terms_for(dataclasses.replace(good, deleted=1), FRESHNESS, NOW) is None  # type: ignore[arg-type]
    loose = LooseFacts(**{f.name: getattr(good, f.name) for f in dataclasses.fields(good)})
    for value in (loose, None, {"asset_id": good.asset_id}, good.asset_id):
        assert terms_for(value, FRESHNESS, NOW) is None  # type: ignore[arg-type]
    assert terms_for(good, FRESHNESS, NOW) is not None  # control


def test_known_evidence_gives_one_sorted_term_per_distinct_principal() -> None:
    given = facts(SOURCE, principals=("github:team/b", "public", "github:team/a", "github:team/a"))
    made = terms_for(given, FRESHNESS, NOW)
    assert made is not None
    expected = sorted(principal_term(v) for v in ("github:team/a", "github:team/b", "public"))
    assert list(made.terms) == expected
    assert made.source == given.source_id
    assert made.evidence == given.evidence_id


def test_fresh_until_is_the_floor_of_read_at_plus_the_type_window_in_milliseconds() -> None:
    read_at = datetime(2026, 6, 1, 11, 0, 0, 123_999, tzinfo=UTC)
    freshness = Freshness(DAY, {"code": 3600})
    typed = facts(SOURCE, connector_type="code", read_at=read_at)
    made = terms_for(typed, freshness, NOW)
    assert made is not None
    expected = int(datetime(2026, 6, 1, 12, 0, tzinfo=UTC).timestamp()) * 1000 + 123
    assert made.fresh_until_ms == expected  # the override (one hour), not the default (one day)
    plain = terms_for(facts(SOURCE, connector_type="fake", read_at=read_at), freshness, NOW)
    assert plain is not None
    assert plain.fresh_until_ms == expected + 23 * 3_600_000
    # Another offset is the same instant.
    shifted = read_at.astimezone(timezone(timedelta(hours=-7)))
    other = terms_for(facts(SOURCE, connector_type="code", read_at=shifted), freshness, NOW)
    assert other is not None
    assert other.fresh_until_ms == expected


def test_a_read_at_at_the_end_of_the_range_gives_zero_never_an_exception() -> None:
    given = facts(SOURCE, read_at=LAST - US, principals=("public",))
    made = terms_for(given, Freshness(366 * DAY), LAST)
    assert made is not None
    assert made.fresh_until_ms == 0
    assert made.terms == (principal_term("public"),)


def test_fields_are_stored_as_documented() -> None:
    evidence = uuid4()
    made = IndexTerms(TERMS_VERSION, ("b", "a", "a"), SOURCE, evidence, 42)
    assert made.terms == ("a", "b")
    assert made.fields() == {
        FIELD_VERSION: 1,
        FIELD_TERMS: ["a", "b"],
        FIELD_SOURCE: str(SOURCE),
        FIELD_EVIDENCE: str(evidence),
        FIELD_FRESH_UNTIL: 42,
    }
    assert FIELD_EVIDENCE not in IndexTerms(1, (), SOURCE, None, 0).fields()
    assert repr(made) == f"<IndexTerms source={SOURCE} 2 terms>"


# --- criterion 1 (d): the digest ----------------------------------------------------------------


def test_principal_term_is_the_documented_digest() -> None:
    assert principal_term("public") == (
        "p1:04285fbffbf80272fc5ca8305aa4d54f0824b57b5027baaa91301fe88e3b05e9"
    )
    assert principal_term("github:team/x") == (
        "p1:18ca25b55b2ee9ed81b63233c3d64f15e9c7107e5c527e5092ff985e6c44aa60"
    )


def test_principal_term_never_folds_case_or_compatibility_forms() -> None:
    forms = [
        "github:team/x",
        "github:team/X",
        "github:team/\uff58",  # fullwidth x
        "github:team/\uff38",  # fullwidth X
        "github:team/\u24e7",  # circled x
        "github:team/x\u0301",
    ]
    assert len({principal_term(value) for value in forms}) == len(forms)


def corpus_and_attack_principals() -> list[str]:
    corpus = [f"fk{n}:group/{g}" for n in (1, 2, 10) for g in ("readers", "editors", "admins")]
    platform = ["user:id/alice", "user:id/bob", "service:name/indexer"]
    attacks = [
        "github:team/x",
        "github:team/X",
        "github:team/\uff58",
        "github:team/\u24e7",
        "github:team/x\u0301",
        "github:team/xx",
        "github:team/other",
    ]
    return ["public", *corpus, *platform, *attacks]


def test_no_two_principals_of_the_corpus_and_attack_cases_share_a_term() -> None:
    values = corpus_and_attack_principals()
    assert len(set(values)) == len(values)
    assert len({principal_term(value) for value in values}) == len(values)


@pytest.mark.parametrize("value", ["github:team/x ", "PUBLIC", "", "user", 7])
def test_principal_term_refuses_what_is_not_a_principal(value: Any) -> None:
    with pytest.raises(InvalidPrincipal):
        principal_term(value)


# --- criterion 2: query_filter --------------------------------------------------------------------


class LooseScope(EffectiveScope):
    pass


class LooseSubject(Subject):
    pass


def refused_pairs() -> dict[str, tuple[Any, Any, Any]]:
    alice = user("alice", "github:team/x", "github:team/y")
    narrower = EffectiveScope(
        frozenset({SOURCE}), alice.principals - {P("github:team/y")}, narrowed=False
    )
    wider = EffectiveScope(
        frozenset({SOURCE}), alice.principals | {P("github:team/z")}, narrowed=False
    )
    good = own_scope(alice)
    loose_subject = LooseSubject("user", "alice", [P("github:team/x"), P("github:team/y")])
    return {
        "narrower scope": (alice, narrower, NOW),
        "wider scope": (alice, wider, NOW),
        "no sources": (alice, EffectiveScope(frozenset(), alice.principals, False), NOW),
        "empty mapping": (user("alice"), intersect(None, EMPTY_ENTITLEMENT), NOW),
        "scope subclass": (alice, LooseScope(good.sources, good.principals, False), NOW),
        "subject subclass": (loose_subject, good, NOW),
        "naive now": (alice, good, NOW.replace(tzinfo=None)),
        "now not a datetime": (alice, good, ms(NOW)),
        "no subject": (None, good, NOW),
        "no scope": (alice, None, NOW),
    }


@pytest.mark.parametrize("case", sorted(refused_pairs()))
def test_query_filter_is_none_for_every_pair_it_does_not_answer_for(case: str) -> None:
    subject, scope, now = refused_pairs()[case]
    assert query_filter(subject, scope, now) is None


def test_query_filter_holds_exactly_the_scope_principals_public_and_sources() -> None:
    alice = user("alice", "github:team/x", "github:team/y")
    scope = own_scope(alice, SOURCE, OTHER)
    now = NOW + timedelta(microseconds=999)
    made = query_filter(alice, scope, now)
    assert made is not None
    held = [p.value for p in alice.principals] + ["public"]
    assert made.terms == tuple(sorted(principal_term(value) for value in held))
    assert principal_term("public") in made.terms
    assert made.sources == tuple(sorted([str(SOURCE), str(OTHER)]))
    assert made.fresh_after_ms == ms(NOW)  # floor
    assert made.version == TERMS_VERSION
    assert repr(made) == "<QueryFilter 4 terms 2 sources>"


def test_a_query_filter_never_matches_everything() -> None:
    alice = user("alice", "github:team/x")
    made = query_filter(alice, own_scope(alice), NOW)
    assert made is not None
    assert made.terms
    assert made.sources
    stranger = IndexTerms(1, (principal_term("github:team/other"),), SOURCE, None, ms(NOW) + 1)
    assert not matches(stranger.fields(), made)
    for empty in ({}, IndexTerms(1, (), SOURCE, None, ms(NOW) + 1).fields()):
        assert not matches(empty, made)


def many(count: int) -> Subject:
    return Subject("service", "indexer", [P(f"fk1:group/g{n}") for n in range(count)])


def test_more_than_the_maximum_number_of_terms_gives_none() -> None:
    at_limit = many(MAX_QUERY_TERMS - 2)  # plus its own principal and public
    made = query_filter(at_limit, own_scope(at_limit), NOW)
    assert made is not None
    assert len(made.terms) == MAX_QUERY_TERMS
    over = many(MAX_QUERY_TERMS - 1)
    assert query_filter(over, own_scope(over), NOW) is None


# --- criterion 3: matches -----------------------------------------------------------------------

ALICE = user("alice", "github:team/x")


def a_filter() -> QueryFilter:
    made = query_filter(ALICE, own_scope(ALICE), NOW)
    assert made is not None
    return made


def a_document(**changes: Any) -> dict[str, object]:
    stored = IndexTerms(
        TERMS_VERSION, (principal_term("github:team/x"),), SOURCE, uuid4(), ms(NOW) + 1000
    ).fields()
    for key, value in changes.items():
        if value is KeyError:
            del stored[key]
        else:
            stored[key] = value
    return stored


class Number(int):
    pass


class Text(str):
    __slots__ = ()


class Terms(list[str]):
    pass


NOT_MATCHING: dict[str, dict[str, Any]] = {
    "no version": {FIELD_VERSION: KeyError},
    "no terms": {FIELD_TERMS: KeyError},
    "no source": {FIELD_SOURCE: KeyError},
    "no fresh until": {FIELD_FRESH_UNTIL: KeyError},
    "version True": {FIELD_VERSION: True},
    "version str": {FIELD_VERSION: "1"},
    "version float": {FIELD_VERSION: 1.0},
    "another version": {FIELD_VERSION: TERMS_VERSION + 1},
    "fresh until True": {FIELD_FRESH_UNTIL: True},
    "fresh until str": {FIELD_FRESH_UNTIL: str(ms(NOW) + 1000)},
    "fresh until float": {FIELD_FRESH_UNTIL: float(ms(NOW) + 1000)},
    "fresh until equal": {FIELD_FRESH_UNTIL: ms(NOW)},
    "fresh until before": {FIELD_FRESH_UNTIL: ms(NOW) - 1},
    "terms a set": {FIELD_TERMS: {principal_term("github:team/x")}},
    "terms a str": {FIELD_TERMS: principal_term("github:team/x")},
    "terms holding a non-str": {FIELD_TERMS: [principal_term("github:team/x"), 1]},
    "terms holding bytes": {FIELD_TERMS: [principal_term("github:team/x").encode()]},
    "empty terms": {FIELD_TERMS: []},
    "unrelated terms": {FIELD_TERMS: [principal_term("github:team/other")]},
    "raw principal as term": {FIELD_TERMS: ["github:team/x", "public"]},
    "version an int subclass": {FIELD_VERSION: Number(TERMS_VERSION)},
    "fresh until an int subclass": {FIELD_FRESH_UNTIL: Number(ms(NOW) + 1000)},
    "terms a list subclass": {FIELD_TERMS: Terms([principal_term("github:team/x")])},
    "terms holding a str subclass": {FIELD_TERMS: [Text(principal_term("github:team/x"))]},
    "source a str subclass": {FIELD_SOURCE: Text(str(SOURCE))},
    "source a UUID": {FIELD_SOURCE: SOURCE},
    "source outside": {FIELD_SOURCE: str(OTHER)},
    "source upper case": {FIELD_SOURCE: str(SOURCE).upper()},
}


@pytest.mark.parametrize("case", sorted(NOT_MATCHING))
def test_matches_is_false(case: str) -> None:
    assert not matches(a_document(**NOT_MATCHING[case]), a_filter())


def test_matches_is_true_for_the_well_formed_case_only() -> None:
    query = a_filter()
    assert matches(a_document(), query)
    assert matches(a_document(**{FIELD_TERMS: (principal_term("public"),)}), query)
    assert matches(a_document(**{FIELD_EVIDENCE: KeyError}), query)  # evidence plays no part
    assert not matches(a_document(), dataclasses.replace(query, terms=()))
    assert not matches(a_document(), dataclasses.replace(query, sources=()))
    assert not matches(a_document(), None)  # type: ignore[arg-type]
    assert not matches(list(a_document().items()), query)  # type: ignore[arg-type]


def test_the_freshness_boundary_is_conservative() -> None:
    """``R`` is the end of freshness in whole milliseconds; the evidence ends 0.5 ms after it."""
    read_at = NOW - timedelta(hours=2) + timedelta(microseconds=500)
    given = facts(SOURCE, principals=("github:team/x",), read_at=read_at)
    made = terms_for(given, FRESHNESS, NOW)
    assert made is not None
    end = read_at + timedelta(seconds=DAY)
    r = made.fresh_until_ms
    assert r == ms(end)
    assert end - (EPOCH + r * MS) == timedelta(microseconds=500)

    def at(now: datetime) -> bool:
        query = query_filter(ALICE, own_scope(ALICE), now)
        assert query is not None
        return matches(made.fields(), query)

    assert at(end - MS)  # R - 1 ms
    assert not at(EPOCH + r * MS)  # R
    assert not at(end)  # the end itself
    assert not at(end + MS)  # R + 1 ms
    assert not at(end - US)  # within R's millisecond: still fresh by the rule, already no match
