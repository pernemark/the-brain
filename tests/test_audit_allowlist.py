import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "dev" / "audit.py"
REPO_ALLOWLIST = Path(__file__).resolve().parents[1] / "audit-allowlist.toml"


def check(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--check-only", "--allowlist", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_repository_allowlist_is_valid() -> None:
    assert check(REPO_ALLOWLIST).returncode == 0


def test_complete_entry_is_accepted(tmp_path: Path) -> None:
    path = tmp_path / "allow.toml"
    path.write_text('[[allow]]\nid = "GHSA-aaaa-bbbb-cccc"\ndate = "2026-01-31"\nreason = "x"\n')
    assert check(path).returncode == 0


@pytest.mark.parametrize(
    "body",
    [
        '[[allow]]\ndate = "2026-01-31"\nreason = "x"\n',
        '[[allow]]\nid = "GHSA-aaaa-bbbb-cccc"\nreason = "x"\n',
        '[[allow]]\nid = "GHSA-aaaa-bbbb-cccc"\ndate = "2026-01-31"\n',
        '[[allow]]\nid = "GHSA-aaaa-bbbb-cccc"\ndate = "2026-01-31"\nreason = "  "\n',
        '[[allow]]\nid = "GHSA-aaaa-bbbb-cccc"\ndate = "soon"\nreason = "x"\n',
        "[[allow]\n",
    ],
)
def test_incomplete_entry_fails(tmp_path: Path, body: str) -> None:
    path = tmp_path / "allow.toml"
    path.write_text(body)
    assert check(path).returncode == 1
