"""The names of physical indexes (M08-9 criterion 1). Pure."""

from __future__ import annotations

import itertools
import re
from datetime import UTC, datetime, timedelta, timezone

import pytest

from brain.core.embeddings import EmbeddingSpace
from brain.search import index_mapping_policy as mapping

STAMP = datetime(2026, 12, 22, 13, 59, 59, tzinfo=UTC)
SPACES = (
    None,
    EmbeddingSpace("fake-hash", "1", 8, "", ""),
    EmbeddingSpace("fake-hash", "1", 16, "", ""),
)
ALIAS_PARTS = ("a", "b", "m1", "m2", "m12", "kw", "g2026", "emb1", "x9")
_ALIAS = re.compile(r"[a-z][a-z0-9-]{0,62}")


def aliases() -> list[str]:
    made = {
        "-".join(parts)
        for length in (1, 2, 3)
        for parts in itertools.permutations(ALIAS_PARTS, length)
        if parts[0] in ("a", "b")
    }
    made |= {"a", "a-m1", "a-m1-kw", "brain", "brain-documents"}
    assert all(_ALIAS.fullmatch(name) for name in made)
    return sorted(made)


@pytest.mark.parametrize("space", SPACES, ids=["kw", "d8", "d16"])
def test_a_generation_name_has_the_form_and_is_current(space: EmbeddingSpace | None) -> None:
    key = None if space is None else space.key
    name = mapping.generation_name("brain-documents", space, STAMP, "a1b2c3")
    assert name == f"brain-documents-m2-{key or 'kw'}-g20261222135959a1b2c3"
    assert mapping.is_current_index("brain-documents", key, name)
    assert mapping.is_owned_index("brain-documents", name)
    for other in {None, *(s.key for s in SPACES if s is not None)} - {key}:
        assert not mapping.is_current_index("brain-documents", other, name)


def test_the_stamp_is_utc() -> None:
    local = STAMP.astimezone(timezone(timedelta(hours=2)))
    assert mapping.generation_name("a", None, local, "000000") == "a-m2-kw-g20261222135959000000"


@pytest.mark.parametrize(
    "name",
    [
        "brain-m1-kw-g20261222135959a1b2c3",
        "brain-m2-kw",
        "brain-m2-kw-g2026122213595a1b2c3",
        "brain-m2-kw-g202612221359590a1b2c3",
        "brain-m2-kw-g20261222135959A1B2C3",
        "brain-m2-kw-g20261222135959a1b2c3x",
        "brain-m2-kw-g20261222135959a1b2c3\n",
    ],
)
def test_what_is_not_current(name: str) -> None:
    assert not mapping.is_current_index("brain", None, name)


def test_no_alias_owns_another_aliases_index() -> None:
    names = aliases()
    assert len(names) > 100
    for owner in names:
        made = [mapping.index_name(owner, space) for space in SPACES]
        made += [mapping.generation_name(owner, s, STAMP, "a1b2c3") for s in SPACES]
        made.append(f"{owner}-m2-kw")
        for name in made:
            assert [alias for alias in names if mapping.is_owned_index(alias, name)] == [owner]
    assert not any(mapping.is_owned_index(alias, alias) for alias in names)
