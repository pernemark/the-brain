"""Which files Zoekt is asked about (M08-5 criterion 14.9). Pure."""

from __future__ import annotations

import itertools
from uuid import UUID

import pytest

from brain.search import code_selection_calc as calc
from brain.search.code_selection_calc import Repository, Selection, select

IDS = (UUID(int=1), UUID(int=2))
NOTHING = Selection((), (), ())


def repository(name: str, shown: int, hidden: int = 0, *, complete: bool = True) -> Repository:
    return Repository(
        name,
        "a" * 64,
        {f"s{n:05d}": IDS for n in range(shown)},
        [f"h{n:05d}" for n in range(hidden)],
        complete,
    )


def kinds(*repositories: Repository) -> dict[str, tuple[str, int]]:
    """How each repository is asked, with the number of its paths in the request."""
    found = select(repositories)
    asked = dict.fromkeys(found.whole, ("whole", 0))
    asked |= {name: ("included", len(paths)) for name, paths in found.included}
    asked |= {name: ("excluded", len(paths)) for name, paths in found.excluded}
    assert found.names == set(asked)
    assert len(found.whole) + len(found.included) + len(found.excluded) == len(asked)
    return asked


@pytest.mark.parametrize(
    ("shown", "hidden", "complete", "expected"),
    [
        (0, 0, True, None),
        (0, 5, True, None),
        (1, 0, True, ("whole", 0)),
        (50_000, 0, True, ("whole", 0)),
        (1, 1, True, ("included", 1)),
        (1, 0, False, ("included", 1)),
        (2000, 1, True, ("included", 2000)),
        (2001, 1, True, ("excluded", 1)),
        (2001, 200, True, ("excluded", 200)),
        (2001, 201, True, None),
        (2001, 1, False, None),
        (2001, 0, False, None),
    ],
)
def test_one_repository(
    shown: int, hidden: int, complete: bool, expected: tuple[str, int] | None
) -> None:
    found = kinds(repository("a", shown, hidden, complete=complete))
    assert found == ({} if expected is None else {"a": expected})


def test_the_limits_are_those_of_the_whole_search() -> None:
    many = repository("w", 9000)
    assert kinds(repository("a", 1200, 9), repository("b", 800, 9), many) == {
        "a": ("included", 1200),
        "b": ("included", 800),
        "w": ("whole", 0),
    }
    # One path more: the larger one is asked by exclusion, or not at all.
    assert kinds(repository("a", 1200, 9), repository("b", 801, 9)) == {
        "a": ("excluded", 9),
        "b": ("included", 801),
    }
    assert kinds(repository("a", 1200, 201), repository("b", 801, 9)) == {"b": ("included", 801)}
    big = [repository("a", 3000, 100), repository("b", 3000, 100), repository("c", 3000, 101)]
    assert kinds(*big) == {"a": ("excluded", 100), "b": ("excluded", 100)}


def test_repositories_take_the_limits_by_size_then_name() -> None:
    given = [repository("b", 1000, 1), repository("c", 999, 201), repository("a", 1000, 201)]
    expected = {"c": ("included", 999), "a": ("included", 1000), "b": ("excluded", 1)}
    for order in itertools.permutations(given):
        # c needs least and a comes before b, which no longer fits.
        found = kinds(*order)
        assert found == expected
        assert select(order) == select(given)


def test_the_paths_are_exactly_the_shown_or_the_hidden_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    one = Repository("a", "0" * 64, {"y": IDS, "x": IDS}, ["z", "q"], complete=True)
    assert select([one]) == Selection((), (("a", ("x", "y")),), ())
    monkeypatch.setattr(calc, "MAX_INCLUDED_PATHS", 1)
    assert select([one]) == Selection((), (), (("a", ("q", "z")),))
    assert select([]) == NOTHING


def test_no_repr_shows_a_path() -> None:
    one = repository("name", 1, 1)
    assert repr(one) + repr(select([one])) == "<Repository><Selection>"
