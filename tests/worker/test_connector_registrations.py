"""Every connector factory is registered in ``brain.worker.connectors`` (M04-12 criterion 2).

The scan reads ``src/brain/connectors/*/connector.py`` with ``ast`` and never imports it; synthetic
trees in ``tmp_path`` show each rule turning red. Synthetic data only.
"""

from __future__ import annotations

import ast
import importlib
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from uuid import uuid4

import pytest

from brain.core import connector_api
from brain.core.connector_api import RegistryError
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.worker import composition
from tests.worker.registration_scan import (
    connector_entries,
    connector_modules,
    connector_problems,
    module_bindings,
)

REPO = Path(__file__).resolve().parents[2]
SRC_BRAIN = REPO / "src" / "brain"


def test_every_connector_factory_is_registered() -> None:
    assert connector_problems(SRC_BRAIN) == []
    from brain.worker.connectors import CONNECTORS

    modules, problems = connector_entries(SRC_BRAIN / "worker" / "connectors.py", "brain.worker")
    assert problems == []
    assert len(CONNECTORS) == len(modules)
    types = [connector_type for connector_type, _ in CONNECTORS]
    assert types == sorted(set(types)), "entries in alphabetical order of the type, once each"
    for (connector_type, factory), name in zip(CONNECTORS, modules, strict=True):
        module = importlib.import_module(name)
        assert (connector_type, factory) == (module.CONNECTOR_TYPE, module.factory)


def test_web_connector_is_registered() -> None:
    """M04-5 criterion 2: the entry is exactly the web connector's type and factory."""
    from brain.connectors.web import connector as web
    from brain.worker.connectors import CONNECTORS

    assert [entry for entry in CONNECTORS if entry[0] == "web"] == [("web", web.factory)]
    assert connector_modules(SRC_BRAIN)["brain.connectors.web.connector"].has_factory


