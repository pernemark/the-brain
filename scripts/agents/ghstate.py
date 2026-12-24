"""Reads GitHub state with `gh api` (REST only) and turns it into the plain objects the rules use.
`gh api` is used because it works wherever `gh` is authenticated, including cloud sessions where
the porcelain commands are refused."""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from agentlib import ROOT, is_docs_pull, is_docs_title, is_work_files_branch, key_for_pull, key_from_branch, load
from reviews import PR
from touched import MAX_TOML_BYTES, WORK_ITEMS, Changes
from verdicts import Comment


def gh(path: str, *args: str) -> Any:
    out = subprocess.run(
        ["gh", "api", path, *args], check=True, capture_output=True, text=True
    ).stdout
    return json.loads(out) if out.strip() else None


def pages(path: str, key: str | None = None, limit: int = 10) -> list[Any]:
    """All items of a list endpoint, page by page (`--paginate` can stop silently)."""
    joiner = "&" if "?" in path else "?"
    found: list[Any] = []
    for page in range(1, limit + 1):
        data = gh(f"{path}{joiner}per_page=100&page={page}") or []
        batch = data[key] if key else data
        found.extend(batch)
        if len(batch) < 100:
            return found
    raise RuntimeError(f"{path}: more than {limit * 100} items; raise the page limit rather than truncate")


def default_repo() -> str:
    if os.environ.get("GITHUB_REPOSITORY"):
        return os.environ["GITHUB_REPOSITORY"]
    url = subprocess.run(
        ["git", "config", "--get", "remote.origin.url"],
        capture_output=True,
        text=True,
        cwd=ROOT,
    ).stdout.strip()
    match = re.search(r"([\w.-]+/[\w.-]+?)(?:\.git)?/?$", url)
    if not match:
        raise SystemExit("cannot work out the repository: pass --repo owner/name")
    return match[1]


def checks_from_runs(check_runs: list[dict]) -> dict[str, str]:
    """Latest GitHub Actions check run per name: its conclusion, or `pending` while it runs."""
    latest: dict[str, dict] = {}
    for run in check_runs:
        if (run.get("app") or {}).get("slug") != "github-actions":
            continue  # only workflow runs count, never another app or a commit status
        if run["name"] not in latest or run["id"] > latest[run["name"]]["id"]:
            latest[run["name"]] = run
    return {
        name: (run["conclusion"] or "pending") if run["status"] == "completed" else "pending"
        for name, run in latest.items()
    }


def pr_from_rest(pull: dict, issue_comments: list[dict], reviews: list[dict], runs: list[dict]) -> PR:
    comments = [
        Comment(c.get("body") or "", (c.get("user") or {}).get("login", ""))
        for c in [*issue_comments, *reviews]
    ]
    return PR(
        number=pull["number"],
        head=pull["head"]["sha"],
        branch=pull["head"]["ref"],
        key=key_for_pull(pull["head"]["ref"], pull.get("body")),
        base=pull["base"]["ref"],
        state=pull["state"],
        draft=bool(pull.get("draft")),
        comments=comments,
        checks=checks_from_runs(runs),
        body=pull.get("body") or "",
        repo=((pull["base"].get("repo") or {}).get("full_name")),
        title=pull.get("title") or "",
    )


def toml_at(repo: str, commit: str) -> str | None:
    """`agents/work-items.toml` at a commit, read as data; None when it cannot be read or is too big."""
    try:
        data = gh(f"repos/{repo}/contents/{WORK_ITEMS}?ref={commit}")
        if data["type"] != "file" or data["encoding"] != "base64" or data["size"] > MAX_TOML_BYTES:
            return None
        return base64.b64decode(data["content"]).decode("utf-8")
    except Exception:  # fail closed: the caller takes None as security-critical
        return None


