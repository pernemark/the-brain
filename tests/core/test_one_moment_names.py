"""Who may claim what the contract kit cannot see (``docs/work/M12-99.md`` decisions 6 and 9).

The kit cannot see how a connector read the source, nor how many requests an answer took. So two
claims are named here, and another name needs the word of an Architect review:

* the connector types whose evidence ever says ``at_one_moment`` (M12-104 adds the web, M05-24
  GitHub, M12-105 the file share);
* the connector types whose kit scenario declares ``one_answer`` (the web, since M12-100).
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def naming(directory: Path, word: str) -> set[str]:
    """The connector packages under ``directory`` with a module that holds ``word``."""
    return {
        path.relative_to(directory).parts[0]
        for path in directory.rglob("*.py")
        if word in path.read_text(encoding="utf-8")
    }


def test_the_connector_types_that_say_at_one_moment() -> None:
    assert naming(ROOT / "src/brain/connectors", "at_one_moment") == {"files", "github", "web"}


def test_the_connector_types_that_declare_one_answer() -> None:
    assert naming(ROOT / "src/brain/connectors", "one_answer") == set()
    assert naming(ROOT / "tests/connectors", "one_answer") == {"web"}


def test_a_name_would_be_seen(tmp_path: Path) -> None:
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "x.py").write_text("PermissionEvidence(p, t, at_one_moment=True)\n")
    assert naming(tmp_path, "at_one_moment") == {"web"}
