"""The scanner takes linear time on adversarial text (M09-3 criterion 9)."""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest

from tests.references.support import parse_text

KEYS = frozenset({"AA"})
OPENINGS = {
    "xmlns": 'xmlns="',
    "prefixed-xmlns": 'xmlns:a="',
    "target-namespace": 'targetNamespace="',
    "a-schema-location": 'a:schemaLocation="',
    "no-namespace-location": 'a:noNamespaceSchemaLocation="',
}


def _filled(opening: str, fill: str) -> Callable[[int], str]:
    unit = opening + fill
    return lambda n: unit * (n // len(unit))


SHAPES: dict[str, Callable[[int], str]] = {
    "open-bracket": lambda n: "[" * n,
    "open-paren": lambda n: "(" * n,
    "double-bracket": lambda n: "[[" * (n // 2),
    "scheme-repeated": lambda n: "https://" * (n // 8),
    "url-then-parens": lambda n: "https://a" + "(" * (n - 9),
    "key-like": lambda n: "a-" * (n // 2),
    "backticks": lambda n: "`" * n,
    "path-in-span": lambda n: "`" + "a/" * (n // 2 - 1) + "`",
    "href-repeated": lambda n: 'href="' * (n // 6),
    "link-openers": lambda n: "](" * (n // 2),
    "url-closers": lambda n: "https://a)" * (n // 10),
    "url-balanced": lambda n: "https://a/(x)" * (n // 13),
    "ref-defs": lambda n: "[a]: x\n" * (n // 7),
    "github-like": lambda n: "a/a" * (n // 3),
    "xmlns-repeated": lambda n: 'xmlns="' * (n // 7),
    "xmlns-spaces": lambda n: "xmlns=" + " " * (n - 6),
    "xmlns-many-spaces": lambda n: ("xmlns=" + " " * 1000) * (n // 1006),
    "schema-location-repeated": lambda n: "a:schemaLocation='" * (n // 18),
    "xmlns-values-with-urls": lambda n: "xmlns='https://a " * (n // 17),
    "attribute-name-run": lambda n: "a:" * (n // 2),
    **{
        f"{name}-{shape}": _filled(unit, n_fill)
        for name, unit in OPENINGS.items()
        for shape, n_fill in (
            ("bare", ""),
            ("long-to-bracket", "a" * 8000 + "<"),
            ("other-quotes", "'" * 1000),
        )
    },
    "wiki-open-close": lambda n: "[[" * (n // 4) + "]]" * (n // 4),
    "unquoted-href": lambda n: "<a href=" * (n // 8),
    "tag-quoted-title": lambda n: '<a title="' * (n // 10),
    "numeric-openers": lambda n: "&#" * (n // 2),
    "numeric-in-urls": lambda n: "https://a/&#38;)" * (n // 16),
    "numeric-after-quoted": lambda n: "href=' &#38;" + 'href="x ' * (n // 8 - 2) + "'",
    "numeric-digits": lambda n: "[x](&#" + "9" * (n - 6),
    "unclosed-tag-quotes": lambda n: "<a " + "='x' =\" " * (n // 9),
    "tag-attribute-spaces": lambda n: "<a href" + " " * (n - 7),
    "tags-closed": lambda n: "<a href=x>&#38;" * (n // 15),
    "numeric-link-openers": lambda n: "](&#32;" * (n // 7),
    "numeric-definitions": lambda n: "[a]: &#38;x\n" * (n // 12),
    "numeric-unquoted": lambda n: "<a href=p&#32;" * (n // 14),
    "numeric-unquoted-run": lambda n: "<a " + "href=p&#32;q " * (n // 13 - 1),
    "numeric-unquoted-value": lambda n: "<a href=p" + "&#32;" * (n // 5 - 2),
}
MAX_RATIO = 25.0


def _best(text: str) -> float:
    best = float("inf")
    for _ in range(3):
        start = time.perf_counter()
        parse_text(text, KEYS)
        best = min(best, time.perf_counter() - start)
    return best


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_parse_time_grows_linearly(shape: str) -> None:
    short = _best(SHAPES[shape](100_000))
    long = _best(SHAPES[shape](1_000_000))
    assert long <= 20.0
    # Floor the short run so that timer noise on a very fast parse cannot fail the ratio.
    assert long <= MAX_RATIO * max(short, 0.005), (shape, long / max(short, 1e-9))
