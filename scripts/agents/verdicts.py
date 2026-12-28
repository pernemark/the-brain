"""Parsing of review verdicts from PR comments (ADR 0002). Pure.

A PASS counts only as the first line of a comment, in exactly this form, with the full 40-character
head SHA:  `Agent review (Sonnet): PASS <sha>`  (kinds: Agent, Security, Architect; only an Agent PASS
is asked for, a FAIL of any kind blocks).

A FAIL fails closed: after HTML entities are decoded, combining marks and format characters are
removed and case is folded, any comment that names a review kind, contains a word starting with
`fail`, and names (by 7 to 40 hex characters) the current head, blocks. A verdict for another head
is ignored: a new head needs new reviews anyway.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass

KINDS = ("Agent", "Security", "Architect")
PASS = re.compile(
    r"^(?P<kind>Agent|Security|Architect) review \((?P<model>[^)]+)\): "
    r"PASS (?P<sha>[0-9a-f]{40})\b"
)
KIND_WORD = re.compile(
    r"(?<![a-z0-9])(?P<kind>agent|security|architect)[\s_-]*review(?:ers?|ed)?(?![a-z0-9])"
)
FAIL_WORD = re.compile(r"(?<![a-z0-9])fail\w*")
SHA_TOKEN = re.compile(r"\b[0-9a-f]{7,40}\b")


@dataclass(frozen=True)
class Comment:
    """An issue comment or a review body, with its author's login ("" when unknown)."""

    body: str
    author: str = ""


@dataclass(frozen=True)
class Verdict:
    kind: str  # "Agent" | "Security" | "Architect"
    model: str
    passed: bool
    sha: str
    author: str = ""


def _normal(text: str) -> str:
    for _ in range(5):  # nested escapes such as `&amp;#70;` decode in turn
        decoded = html.unescape(text)
        if decoded == text:
            break
        text = decoded
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if unicodedata.category(c) not in ("Mn", "Cf"))
    return unicodedata.normalize("NFKC", text).casefold()


def parse_verdicts(comment: Comment, head: str) -> list[Verdict]:
    """The verdicts in one comment that count for ``head``."""
    found: list[Verdict] = []
    body = comment.body.lstrip()
    match = PASS.match(body)
    if match and match["sha"] == head:
        found.append(Verdict(match["kind"], match["model"], True, match["sha"], comment.author))
    # The SHA of a strict PASS is not a mention of a FAIL; everything else in the comment is scanned.
    rest = _normal(body[: match.start("sha")] + body[match.end("sha") :] if match else body)
    fail = FAIL_WORD.search(rest)
    kinds = list(KIND_WORD.finditer(rest))
    if not fail or not kinds:
        return found
    for sha in SHA_TOKEN.findall(rest):
        if head.lower().startswith(sha):
            before = [k for k in kinds if k.start() < fail.start()]
            kind = (before[-1] if before else kinds[0])["kind"].capitalize()
            found.append(Verdict(kind, "", False, sha, comment.author))
            break
    return found