def test_scanner_never_imports() -> None:
    code = textwrap.dedent(
        """
        import sys
        from pathlib import Path
        from tests.worker.registration_scan import connector_problems, job_scan
        connector_problems(Path("src/brain"))
        job_scan(Path("src/brain"))
        loaded = sorted(m for m in sys.modules if m == "brain" or m.startswith("brain."))
        print(loaded)
        assert not any(m.startswith("brain.connectors") for m in loaded), loaded
        """
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("BRAIN_")}
    env["PYTHONPATH"] = os.pathsep.join([str(REPO), str(REPO / "src")])
    result = subprocess.run(
        [sys.executable, "-I", "-c", f"import sys; sys.path[:0] = {[str(REPO)]}\n{code}"],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip() == "[]"


# --- synthetic trees ---------------------------------------------------------------------------

HEADER = "from brain.core import connector_api\n"


def tree(tmp_path: Path, files: dict[str, str], entries: str = "()") -> Path:
    root = tmp_path / "brain"
    for name, source in files.items():
        path = root / "connectors" / name / "connector.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source))
    registrations = root / "worker" / "connectors.py"
    registrations.parent.mkdir(parents=True, exist_ok=True)
    registrations.write_text(HEADER + textwrap.dedent(entries))
    return root


BOTH = 'CONNECTOR_TYPE = "alpha"\n\ndef factory():\n    return None\n'
ASYNC = 'CONNECTOR_TYPE = "alpha"\n\nasync def factory():\n    return None\n'
TYPE_ONLY = 'CONNECTOR_TYPE = "alpha"\n\nclass AlphaConnector:\n    pass\n'
IMPORTED_TYPE = "from brain.connectors.alpha import CONNECTOR_TYPE\n\ndef factory():\n    pass\n"
FACTORY_ONLY = "def factory():\n    return None\n"
NESTED = 'CONNECTOR_TYPE = "alpha"\n\nclass A:\n    def factory(self):\n        pass\n'
HEAD = 'CONNECTOR_TYPE = "alpha"\n\ndef create():\n    return None\n\n'
ASSIGNED = HEAD + "factory = create\n"
FROM_ALIAS = 'CONNECTOR_TYPE = "alpha"\nfrom .impl import create as factory\n'
IMPORT_ALIAS = 'CONNECTOR_TYPE = "alpha"\nimport pkg.impl as factory\n'
ANNOTATED = HEAD + "factory: ConnectorFactory = create\n"
TRY_BLOCK = (
    'CONNECTOR_TYPE = "alpha"\n'
    "try:\n    factory = make_a\nexcept ImportError:\n    factory = make_b\n"
)
ASSIGNED_NO_TYPE = "def create():\n    return None\n\nfactory = create\n"
TYPE_IN_IF = 'if True:\n    CONNECTOR_TYPE = "alpha"\n\ndef factory():\n    return None\n'
USES_ONLY = (
    'CONNECTOR_TYPE = "alpha"\nprint(factory)\nfactory()\nx.factory = 1\nf(factory=1)\n'
    "del factory\n"
)
STAR_IMPORT = "from .impl import *\n"
REGISTERED = (
    "from brain.connectors.alpha import connector as alpha\n"
    "CONNECTORS = ((alpha.CONNECTOR_TYPE, alpha.factory),)\n"
)


@pytest.mark.parametrize(
    ("source", "entries", "red"),
    [
        pytest.param(BOTH, "CONNECTORS = ()\n", True, id="both-unregistered"),
        pytest.param(ASYNC, "CONNECTORS = ()\n", True, id="async-factory-unregistered"),
        pytest.param(IMPORTED_TYPE, "CONNECTORS = ()\n", True, id="imported-type-unregistered"),
        pytest.param(FACTORY_ONLY, "CONNECTORS = ()\n", True, id="factory-without-type"),
        pytest.param(TYPE_ONLY, "CONNECTORS = ()\n", False, id="type-only"),
        pytest.param(NESTED, "CONNECTORS = ()\n", False, id="factory-not-top-level"),
        pytest.param(BOTH, REGISTERED, False, id="both-registered"),
        pytest.param(ASYNC, REGISTERED, False, id="async-factory-registered"),
        pytest.param(TYPE_ONLY, REGISTERED, True, id="entry-names-module-without-factory"),
        pytest.param(ASSIGNED, "CONNECTORS = ()\n", True, id="assigned-unregistered"),
        pytest.param(ASSIGNED, REGISTERED, False, id="assigned-registered"),
        pytest.param(FROM_ALIAS, "CONNECTORS = ()\n", True, id="from-import-alias"),
        pytest.param(IMPORT_ALIAS, "CONNECTORS = ()\n", True, id="import-alias"),
        pytest.param(ANNOTATED, "CONNECTORS = ()\n", True, id="annotated"),
        pytest.param(TRY_BLOCK, "CONNECTORS = ()\n", True, id="try-block"),
        pytest.param(ASSIGNED_NO_TYPE, "CONNECTORS = ()\n", True, id="assigned-no-type"),
        pytest.param(TYPE_IN_IF, "CONNECTORS = ()\n", True, id="type-in-if"),
        pytest.param(USES_ONLY, "CONNECTORS = ()\n", False, id="uses-only"),
        pytest.param(STAR_IMPORT, "CONNECTORS = ()\n", True, id="star-import"),
    ],
)
def test_the_scan_on_synthetic_trees(tmp_path: Path, source: str, entries: str, red: bool) -> None:
    root = tree(tmp_path, {"alpha": source}, entries)
    assert bool(connector_problems(root)) is red


def test_the_reasons_of_the_new_cases(tmp_path: Path) -> None:
    def reasons(source: str) -> list[str]:
        return connector_problems(
            tree(tmp_path / uuid4().hex, {"alpha": source}, "CONNECTORS = ()\n")
        )

    assert "not registered" in reasons(ASSIGNED)[0]
    assert "but not CONNECTOR_TYPE" in reasons(ASSIGNED_NO_TYPE)[0]
    assert "star import" in reasons(STAR_IMPORT)[0]
    assert "not registered" in reasons(TYPE_IN_IF)[0]


BINDINGS = [
    "{n} = 1",
    "type {n} = int",
    "def f(a=({n} := 1)): pass",
    "def f(*, a=({n} := 1)): pass",
    "@({n} := dec)\ndef f(): pass",
    "class C(({n} := Base)): pass",
    "{n}: int = 1",
    "{n} += 1",
    "a, {n} = 1, 2",
    "[a, ({n}, b)] = x",
    "a, *{n} = x",
    "def {n}(): pass",
    "async def {n}(): pass",
    "class {n}: pass",
    "import pkg as {n}",
    "import {n}",
    "from m import {n}",
    "from m import create as {n}",
    "(y := 1) and ({n} := 2)",
    "if (({n} := 3)): pass",
    "for {n} in x: pass",
    "with open('f') as {n}: pass",
    "try:\n    pass\nexcept E as {n}:\n    pass",
    "if c:\n    pass\nelse:\n    {n} = 1",
    "try:\n    pass\nfinally:\n    {n} = 1",
    "while c:\n    {n} = 1\n    break",
    "match x:\n    case [{n}]:\n        pass",
]
NOT_BINDINGS = [
    "print({n})",
    "{n}()",
    "x.{n} = 1",
    "x[{n}] = 1",
    "f({n}=1)",
    "{n}: int",
    "del {n}",
    "def f():\n    {n} = 1",
    "class C:\n    {n} = 1",
    "class C:\n    def {n}(self): pass",
    "g = lambda: ({n} := 1)",
    "import {n}.sub as other",
]


@pytest.mark.parametrize("name", ["factory", "CONNECTOR_TYPE"])
def test_binding_rule_is_shared_by_both_names(name: str) -> None:
    """One helper decides both names: the same statements bind each of them."""
    for form in BINDINGS:
        assert name in module_bindings(ast.parse(form.format(n=name)).body).names, form
    for form in NOT_BINDINGS:
        assert name not in module_bindings(ast.parse(form.format(n=name)).body).names, form
    assert module_bindings(ast.parse("from m import *").body).star
    assert not module_bindings(ast.parse("from m import a").body).star


@pytest.mark.parametrize(
    "entries",
    [
        pytest.param(
            "from brain.connectors.ghost import connector as ghost\n"
            "CONNECTORS = ((ghost.CONNECTOR_TYPE, ghost.factory),)\n",
            id="missing-module",
        ),
        pytest.param("CONNECTORS = tuple()\n", id="not-a-literal-tuple"),
        pytest.param("", id="no-assignment"),
        pytest.param(
            "import brain.connectors.alpha.connector as a\n"
            "from brain.connectors.beta import connector as b\n"
            "CONNECTORS = ((a.CONNECTOR_TYPE, b.factory),)\n",
            id="type-and-factory-of-two-modules",
        ),
        pytest.param(REGISTERED + "CONNECTORS = CONNECTORS + CONNECTORS\n", id="assigned-twice"),
        pytest.param(
            REGISTERED.replace("),)", "), (alpha.CONNECTOR_TYPE, alpha.factory))"),
            id="registered-twice",
        ),
    ],
)
def test_a_bad_entry_is_red(tmp_path: Path, entries: str) -> None:
    root = tree(tmp_path, {"alpha": BOTH, "beta": BOTH.replace("alpha", "beta")}, entries)
    assert connector_problems(root)


def test_both_import_forms_name_the_module(tmp_path: Path) -> None:
    entries = (
        "import brain.connectors.alpha.connector\n"
        "import brain.connectors.beta.connector as beta\n"
        "CONNECTORS = (\n"
        "    (brain.connectors.alpha.connector.CONNECTOR_TYPE,"
        " brain.connectors.alpha.connector.factory),\n"
        "    (beta.CONNECTOR_TYPE, beta.factory),\n"
        ")\n"
    )
    root = tree(tmp_path, {"alpha": BOTH, "beta": BOTH.replace("alpha", "beta")}, entries)
    assert connector_problems(root) == []


# --- register_connectors -----------------------------------------------------------------------


def fake(connector_type: str) -> connector_api.ConnectorFactory:
    connector = FakeConnector(
        FakeBackend(),
        connector_type=connector_type,
        principal_namespaces=frozenset({connector_type}),
    )
    return lambda: connector


def test_register_connectors_registers_each_entry_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = f"wa{uuid4().hex[:8]}", f"wb{uuid4().hex[:8]}"
    calls: list[str] = []
    real = connector_api.register

    def recording(connector_type: str, factory: connector_api.ConnectorFactory) -> None:
        calls.append(connector_type)
        real(connector_type, factory)

    monkeypatch.setattr(connector_api, "register", recording)
    composition.register_connectors(((second, fake(second)), (first, fake(first))))
    assert calls == [second, first]
    assert {first, second} <= connector_api.registered_types()


def test_a_duplicate_type_raises_the_core_error_unchanged() -> None:
    name = f"wd{uuid4().hex[:8]}"
    with pytest.raises(RegistryError, match="already registered"):
        composition.register_connectors(((name, fake(name)), (name, fake(name))))
