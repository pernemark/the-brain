"""Connector text: titles and the contract's own predicate (``docs/work/M04-6.md`` criterion 14;
``docs/work/README.md`` "Connector items" rule 18)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from tests.connectors.files import support

from brain.connectors.files import names_policy
from brain.core import connector_api
from brain.core.connector_api import MAX_TITLE_BYTES

pytestmark = pytest.mark.anyio
FFFD = "\ufffd"


def test_titles() -> None:
    assert names_policy.title("a\x00b") == f"a{FFFD}b"
    assert names_policy.title("a\udcffb") == f"a{FFFD}b"
    assert names_policy.title("line\nbreak\u202e.txt") == f"line{FFFD}break{FFFD}.txt"
    assert names_policy.title("\u061c\u200e\u200f\u2066\u2069\x7f\x85") == FFFD * 7
    assert names_policy.title("plain name.txt") == "plain name.txt"
    assert names_policy.title("%u0041") == "%u0041"  # never the escaped segment


def test_a_title_over_the_bound_is_cut_at_a_character() -> None:
    four = "\U0001f600"  # four bytes in UTF-8
    name = four * (MAX_TITLE_BYTES // 4 + 3)
    cut = names_policy.title(name)
    assert len(cut.encode("utf-8")) == MAX_TITLE_BYTES
    assert cut == four * (MAX_TITLE_BYTES // 4)
    odd = "a" + four * (MAX_TITLE_BYTES // 4)
    assert names_policy.title(odd) == "a" + four * (MAX_TITLE_BYTES // 4 - 1)


def test_the_title_uses_the_contract_predicate(monkeypatch: pytest.MonkeyPatch) -> None:
    real = connector_api.text_ok

    def refusing(value: object, max_bytes: int) -> bool:
        return real(value, max_bytes) and "ZZ-REFUSED" not in str(value)

    monkeypatch.setattr(connector_api, "text_ok", refusing)
    assert names_policy.title("ZZ-REFUSED.txt") != "ZZ-REFUSED.txt"
    assert names_policy.title("ZZ-REFUSED.txt") == FFFD


async def test_a_lone_surrogate_title_on_the_real_filesystem(root: Path) -> None:
    with open(os.fsencode(root) + b"/bad\xff.txt", "wb") as handle:
        handle.write(b"synthetic")
    src = support.source(root)
    (change,) = (await support.changes(src, None)).changes
    assert change.title == f"bad{FFFD}.txt"
    assert (await support.fetch(src, change.ref)).title == f"bad{FFFD}.txt"


async def test_the_collection_name(root: Path) -> None:
    result = await support.discover(support.source(root, name="A share \u00e9"))
    assert [c.name for c in result.collections] == ["A share \u00e9"]
    result = await support.discover(support.source(root))
    assert [c.name for c in result.collections] == ["share"]
