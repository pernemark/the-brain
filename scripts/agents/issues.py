"""Issue references in a pull request body (ADR 0002, `docs/agents.md` "Issues"). Pure.

Every work item has a GitHub issue. A pull request may merge only if its body references an issue:
`Closes #N` when it completes the item, `Part of #N` when it does not. Forms that count:
`#123`, `GH-123`, `owner/repo#123` and `https://github.com/<owner>/<repo>/issues/123`. A reference
is closing when a closing keyword (close, closes, closed, fix, fixes, fixed, resolve, resolves,
resolved, with an optional colon) comes right before it, as GitHub reads it; anything else is a
plain mention. References to other repositories and to the pull request's own number are ignored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

REFERENCE = re.compile(
    r"""
    (?<![\w&/])                                    # not inside a word, an entity or a path
    (?:
        (?P<url>https?://github\.com/(?P<uo>[\w.-]+)/(?P<ur>[\w.-]+)/issues/(?P<un>\d+))
      | (?P<ro>[\w.-]+)/(?P<rr>[\w.-]+)\#(?P<rn>\d+)
      | GH-(?P<gn>\d+)
      | \#(?P<bn>\d+)
    )
    (?![\w])                                       # `#12abc` is no reference
    """,
    re.X | re.I,
)
CLOSING = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)[ \t]*:?[ \t]*\Z", re.I)

NO_REFERENCE = "no issue reference"
CLOSES_OTHER = "closes another issue"


@dataclass(frozen=True)
class Ref:
    number: int
    closing: bool


@dataclass(frozen=True)
class IssueCheck:
    refs: tuple[Ref, ...]
    problem: str | None  # NO_REFERENCE or CLOSES_OTHER: blocks the merge
    warning: str | None  # references issues but not the item's own: does not block

    @property
    def closing(self) -> tuple[int, ...]:
        return tuple(r.number for r in self.refs if r.closing)


def references(body: str | None, repo: str | None = None, own_number: int | None = None) -> list[Ref]:
    """Issue references to `repo` in the body, one per issue number (closing if any mention of it
    closes). `repo` is `owner/name`; without it only unqualified references count, and `owner/repo#N`
    and URLs are taken as other repositories'."""
    text = body or ""
    found: dict[int, bool] = {}
    for m in REFERENCE.finditer(text):
        if m["url"]:
            owner, name, number = m["uo"], m["ur"], m["un"]
        elif m["rn"]:
            owner, name, number = m["ro"], m["rr"], m["rn"]
        else:
            owner = name = None
            number = m["gn"] or m["bn"]
        if owner is not None and (repo is None or f"{owner}/{name}".casefold() != repo.casefold()):
            continue  # another repository's issue
        n = int(number)
        if n == own_number:
            continue
        closing = bool(CLOSING.search(text[: m.start()]))
        found[n] = found.get(n, False) or closing
    return [Ref(n, c) for n, c in found.items()]


def check(
    body: str | None,
    item_issue: int | None,
    repo: str | None = None,
    own_number: int | None = None,
) -> IssueCheck:
    """The owner's rule: some issue must be referenced. Closing another issue than the item's own
    blocks (it would close unrelated work); merely mentioning only other issues warns."""
    refs = tuple(references(body, repo, own_number))
    if not refs:
        return IssueCheck(refs, NO_REFERENCE, None)
    if not item_issue:  # unknown item: only the no-reference rule applies
        return IssueCheck(refs, None, None)
    others = [r.number for r in refs if r.closing and r.number != item_issue]
    if others:
        return IssueCheck(refs, CLOSES_OTHER, None)
    if not any(r.number == item_issue for r in refs):
        mentioned = ", ".join(f"#{r.number}" for r in refs)
        return IssueCheck(refs, None, f"references {mentioned} but not the item's issue #{item_issue}")
    return IssueCheck(refs, None, None)
