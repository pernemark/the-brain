"""Every pipeline job kind is registered in ``brain.worker.registry`` (M04-12 criterion 3).

The scan reads ``src/brain`` with ``ast``; ``job_handlers`` is then called with a fake ``Env`` whose
connection provider refuses to connect, so building is shown to open nothing. Synthetic trees in
``tmp_path`` show each rule turning red. Synthetic data only.
"""

from __future__ import annotations

import contextlib
import textwrap
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from brain.config import Settings
from brain.core import engine, job_registry
from brain.core.engine_env import Env
from brain.testing.fake_content_store import FakeContentStore
from brain.worker import registry
from tests.worker.registration_scan import NOT_SCANNED, job_scan

SRC_BRAIN = Path(__file__).resolve().parents[2] / "src" / "brain"


@contextlib.asynccontextmanager
async def no_connection() -> AsyncIterator[Any]:
    raise AssertionError("building the job handlers opened a database connection")
    yield  # pragma: no cover


def fake_env() -> Env:
    return Env(
        Settings(), no_connection, FakeContentStore(no_connection), lambda: datetime.now(UTC)
    )


@pytest.mark.anyio
async def test_every_pipeline_kind_is_registered() -> None:
    scan = job_scan(SRC_BRAIN)
    assert scan.problems == []
    env = fake_env()
    async with contextlib.AsyncExitStack() as resources:
        result = await registry.job_handlers(env, resources)
        assert {entry.kind for entry in result} == set(scan.kinds.values())
        assert len(result) == len(scan.kinds)
        job_registry.build(engine.handlers(env), result)


# --- synthetic trees ---------------------------------------------------------------------------

REGISTRY_HEADER = "from brain.core.job_registry import JobHandler\n"
SCANNED = ("core", "extraction", "search", "relationships", "references", "operations", "api")


def tree(tmp_path: Path, modules: dict[str, str], registry_source: str = "") -> Path:
    root = tmp_path / "brain"
    for name, source in modules.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source))
    path = root / "worker" / "registry.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(REGISTRY_HEADER + textwrap.dedent(registry_source))
    return root


KIND = 'JOB_KIND = "extract"\nJOB_AFTER = "run"\n'


@pytest.mark.parametrize("package", SCANNED)
def test_a_kind_that_is_not_imported_is_red(tmp_path: Path, package: str) -> None:
    root = tree(tmp_path, {f"{package}/sub/extract_job.py": KIND})
    assert job_scan(root).problems


@pytest.mark.parametrize("package", SCANNED)
def test_a_kind_that_is_registered_is_green(tmp_path: Path, package: str) -> None:
    uses = (
        f"from brain.{package}.sub import extract_job\n"
        "def build():\n    return extract_job.JOB_KIND, extract_job.JOB_AFTER\n"
    )
    root = tree(tmp_path, {f"{package}/sub/extract_job.py": KIND}, uses)
    scan = job_scan(root)
    assert scan.problems == []
    assert scan.kinds == {f"brain.{package}.sub.extract_job": "extract"}


@pytest.mark.parametrize("package", NOT_SCANNED)
def test_a_kind_outside_the_pipeline_packages_is_not_required(tmp_path: Path, package: str) -> None:
    root = tree(tmp_path, {f"{package}/extract_job.py": KIND})
    assert job_scan(root).problems == []


@pytest.mark.parametrize(
    ("modules", "uses"),
    [
        pytest.param(
            {"search/plain.py": "OTHER = 1\n"},
            "from brain.search import plain\nKINDS = (plain.JOB_KIND,)\n",
            id="import-of-a-module-without-job-kind",
        ),
        pytest.param(
            {"search/plain.py": "OTHER = 1\n"},
            "from brain.search.plain import JOB_KIND\n",
            id="name-import-of-a-module-without-job-kind",
        ),
        pytest.param(
            {"search/index_job.py": KIND},
            "from brain.search import index_job\nKINDS = (index_job,)\n",
            id="imported-but-job-kind-unused",
        ),
        pytest.param(
            {"search/index_job.py": "JOB_KIND = PREFIX + 'x'\n"},
            "from brain.search import index_job\nKINDS = (index_job.JOB_KIND,)\n",
            id="job-kind-not-a-literal",
        ),
    ],
)
def test_a_bad_registry_is_red(tmp_path: Path, modules: dict[str, str], uses: str) -> None:
    assert job_scan(tree(tmp_path, modules, uses)).problems


def test_every_import_form_names_the_module(tmp_path: Path) -> None:
    modules = {
        "extraction/a.py": KIND,
        "search/b.py": 'JOB_KIND: str = "index"\n',
        "relationships/c.py": 'JOB_KIND = "link"\n',
    }
    uses = (
        "import brain.extraction.a\n"
        "import brain.search.b as b\n"
        "from brain.relationships.c import JOB_KIND as LINK\n"
        "KINDS = (brain.extraction.a.JOB_KIND, b.JOB_KIND, LINK)\n"
    )
    scan = job_scan(tree(tmp_path, modules, uses))
    assert scan.problems == []
    assert set(scan.kinds.values()) == {"extract", "index", "link"}
