"""Which work items a pull request touches, and how strictly it is judged (ADR 0002, M12-35). Pure.

The gate and the scheduler both call `judge`. What a pull request touches decides, whatever its
branch or title. Its keys are those of its branch, of every changed `docs/work/<KEY>.md` and of
every entry of `agents/work-items.toml` that differs between the merge base and the head. It is
security-critical when any of these is, and whenever this cannot be decided. Everything that comes
from the pull request is data: parsed, never run.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agentlib import Config, is_docs_pull, is_work_files_branch

if TYPE_CHECKING:
    from reviews import PR

WORK_ITEMS = "agents/work-items.toml"
MAX_TOML_BYTES = 1024 * 1024
ITEM_KEY = re.compile(r"M\d{2}-\d+", re.ASCII)
WORK_FILE = re.compile(r"docs/work/(M\d{2}-\d+)\.md", re.ASCII)
# Every key a branch starts with (`m12-1-m12-10-work-files`), whatever follows: wider than the
# work-files form on purpose, a key in the name can only make the judgement stricter.
BRANCH_KEYS = re.compile(r"(?:m\d{2}-\d+(?:-|$))+", re.ASCII)
DOCUMENT_PATHS = ("docs/", "scripts/agents/tests/")


@dataclass(frozen=True)
class Changes:
    """What was read about the changes of a pull request (`ghstate.read_changes`)."""

    paths: tuple[str, ...] = ()  # changed files, with both names of a renamed one
    problem: str | None = None  # why the list of files is not complete or could not be read
    head_moved: bool = False  # the head after the list of files is not the reviewed one
    base_toml: str | None = None  # `agents/work-items.toml` at the merge base, when it is listed
    head_toml: str | None = None  # and at the head; None: missing, too big or unreadable


@dataclass(frozen=True)
class Judgement:
    security_critical: bool
    issue: int | None  # of the pull request's own item
    reasons: tuple[str, ...]  # why it is security-critical
    blockers: tuple[str, ...]  # what blocks the merge whatever the reviews say
    known: bool  # the pull request's own key is an item of `main` or of the head
    head_moved: bool


def parse_entries(text: str | None) -> dict[str, dict[str, Any]] | None:
    """The entries of a work-items file by key, or None when it is not of the expected form."""
    if text is None or len(text.encode("utf-8", "replace")) > MAX_TOML_BYTES:
        return None
    try:
        data = tomllib.loads(text)
    except Exception:  # bad TOML, and also too deeply nested or too large a number
        return None
    if set(data) != {"item"} or not isinstance(data["item"], list):
        return None
    entries: dict[str, dict[str, Any]] = {}
    issues: set[int] = set()
    for raw in data["item"]:
        if not isinstance(raw, dict):
            return None
        key, issue = raw.get("key"), raw.get("issue")
        if not isinstance(key, str) or not ITEM_KEY.fullmatch(key) or key in entries:
            return None
        if not isinstance(raw.get("lane"), str) or not isinstance(raw.get("title"), str):
            return None
        if type(issue) is not int or issue < 1 or issue in issues:
            return None
        if not isinstance(raw.get("security_critical", False), bool):
            return None
        entries[key] = raw
        issues.add(issue)
    return entries


def is_document_path(path: str) -> bool:
    """Whether a changed path is one a work-file pull request may change. No `.`, `..` or empty part."""
    if path == WORK_ITEMS:
        return True
    return path.startswith(DOCUMENT_PATHS) and not {"", ".", ".."} & set(path.split("/"))


def branch_keys(branch: str) -> list[str]:
    match = BRANCH_KEYS.match(branch.lower())
    return [k.upper() for k in re.findall(r"m\d{2}-\d+", match[0], re.ASCII)] if match else []


def judge(config: Config, pr: PR) -> Judgement:
    """`config` is `main`'s: what it flags is never lowered by the head."""
    changes = pr.changes if pr.changes is not None else Changes(problem="the changed files were not read")
    doubts: list[str] = []
    if changes.problem:
        doubts.append(changes.problem)

    listed = WORK_ITEMS in changes.paths
    base = parse_entries(changes.base_toml) if listed else {}
    head = parse_entries(changes.head_toml) if listed else {}
    for name, entries in (("the merge base", base), ("the head", head)):
        if entries is None:
            doubts.append(f"{WORK_ITEMS} at {name} is missing, over 1 MiB or not of the expected form")
    compared = base is not None and head is not None
    base, head = base or {}, head or {}

    def known(key: str) -> bool:
        return key in config.items or key in head

    # key -> why it is one of the pull request's keys
    keys: dict[str, str] = {}
    own = ([pr.key] if pr.key else []) + branch_keys(pr.branch)
    for key in own:
        keys.setdefault(key, "its own item")
    for path in changes.paths:
        work_file = WORK_FILE.fullmatch(path)
        if work_file:
            keys.setdefault(work_file[1], f"{path} is changed")
        if path.startswith("docs/work/") and path != "docs/work/README.md":
            if not work_file or not known(work_file[1]):
                doubts.append(f"{path!r} is not the work file of a known item")
    if compared:
        for key in sorted(base.keys() | head.keys()):
            if base.get(key) != head.get(key):
                keys.setdefault(key, f"its entry in {WORK_ITEMS} is changed")

    outside = [p for p in changes.paths if not is_document_path(p)]
    if is_work_files_branch(pr.branch) or is_docs_pull(pr.branch, pr.title):
        if outside:
            doubts.append(f"a documentation pull request changes {outside[0]!r} ({len(outside)} file(s) outside docs)")

    def flagged(key: str) -> bool:
        item = config.items.get(key)
        if item is not None and item.security_critical:
            return True
        if head.get(key, {}).get("security_critical", False):
            return True
        return item is None and base.get(key, {}).get("security_critical", False)

    blockers: list[str] = []
    if changes.head_moved:
        blockers.append("the head moved while the changes were read; run again")
    # An item is on `main` before its code: its flag is reviewed and merged there first.
    if pr.key and pr.key not in config.items and (changes.problem or outside):
        what = f"{outside[0]!r} is changed" if outside else "the list of changed files is not complete"
        blockers.append(f"{pr.key} is not an item on main, so only documents may change, but {what}")
    unknown = sorted(k for k in keys if not known(k) and (listed or k in own))
    if unknown:
        blockers.append(f"no such work item in {WORK_ITEMS}: {', '.join(unknown)}")
        doubts.extend(f"{k} is no known item" for k in unknown if listed)

    reasons = [f"{k} is flagged ({why})" for k, why in keys.items() if flagged(k)] + doubts
    item = config.items.get(pr.key or "")
    issue = item.issue if item else head.get(pr.key or "", {}).get("issue")
    return Judgement(
        security_critical=bool(reasons),
        issue=issue,
        reasons=tuple(reasons),
        blockers=tuple(blockers),
        known=bool(pr.key) and known(pr.key or ""),
        head_moved=changes.head_moved,
    )
