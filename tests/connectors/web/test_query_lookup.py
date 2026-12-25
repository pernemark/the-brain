"""Dropped parameters are looked up and not tried one by one (criterion 6 of
``docs/work/M12-90.md``). Synthetic queries only."""

from __future__ import annotations

import random
from typing import Any

import pytest

from brain.connectors.web import query_policy
from brain.connectors.web.query_policy import QueryRule, QueryRules, normalise_query

NAMES = ["a", "ab", "abc", "utm_", "utm_source", "utm", "id", "ID", "x", "p%2F", "%C3%BC", "b+c"]


def query_before(raw: str, rules: QueryRules) -> str | None:
    """The query as it came out before M12-90: every rule is tried on every part."""

    def dropped(name: str) -> bool:
        return any(
            name == rule.value if rule.kind == "name" else name.startswith(rule.value)
            for rule in rules.drop
        )

    parts = [part for part in raw.split("&") if part != ""]
    parts = [part for part in parts if not dropped(part.partition("=")[0])]
    if rules.sort:
        parts.sort(key=lambda part: part.partition("=")[0])
    return "&".join(parts) or None


def rules_of(rng: random.Random, names: int, prefixes: int) -> tuple[QueryRule, ...]:
    def value() -> str:
        return rng.choice(NAMES) + (str(rng.randint(0, 99)) if rng.random() < 0.8 else "")

    rules = [QueryRule("name", value()) for _ in range(names)]
    rules += [QueryRule("prefix", value()) for _ in range(prefixes)]
    rng.shuffle(rules)
    return tuple(rules)


@pytest.mark.parametrize("prefixes", [0, 1, 100])
@pytest.mark.parametrize("names", [0, 1, 100])
def test_the_result_is_that_of_before(names: int, prefixes: int) -> None:
    rng = random.Random(names * 1000 + prefixes)
    changed = 0
    for _ in range(300):
        drop = rules_of(rng, names, prefixes)
        near = [rule.value for rule in drop] or NAMES
        parts = []
        for _ in range(rng.randint(0, 12)):
            name = rng.choice(rng.choice((near, NAMES))) + rng.choice(("", "", "", "1", "z"))
            parts.append(name[: rng.randint(1, 12)] if rng.random() < 0.2 else name)
            parts[-1] += rng.choice(("", "=", "=1", "=a=b"))
        raw = "&".join(part for part in parts if not part.partition("=")[0].endswith(("%", "%2")))
        for sort in (False, True):
            rules = QueryRules(drop, sort)
            escaped = normalise_query(raw, QueryRules()) or ""
            found = normalise_query(raw, rules)
            assert found == query_before(escaped, rules), (raw, drop)
            changed += found != (escaped or None)
    assert changed > 100 or names + prefixes <= 1


def test_a_prefix_rule_that_begins_another_and_a_name_rule_that_is_no_prefix() -> None:
    rules = QueryRules(
        (QueryRule("prefix", "utm_"), QueryRule("prefix", "utm_so"), QueryRule("name", "id"))
    )
    assert normalise_query("utm_source=1&utm_x&utm=2&id=3&id2=4&ID=5", rules) == "utm=2&id2=4&ID=5"


class Counted(str):
    """A name that counts what it is asked."""

    asked: list[str]

    def __hash__(self) -> int:
        self.asked.append("hash")
        return super().__hash__()

    def __eq__(self, other: object) -> bool:
        self.asked.append("equal")
        return super().__eq__(other)

    def startswith(self, *args: Any) -> bool:
        self.asked.append("startswith")
        return super().startswith(*args)


@pytest.mark.parametrize("count", [1, 50])
def test_a_name_is_looked_up_once_for_each_kind(
    count: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    whole = query_policy.part_name

    def counted(part: str) -> str:
        name = Counted(whole(part))
        name.asked = asked
        return name

    monkeypatch.setattr(query_policy, "part_name", counted)
    drop = [QueryRule("name", f"n{n}") for n in range(count)]
    drop += [QueryRule("prefix", f"p{n}-") for n in range(count)]
    raw = "&".join(f"kept{n}=1" for n in range(200))
    assert normalise_query(raw, QueryRules(tuple(drop))) == raw
    # A name in a set is asked for its hash; it is compared only when a rule has the same.
    assert sorted(asked) == ["hash"] * 200 + ["startswith"] * 200
