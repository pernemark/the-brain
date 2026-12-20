"""Gate rules for one pull request (ADR 0002). Pure.

A PR may merge only when, at its current head commit:
  * it is open, not a draft, and its base is `main`;
  * the required checks (`ci`, `pr-title`) have succeeded;
  * an `Agent review` PASS and an `Architect review` PASS exist, and a `Security review` PASS when
    the item is security-critical, each from the model class `agents/models.toml` gives that role
    for the tier (compared without regard to case);
  * no FAIL names the head;
  * its item has not already been merged by another pull request.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from verdicts import KINDS, Comment, Verdict, parse_verdicts

REQUIRED_CHECKS = ("ci", "pr-title")
BAD = {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"}


@dataclass
class PR:
    number: int
    head: str
    branch: str
    key: str | None = None
    base: str = "main"
    state: str = "open"
    draft: bool = False
    comments: list[Comment] = field(default_factory=list)
    checks: dict[str, str] = field(default_factory=dict)  # name -> conclusion or "pending"
    trusted_authors: frozenset[str] | None = None  # None: any login may give a PASS

    def verdicts(self) -> list[Verdict]:
        found: list[Verdict] = []
        for comment in self.comments:
            found.extend(parse_verdicts(comment, self.head))
        return found

    def fails(self) -> list[Verdict]:
        return [v for v in self.verdicts() if not v.passed]  # a FAIL from any login blocks

    def passes(self, kind: str, model: str) -> bool:
        return any(
            v.passed
            and v.kind == kind
            and v.model.casefold() == model.casefold()
            and (self.trusted_authors is None or v.author in self.trusted_authors)
            for v in self.verdicts()
        )

    def checks_state(self) -> str:
        """`red` if a required check failed, `pending` if one is missing or running, else `green`."""
        states = [self.checks.get(name, "pending") for name in REQUIRED_CHECKS]
        if any(s in BAD for s in states):
            return "red"
        return "green" if all(s == "success" for s in states) else "pending"


def required_kinds(security_critical: bool) -> tuple[str, ...]:
    return KINDS if security_critical else ("Agent", "Architect")


def merge_blockers(
    pr: PR, security_critical: bool, models: dict[str, str], merged: frozenset[str] = frozenset()
) -> list[str]:
    """`merged` is the set of item keys whose pull request already merged (an item merges once)."""
    blockers: list[str] = []
    if pr.state != "open":
        blockers.append(f"pull request is {pr.state}")
    if pr.draft:
        blockers.append("pull request is a draft")
    if pr.base != "main":
        blockers.append(f"base is {pr.base}, not main")
    if pr.key is None:
        blockers.append("branch name carries no work item key (<key>-<slug>)")
    elif pr.key in merged:
        blockers.append(f"item {pr.key} is already merged by another pull request")
    for name in REQUIRED_CHECKS:
        state = pr.checks.get(name, "missing")
        if state != "success":
            blockers.append(f"required check `{name}` is {state} at the head")
    for fail in pr.fails():
        blockers.append(f"{fail.kind} review FAIL at the head")
    for kind in required_kinds(security_critical):
        if not pr.passes(kind, models[kind]):
            blockers.append(f"no `{kind} review ({models[kind]}): PASS <head>` at the head")
    return blockers
