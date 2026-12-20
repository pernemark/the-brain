"""Dependency audit: pip-audit over the locked set, minus advisories in audit-allowlist.toml.

Fails closed: any advisory not allowlisted, any malformed allowlist entry and any error while
exporting or auditing (for example the advisory service being unreachable) exits non-zero.

Usage: uv run python scripts/dev/audit.py [--allowlist PATH] [--check-only]
"""

from __future__ import annotations

import argparse
import datetime
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

DEFAULT_ALLOWLIST = Path(__file__).resolve().parents[2] / "audit-allowlist.toml"
REQUIRED_FIELDS = ("id", "date", "reason")


def load_allowlist(path: Path) -> list[str]:
    """Return the allowlisted advisory ids, or raise ValueError describing every bad entry."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    entries = data.get("allow", [])
    if not isinstance(entries, list):
        raise ValueError("'allow' must be an array of tables ([[allow]])")
    problems: list[str] = []
    ids: list[str] = []
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            problems.append(f"entry {index}: not a table")
            continue
        for field in REQUIRED_FIELDS:
            value = entry.get(field)
            if field == "date" and isinstance(value, datetime.date):
                continue  # an unquoted TOML date
            if not isinstance(value, str) or not value.strip():
                problems.append(f"entry {index}: missing or empty '{field}'")
        date = entry.get("date")
        if isinstance(date, str) and date.strip():
            try:
                datetime.date.fromisoformat(date)
            except ValueError:
                problems.append(f"entry {index}: 'date' is not an ISO date (YYYY-MM-DD)")
        advisory = entry.get("id")
        if isinstance(advisory, str) and advisory.strip():
            ids.append(advisory.strip())
    if problems:
        raise ValueError("; ".join(problems))
    return ids


def run_audit(allowed: list[str]) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        requirements = Path(tmp) / "requirements.txt"
        export = subprocess.run(
            [
                "uv",
                "export",
                "--locked",
                "--no-emit-project",
                "--quiet",
                "--format",
                "requirements-txt",
                "--output-file",
                str(requirements),
            ],
            check=False,
        )
        if export.returncode != 0:
            print("audit: uv export failed", file=sys.stderr)
            return 1
        command = ["pip-audit", "--requirement", str(requirements), "--no-deps", "--disable-pip"]
        for advisory in allowed:
            command += ["--ignore-vuln", advisory]
        return subprocess.run(command, check=False).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allowlist", type=Path, default=DEFAULT_ALLOWLIST)
    parser.add_argument("--check-only", action="store_true", help="only validate the allowlist")
    args = parser.parse_args()
    try:
        allowed = load_allowlist(args.allowlist)
    except (OSError, ValueError) as error:  # tomllib.TOMLDecodeError is a ValueError
        print(f"audit: invalid allowlist {args.allowlist}: {error}", file=sys.stderr)
        return 1
    if args.check_only:
        print(f"audit: allowlist ok ({len(allowed)} entries)")
        return 0
    return run_audit(allowed)


if __name__ == "__main__":
    sys.exit(main())
