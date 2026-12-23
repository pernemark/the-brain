"""Loads the agent configuration (`agents/*.toml`) and answers questions about it. Pure apart from
reading the three files."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KEY = re.compile(r"^M\d{2}-\d+$")
BRANCH_KEY = re.compile(r"^(m\d{2}-\d+)(?:-|$)")
BODY_KEY = re.compile(r"^Work item:[ \t]*(M\d{2}-\d+)[ \t\r]*$", re.I | re.M)
# The Architect's `prepare` pull request: acceptance criteria only, for one or more items
# (`m04-11-work-files`, `m12-1-m12-10-work-files`). It never implements the item it is named after.
WORK_FILES_BRANCH = re.compile(r"^m\d{2}-\d+(?:-m\d{2}-\d+)*-work-files$")
# A documentation pull request: it may name an item (branch key or `Work item:` line) but does not
# implement it. Title `docs(work)`, `docs(status)`, `docs(adr)` or plain `docs`; or a branch that is an
# item key, any slug, then `-work-files` (`m04-4-memory-amendment-work-files`) whose title is not an
# implementation type. An implementation title type always wins over the branch. Used only to decide
# whether a merged pull request merged its item.
DOCS_BRANCH = re.compile(r"^m\d{2}-\d+(?:-[a-z0-9]+)*-work-files$")
DOCS_TITLE = re.compile(r"^docs(?:\((?:work|status|adr)\))?!?:", re.I)
IMPLEMENTATION_TITLE = re.compile(r"^(?:feat|fix|test|refactor|perf|build|ci|chore)(?:\([^)]*\))?!?:", re.I)


@dataclass(frozen=True)
class Item:
    key: str
    lane: str
    title: str
    depends: tuple[str, ...] = ()
    shared: tuple[str, ...] = ()
    security_critical: bool = False
    owner_gate: str | None = None
    issue: int = 0  # the item's GitHub issue; `load` requires a positive, unique one

    @property
    def milestone(self) -> str:
        return self.key.split("-")[0]


@dataclass(frozen=True)
class Role:
    model: str
    parallel: int = 1
    security_critical_model: str | None = None
    pool: str | None = None


@dataclass
class Config:
    milestones: tuple[str, ...]
    roles: dict[str, Role]
    lanes: dict[str, tuple[str, ...]]
    shared: tuple[str, ...]
    held_until_merge: tuple[str, ...]
    concurrent: tuple[str, ...]
    items: dict[str, Item] = field(default_factory=dict)

    def model_for(self, role: str, security_critical: bool = False) -> str:
        r = self.roles[role]
        return (r.security_critical_model or r.model) if security_critical else r.model

    def verdict_models(self, security_critical: bool) -> dict[str, str]:
        """The model class each verdict kind must come from, for the PR's tier."""
        return {
            "Agent": self.model_for("reviewer", security_critical),
            "Security": self.model_for("security-reviewer"),
            "Architect": self.model_for("architect"),
        }

    def dependencies(self, item: Item) -> set[str]:
        """Item keys the item depends on, with whole milestones ("M01") expanded."""
        keys: set[str] = set()
        for dep in item.depends:
            if KEY.match(dep):
                keys.add(dep)
            else:
                keys.update(k for k, other in self.items.items() if other.milestone == dep)
        keys.discard(item.key)
        return keys


def key_from_branch(branch: str) -> str | None:
    """`m02-3-content-store` -> `M02-3`."""
    match = BRANCH_KEY.match(branch.lower())
    return match[1].upper() if match else None


def is_work_files_branch(branch: str) -> bool:
    """`m04-11-work-files` -> True; `m04-11-fetch` or `m02-11-amend-work-files` (an item) -> False."""
    return bool(WORK_FILES_BRANCH.match(branch.lower()))


def is_docs_title(title: str | None) -> bool:
    """`docs(work): ...`, `docs(status): ...`, `docs(adr): ...`, `docs: ...` -> True; `feat(...)` -> False."""
    return bool(DOCS_TITLE.match((title or "").strip()))


def is_docs_pull(branch: str, title: str | None) -> bool:
    """A pull request that changes documentation for an item rather than implementing it: a docs
    title (`DOCS_TITLE`), or a `DOCS_BRANCH` branch without an implementation title. Wider than
    `is_work_files_branch`, which stays exact because the gate and the running-branch scan rely on it."""
    if is_docs_title(title):
        return True
    if IMPLEMENTATION_TITLE.match((title or "").strip()):
        return False
    return bool(DOCS_BRANCH.match(branch.lower()))


def key_for_pull(branch: str, body: str | None) -> str | None:
    """The item key of a pull request: the branch key wins; otherwise a body line that is exactly
    `Work item: <KEY>` (for a branch that cannot carry one, such as the bootstrap PR's). Two lines
    naming different keys are ambiguous and give None; the same key twice is fine."""
    from_branch = key_from_branch(branch)
    if from_branch:
        return from_branch
    keys = {k.upper() for k in BODY_KEY.findall(body or "")}
    return keys.pop() if len(keys) == 1 else None  # two different keys are ambiguous: no key


def paths_overlap(a: str, b: str) -> bool:
    return a == "/" or b == "/" or a.startswith(b) or b.startswith(a)


def lanes_overlap(config: Config, first: str, second: str) -> bool:
    if first == second:
        return True
    return any(paths_overlap(a, b) for a in config.lanes[first] for b in config.lanes[second])


def load(root: Path = ROOT) -> Config:
    def read(name: str) -> dict:
        return tomllib.loads((root / "agents" / name).read_text(encoding="utf-8"))

    models, lanes, work = read("models.toml"), read("lanes.toml"), read("work-items.toml")
    roles = {
        name: Role(
            model=spec["model"],
            parallel=spec.get("parallel", 1),
            security_critical_model=spec.get("security_critical_model"),
            pool=spec.get("pool"),
        )
        for name, spec in models["roles"].items()
    }
    items: dict[str, Item] = {}
    for raw in work.get("item", []):
        item = Item(
            key=raw["key"],
            lane=raw["lane"],
            title=raw["title"],
            depends=tuple(raw.get("depends", ())),
            shared=tuple(raw.get("shared", ())),
            security_critical=raw.get("security_critical", False),
            owner_gate=raw.get("owner_gate"),
            issue=raw.get("issue", 0),
        )
        if item.key in items:
            raise ValueError(f"duplicate work item {item.key}")
        if "issue" not in raw:
            raise ValueError(f"work item {item.key} has no `issue` (its GitHub issue number)")
        if not isinstance(item.issue, int) or isinstance(item.issue, bool) or item.issue < 1:
            raise ValueError(f"work item {item.key}: `issue` must be a positive integer")
        if item.issue in {other.issue for other in items.values()}:
            raise ValueError(f"work item {item.key}: issue #{item.issue} belongs to another item")
        items[item.key] = item
    return Config(
        milestones=tuple(models["scope"]["milestones"]),
        roles=roles,
        lanes={name: tuple(spec["paths"]) for name, spec in lanes["lanes"].items()},
        shared=tuple(lanes.get("shared", ())),
        held_until_merge=tuple(lanes.get("held_until_merge", ())),
        concurrent=tuple(lanes.get("concurrent", ())),
        items=items,
    )
