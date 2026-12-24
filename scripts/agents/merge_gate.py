#!/usr/bin/env python3
"""Merge gate for one pull request (ADR 0002, CLAUDE.md "Before merging").

    python3 scripts/agents/merge_gate.py <pr>            # report; exit 1 if blocked
    python3 scripts/agents/merge_gate.py <pr> --execute  # squash-merge matched to the head

The rules are in `reviews.py`. The merge is a squash matched to the reviewed head commit (GitHub
refuses it if the head moved): never auto-merge, never an admin override, never an approving review.
`--trusted-authors a,b` ignores PASSes from other logins; a FAIL from any login blocks.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agentlib import load
from ghstate import default_repo, gh, load_merged, load_pr
from reviews import merge_blockers, merge_warnings
from touched import judge


def merge_args(repo: str, number: int, head: str) -> list[str]:
    """`gh api` arguments for the merge: a squash pinned to the reviewed head (GitHub refuses if it moved)."""
    return [f"repos/{repo}/pulls/{number}/merge", "-X", "PUT", "-f", "merge_method=squash", "-f", f"sha={head}"]


def print_warnings(warnings: list[str]) -> None:
    for w in warnings:
        print(f"warning: {w}")


def print_reasons(reasons: tuple[str, ...]) -> None:
    for r in reasons:
        print(f"security-critical: {r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("pr", type=int)
    parser.add_argument("--repo", default=None)
    parser.add_argument("--execute", action="store_true", help="merge if the gate is open")
    parser.add_argument("--trusted-authors", help="comma-separated logins whose PASSes count")
    args = parser.parse_args(argv)
    repo = args.repo or default_repo()
    pr = load_pr(repo, args.pr)
    if args.trusted_authors:
        pr.trusted_authors = frozenset(a.strip() for a in args.trusted_authors.split(",") if a.strip())
    config = load()
    judged = judge(config, pr)
    sc, issue = judged.security_critical, judged.issue
    blockers = merge_blockers(pr, sc, config.verdict_models(sc), frozenset(load_merged(repo)), issue)
    blockers.extend(judged.blockers)
    warnings = merge_warnings(pr, issue)
    if blockers:
        print(f"PR {pr.number} @ {pr.head[:12]}: blocked")
        print("\n".join(f"  - {b}" for b in blockers))
        print_reasons(judged.reasons)
        print_warnings(warnings)
        return 1
    print(f"PR {pr.number} @ {pr.head[:12]}: gate open")
    print_reasons(judged.reasons)
    print_warnings(warnings)
    if args.execute:
        gh(*merge_args(repo, pr.number, pr.head))
        print("merged (squash)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
