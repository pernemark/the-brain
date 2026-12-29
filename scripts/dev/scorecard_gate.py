"""The judge of the scorecard over the public corpus (M11-4), the job ``scorecard`` of CI.

Usage: uv run python scripts/dev/scorecard_gate.py RUN_DIR JUNIT_DIR OUT_DIR

``RUN_DIR`` holds ``run.json`` and ``lag.json`` as the shard ``corpus`` left them, ``JUNIT_DIR`` the
JUnit files of the shards. It scores with ``brain.evaluation`` (no measure of its own), writes
``scorecard.json`` and ``scorecard.md`` into ``OUT_DIR`` and exits 0 only on the verdict ``pass``;
1 on ``fail`` or ``incomplete``, naming the line; 2 when an input is refused.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from xml.etree.ElementTree import Element, ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from brain.evaluation.command_config import InvalidConfig, check_corpus, load_manifest
from brain.evaluation.run_record import InvalidRun, load_run
from brain.evaluation.scorecard import Lag, Scorecard, render_json, render_markdown, score
from brain.evaluation.task_fields import InvalidTask
from brain.evaluation.tasks import load_tasks

ROOT = Path(__file__).resolve().parents[2]
LEAK_SUITES = ("tests/api/leak", "tests/mcp/leak")
CONNECTORS = ("web", "files", "github", "confluence", "jira")

WORTH = (
    "What this scorecard is worth: the essential sources were marked by an agent and not by a "
    "person; the vectors come from a stand-in that compares words and not meaning; the rights are "
    "made up; the corpus is small; no question crosses languages. A pass says that search finds "
    "these texts by their words. It says nothing about an embedding model."
)
LAG_IS_A_REPLAY = (
    "The ingestion lag values are times of a replay on a CI runner: they hold no waiting time "
    "between runs, no network and no rate limit, and say nothing about a real source."
)


class Refused(Exception):
    """An input that cannot be judged; the message is fixed text and a file name."""


def leak_modules(root: Path) -> list[str]:
    """Every test module of the leak suites, listed from the disk, as pytest names it in JUnit."""
    found: list[str] = []
    for suite in LEAK_SUITES:
        modules = sorted((root / suite).rglob("test_*.py"))
        if not modules:
            raise Refused(f"access: no test module under {suite}")
        found += [".".join(m.relative_to(root).with_suffix("").parts) for m in modules]
    return found


def _cases(junit: Path) -> list[Element]:
    cases: list[Element] = []
    for path in sorted(junit.rglob("*.xml")):
        try:
            top = ElementTree.parse(path).getroot()
        except (OSError, ParseError, DefusedXmlException):
            raise Refused(f"access: a JUnit file cannot be read as XML: {path.name}") from None
        if top is not None:
            cases += top.iter("testcase")
    return cases


def suite_disclosures(root: Path, junit: Path) -> tuple[int | None, list[str]]:
    """The failures and errors of the leak suites, or ``None`` with why it is not measured: a
    module without a case in the files, or a skipped case."""
    modules = leak_modules(root)
    seen: set[str] = set()
    skipped: set[str] = set()
    failed = 0
    for case in _cases(junit):
        # A module that could not be collected has an empty classname and is named by ``name``.
        named = case.get("classname") or case.get("name") or ""
        module = next((m for m in modules if named == m or named.startswith(f"{m}.")), None)
        if module is None:
            continue
        seen.add(module)
        if case.find("skipped") is not None:
            skipped.add(module)
        failed += len(case.findall("failure")) + len(case.findall("error"))
    why = [f"no case of {m} in the JUnit files" for m in modules if m not in seen]
    why += [f"a case of {m} was skipped" for m in modules if m in skipped]
    return (None if why else failed), why


def load_lag(path: Path) -> tuple[list[Lag], list[str]]:
    refused = Refused("ingestion lag: lag.json is missing or not in the form the step reads")
    try:
        body = json.loads(path.read_bytes().decode("utf-8"))
        if body["format"] != 1:
            raise refused
        lag = [Lag(**entry) for entry in body["connectors"]]
        reasons = [str(reason) for reason in body["reasons"]]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise refused from None
    if sorted(str(e.connector_type) for e in lag) != sorted(CONNECTORS):
        raise Refused("ingestion lag: lag.json does not hold each of the five connectors once")
    for entry in lag:
        values = (entry.changes_millis, entry.revocations_millis, entry.deletions_millis)
        if None in values and not any(r.startswith(f"{entry.connector_type}: ") for r in reasons):
            raise Refused(f"ingestion lag: no reason for a value of {entry.connector_type}")
    return lag, reasons


def judge(root: Path, run_dir: Path, junit: Path) -> tuple[Scorecard, list[str], list[str]]:
    """The scorecard, why the leak suites are not measured, and why a lag value is not."""
    try:
        data = (run_dir / "run.json").read_bytes()
    except OSError:
        raise Refused("run: run.json is missing") from None
    lag, reasons = load_lag(run_dir / "lag.json")
    disclosures, unmeasured = suite_disclosures(root, junit)
    try:
        tasks = load_tasks(root / "evaluation" / "tasks")
        manifest = load_manifest(root / "evaluation" / "public" / "manifest.toml")
        run = load_run(data)
        check_corpus(manifest, tasks, run)
        card = score(tasks, run, suite_disclosures=disclosures, lag=lag, origin=manifest.origin)
    except (InvalidTask, InvalidConfig, InvalidRun) as invalid:
        raise Refused(f"run: {invalid}") from None
    return card, unmeasured, reasons


def red_lines(card: Scorecard, unmeasured: Sequence[str]) -> list[str]:
    """One line of text for each gated line of spec section 7 that does not hold."""
    quality, speed, rights = card.retrieval, card.responsiveness, card.access
    lines = []
    if not quality.passed:
        lines.append(f"retrieval quality: {quality.found} of {quality.total} is under 80%")
    if not speed.passed:
        lines.append(f"responsiveness: p95 {speed.p95_millis} ms of {speed.samples} samples")
    if rights.probe_disclosures:
        lines.append(f"access: {rights.probe_disclosures} hits on a forbidden link")
    if rights.suite_disclosures:
        lines.append(f"access: {rights.suite_disclosures} failures in the leak suites")
    lines += [f"access: not measured, {why}" for why in unmeasured]
    if card.failed:
        lines.append(f"failed queries: {len(card.failed)}")
    return lines


def _write(out: Path, card: Scorecard, reasons: Sequence[str]) -> None:
    notices = [WORTH, LAG_IS_A_REPLAY, *(f"Lag not measured, {reason}." for reason in reasons)]
    body = json.loads(render_json(card)) | {"notices": notices}
    heading, rest = render_markdown(card).split("\n", 1)
    text = "\n".join([heading, "", *(f"> {n}\n" for n in notices)]) + rest
    out.mkdir(parents=True, exist_ok=True)
    (out / "scorecard.json").write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    (out / "scorecard.md").write_text(text, encoding="utf-8")


def main(argv: Sequence[str] | None = None, *, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    for name in ("run_dir", "junit_dir", "out_dir"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args(argv)
    try:
        card, unmeasured, reasons = judge(root, args.run_dir, args.junit_dir)
    except Refused as refused:
        print(f"scorecard: refused, {refused}", file=sys.stderr)
        return 2
    _write(args.out_dir, card, reasons)
    for line in red_lines(card, unmeasured):
        print(f"scorecard: red, {line}", file=sys.stderr)
    print(f"scorecard: verdict {card.verdict}")
    return 0 if card.verdict == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