def read_changes(repo: str, pull: dict) -> Changes:
    """The files a pull request changes and, when the work items are among them, both versions of
    that file. Every failure ends in a value `touched.judge` takes as security-critical."""
    number, head = pull["number"], pull["head"]["sha"]
    paths: list[str] = []
    listed: set[str] = set()
    problem = None
    try:
        for entry in pages(f"repos/{repo}/pulls/{number}/files", limit=31):  # GitHub gives 3,000
            listed.add(entry["filename"])
            paths.append(entry["filename"])
            if entry.get("previous_filename"):
                paths.append(entry["previous_filename"])
            elif entry["status"] == "renamed":
                problem = "a renamed file has no previous name in the list of files"
    except Exception:
        problem = "the list of changed files could not be read"
    head_moved = False
    try:
        after = gh(f"repos/{repo}/pulls/{number}")
        head_moved = after["head"]["sha"] != head
        if problem is None and after["changed_files"] != len(listed):
            problem = f"the list of changed files has {len(listed)} of {after['changed_files']!r} files"
    except Exception:
        head_moved, problem = True, problem or "the pull request could not be read again"
    base_toml = head_toml = None
    if WORK_ITEMS in paths:
        head_toml = toml_at(repo, head)
        try:
            compare = gh(f"repos/{repo}/compare/{quote(pull['base']['ref'])}...{head}?per_page=1")
            base_toml = toml_at(repo, compare["merge_base_commit"]["sha"])
        except Exception:
            base_toml = None
    return Changes(tuple(paths), problem, head_moved, base_toml, head_toml)


def load_pr(repo: str, number: int) -> PR:
    pull = gh(f"repos/{repo}/pulls/{number}")
    pr = pr_from_rest(
        pull,
        pages(f"repos/{repo}/issues/{number}/comments"),
        pages(f"repos/{repo}/pulls/{number}/reviews"),
        pages(f"repos/{repo}/commits/{pull['head']['sha']}/check-runs", key="check_runs"),
    )
    pr.changes = read_changes(repo, pull)
    return pr


@dataclass
class State:
    open_prs: list[PR] = field(default_factory=list)
    merged: set[str] = field(default_factory=set)  # item keys whose PR merged
    branches: set[str] = field(default_factory=set)  # item keys with a pushed branch
    prepared: set[str] = field(default_factory=set)  # item keys with docs/work/<key>.md


def prepared_keys() -> set[str]:
    listing = subprocess.run(
        ["git", "ls-tree", "--name-only", "origin/main", "docs/work/"],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    names = listing.stdout.split() if listing.returncode == 0 else [
        str(p.relative_to(ROOT)) for p in (ROOT / "docs" / "work").glob("*.md")
    ]
    return {Path(n).stem.upper() for n in names if Path(n).stem.upper() != "README"}


def merged_keys(closed_pulls: list[dict], docs_items: frozenset[str] = frozenset()) -> set[str]:
    """Item keys of closed pull requests that were merged (`merged_at` set); a closed, unmerged
    pull request does not count. The key comes from the branch, or the body for a keyless branch.
    A work-file pull request (`m04-11-work-files`) merges acceptance criteria, not the item: skipped.
    A documentation pull request (`agentlib.is_docs_pull`) is skipped too, unless its item is itself
    a documentation item (`docs_items`, such as M02-11 `docs(work): amend work files ...`)."""
    found: set[str] = set()
    for pull in closed_pulls:
        branch = pull["head"]["ref"]
        if is_work_files_branch(branch):
            continue
        key = key_for_pull(branch, pull.get("body"))
        if not key or not pull.get("merged_at"):
            continue
        if is_docs_pull(branch, pull.get("title")) and key not in docs_items:
            continue
        found.add(key)
    return found


def docs_item_keys() -> frozenset[str]:
    """Items whose own deliverable is documentation (their title is a docs title)."""
    return frozenset(k for k, item in load().items.items() if is_docs_title(item.title))


def load_merged(repo: str) -> set[str]:
    closed = pages(f"repos/{repo}/pulls?state=closed&sort=updated&direction=desc", limit=30)
    return merged_keys(closed, docs_item_keys())


def load_state(repo: str) -> State:
    state = State(prepared=prepared_keys())
    for pull in pages(f"repos/{repo}/pulls?state=open"):
        state.open_prs.append(load_pr(repo, pull["number"]))
    state.merged = load_merged(repo)
    for branch in pages(f"repos/{repo}/branches"):
        key = key_from_branch(branch["name"])
        if key and not is_work_files_branch(branch["name"]):  # a work-file branch is no item work
            state.branches.add(key)
    return state
