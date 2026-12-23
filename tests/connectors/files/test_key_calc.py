"""Change keys (pure; ``docs/work/M04-8.md`` decision 4, criterion 4)."""

from __future__ import annotations

import hashlib

import pytest

from brain.connectors.files import key_calc

SHA = "sha256:" + "0" * 64
HOST = "files.example.test"
P1 = f"fs:uid/{HOST}/1001"
P2 = f"fs:gid/{HOST}/2001"


def _state(**changes: object) -> str:
    parts: dict[str, object] = {
        "item_id": "fid:7",
        "path": "a/b",
        "revision": SHA,
        "ctime_ns": 200,
        "principals": frozenset({P1}),
    }
    parts.update(changes)
    return key_calc.state_digest(**parts)  # type: ignore[arg-type]


def test_every_part_of_the_state_counts() -> None:
    base = _state()
    assert base == _state()
    assert len(base) == 64
    for name, other in (
        ("item_id", "fid:8"),
        ("path", "a/c"),
        ("revision", "sha256:" + "1" * 64),
        ("ctime_ns", 201),
        ("principals", frozenset({P2})),
        ("principals", frozenset({P1, P2})),
        ("principals", frozenset()),
        ("principals", None),
    ):
        assert _state(**{name: other}) != base, name


def test_unknown_and_empty_evidence_differ() -> None:
    assert _state(principals=None) != _state(principals=frozenset())
    assert _state(principals=frozenset({"unknown"})) != _state(principals=None)


def test_principals_are_sorted_so_entry_order_does_not_matter() -> None:
    principals = [f"fs:uid/{HOST}/{n}" for n in (9, 3, 7, 1)]
    assert key_calc.evidence_parts(frozenset(principals)) == ("known", *sorted(principals))
    first = _state(principals=frozenset(principals))
    second = _state(principals=frozenset(reversed(principals)))
    assert first == second


def test_the_parts_are_framed() -> None:
    """Two part lists whose plain concatenations are equal give different digests."""
    assert key_calc.framed(["ab", "c"]) != key_calc.framed(["a", "bc"])
    assert key_calc.framed(["ab", "c"]) == (
        (2).to_bytes(8, "big") + b"ab" + (1).to_bytes(8, "big") + b"c"
    )
    assert _state(item_id="fid:1", path="2/x") != _state(item_id="fid:12", path="/x")
    assert _state(path="a", revision="bc") != _state(path="ab", revision="c")
    assert _state(principals=frozenset({"ab", "c"})) != _state(principals=frozenset({"abc"}))


def test_the_key_and_its_link() -> None:
    state = _state()
    first = key_calc.change_key(state, None)
    second = key_calc.change_key(state, first)
    third = key_calc.change_key(state, second)
    assert len({first, second, third}) == 3  # one state, three events, three keys
    assert first == key_calc.change_key(state, None)  # replayed: the same key
    assert first == f"fs2:{state}:{key_calc.link_digest(None)}"
    assert key_calc.link_digest("x") == hashlib.sha256(key_calc.framed(["key", "x"])).hexdigest()
    assert key_calc.link_digest(None) != key_calc.link_digest("none")
    for key in (first, second, third):
        assert key_calc.state_of(key) == state
    assert "kind" not in key_calc.change_key.__code__.co_varnames


def test_deletion_keys() -> None:
    first = key_calc.deletion_key("fid:7", None)
    assert first.startswith("fs2d:")
    assert len(first) == 5 + 64
    assert first == key_calc.deletion_key("fid:7", None)
    previous = key_calc.change_key(_state(), None)
    assert key_calc.deletion_key("fid:7", previous) != first
    assert key_calc.deletion_key("fid:7", previous) != key_calc.deletion_key("fid:8", previous)
    assert key_calc.state_of(first) is None


def test_only_the_exact_form_carries_a_state() -> None:
    state = _state()
    link = key_calc.link_digest(None)
    for text in (
        f"gone:fs2:{state}:{link}",
        f"fs2d:{state}",
        f"fs2:{state}",
        f"fs2:{state}:{link}:x",
        f"reconcile:fs2:{state}:{link}",
        f"fs2:{state}:{link[:-1]}",
        f"fs2:{state}:",
        f"fs2:{state}:{link}\n",
        f"fs2:{state.upper()}:{link}",
        f"fs1:{state}",
        f"FS2:{state}:{link}",
        "",
        None,
    ):
        assert key_calc.state_of(text) is None, text
    assert key_calc.state_of(f"fs2:{state}:{link}") == state


@pytest.mark.parametrize("item_id", ["refused:", "fid:1"])
def test_no_key_is_a_core_replacement_key(item_id: str) -> None:
    assert not key_calc.change_key(_state(item_id=item_id), None).startswith("refused:")
    assert not key_calc.deletion_key(item_id, None).startswith("refused:")
