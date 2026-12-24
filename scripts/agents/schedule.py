#!/usr/bin/env python3
"""What the Orchestrator does next (ADR 0002). `plan()` is pure; `main()` reads GitHub.

    python3 scripts/agents/schedule.py --available opus,sonnet,haiku
    python3 scripts/agents/schedule.py --state state.json     # saved state, for reports and tests

Each output line is one action: fix, review, security-review, integration-review, merge, prepare,
start, or an informational `wait` / `waiting`. `nothing to start` means no action needs an agent.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agentlib import Config, Item, lanes_overlap, load, paths_overlap
from ghstate import State, default_repo, load_state
from reviews import PR, merge_blockers, merge_warnings, required_kinds
from touched import judge

WORK = ("fix", "review", "security-review", "integration-review", "merge", "prepare", "start")


def _held_shared(config: Config, item: Item, pr: PR | None) -> set[str]:
    """Shared files a running item holds: all it declares until its PR is open, then only the
    `held_until_merge` ones. `concurrent` files are never held."""
    declared = {f for f in item.shared if f not in config.concurrent}
    return declared if pr is None else {f for f in declared if f in config.held_until_merge}


def _conflict(held: set[str], wanted: set[str]) -> bool:
    return any(paths_overlap(a, b) for a in held for b in wanted)


def plan(config: Config, state: State, available: set[str] | None = None) -> list[str]:
    def usable(model: str) -> bool:
        return available is None or model.casefold() in {m.casefold() for m in available}

    def gated(line: str, model: str, key: str) -> str:
        return line if usable(model) else f"waiting {key} model {model} unavailable"

    lines: list[str] = []
    prs = {pr.key: pr for pr in state.open_prs if pr.key}
    for pr in sorted(state.open_prs, key=lambda p: p.number):
        judged = judge(config, pr)
        key = pr.key or ""
        if not judged.known:
            lines.append(f"wait PR#{pr.number}: branch `{pr.branch}` matches no work item")
            continue
        sc, head = judged.security_critical, pr.head
        models = config.verdict_models(sc)
        tag = f"PR#{pr.number} {key} sha={head}"
        if judged.head_moved:
            lines.append(f"wait {tag} head moved while reading")
            continue
        problem = pr.issue_check(judged.issue).problem
        if pr.fails() or pr.checks_state() == "red" or problem:
            why = "review FAIL" if pr.fails() else "check failed" if pr.checks_state() == "red" else ""
            if problem:
                fix = "edit the pull request body, no new commit needed"
                why = f"{why}; {problem} ({fix})" if why else f"{problem} ({fix})"
            dev = config.model_for("developer", sc)
            lines.append(gated(f"fix {tag} model={dev} reason={why}", dev, key))
        elif pr.checks_state() == "pending":
            lines.append(f"wait {tag} ci pending")
        else:
            todo = [k for k in ("Agent", "Security") if k in required_kinds(sc) and not pr.passes(k, models[k])]
            for kind in todo:
                verb = "review" if kind == "Agent" else "security-review"
                lines.append(gated(f"{verb} {tag} model={models[kind]}", models[kind], key))
            if not todo and not pr.passes("Architect", models["Architect"]):
                lines.append(
                    gated(f"integration-review {tag} model={models['Architect']}", models["Architect"], key)
                )
            elif not todo and judged.blockers:
                lines.append(f"wait {tag} {'; '.join(judged.blockers)}")
            elif not todo and not merge_blockers(pr, sc, models, item_issue=judged.issue):
                warnings = merge_warnings(pr, judged.issue)
                lines.append(f"merge {tag}" + "".join(f" warning={w!r}" for w in warnings))

    running = {k for k in (*prs, *state.branches) if k not in state.merged}
    claimed_lanes = [config.items[k].lane for k in running if k in config.items]
    blocked_lanes = {config.items[k].lane for k, pr in prs.items() if k in config.items and (pr.fails() or pr.checks_state() == "red")}
    held: set[str] = set()
    for k in running:
        if k in config.items:
            held |= _held_shared(config, config.items[k], prs.get(k))
    developers = len([k for k in running if k in config.items])
    cap = config.roles["developer"].parallel
    architect = config.model_for("architect")

    for item in config.items.values():
        if item.key in state.merged or item.key in running or item.milestone not in config.milestones:
            continue
        if not config.dependencies(item) <= state.merged:
            continue
        if item.owner_gate:
            lines.append(f"waiting {item.key} owner gate: {item.owner_gate}")
            continue
        if item.key not in state.prepared:
            lines.append(gated(f"prepare {item.key} model={architect}", architect, item.key))
            continue
        model = config.model_for("developer", item.security_critical)
        wanted = {f for f in item.shared if f not in config.concurrent}
        if (
            developers >= cap
            or item.lane in blocked_lanes
            or any(lanes_overlap(config, item.lane, lane) for lane in claimed_lanes)
            or _conflict(held, wanted)
        ):
            continue
        lines.append(
            gated(f"start {item.key} model={model} lane={item.lane} shared={','.join(sorted(wanted)) or '-'} issue=#{item.issue}", model, item.key)
        )
        claimed_lanes.append(item.lane)
        held |= wanted
        developers += 1

    if not any(line.split()[0] in WORK for line in lines):
        lines.append("nothing to start")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--repo", default=None)
    parser.add_argument("--available", help="comma-separated models the Orchestrator can spawn")
    args = parser.parse_args(argv)
    available = {m.strip() for m in args.available.split(",") if m.strip()} if args.available else None
    state = load_state(args.repo or default_repo())
    print("\n".join(plan(load(), state, available)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
