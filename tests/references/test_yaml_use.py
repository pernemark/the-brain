"""YAML is used in one module and only by name through ``yaml.SafeLoader`` (M09-5 criterion 4).

The check parses every module under ``src/brain`` and resolves ``import yaml`` and
``from yaml import ...`` in any form, so a constructor-running entry point (``yaml.load``,
``safe_load``, a ``C*`` loader, ``add_constructor``) cannot enter unnoticed.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "brain"
ONLY_MODULE = "brain/references/openapi_yaml.py"
ALLOWED = frozenset(
    {
        "yaml.SafeLoader",
        "yaml.YAMLError",
        "yaml.nodes",
        "yaml.nodes.MappingNode",
        "yaml.nodes.ScalarNode",
        "yaml.nodes.SequenceNode",
        "yaml.nodes.Node",
        "yaml.events",
        "yaml.events.AliasEvent",
    }
)


def _dotted(node: ast.expr) -> list[str] | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return [node.id, *reversed(parts)]
    return None


def yaml_problems(sources: dict[str, str]) -> list[str]:
    """Problems in ``sources`` (relative path to text): a ``yaml`` import outside the one module,
    and any ``yaml`` name in it that is not in ``ALLOWED``."""
    problems: list[str] = []
    for path, text in sorted(sources.items()):
        tree = ast.parse(text)
        names: dict[str, str] = {}  # local name -> full dotted name
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "yaml" or alias.name.startswith("yaml."):
                        local = alias.asname or alias.name.split(".")[0]
                        names[local] = alias.name if alias.asname else "yaml"
                        problems += _import_problem(path, alias.name)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if node.level == 0 and (module == "yaml" or module.startswith("yaml.")):
                    problems += _import_problem(path, module)
                    for alias in node.names:
                        full = f"{module}.{alias.name}"
                        names[alias.asname or alias.name] = full
                        if full not in ALLOWED:
                            problems.append(f"{path}: from {module} import {alias.name}")
        if not names:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                chain = _dotted(node)
                if chain is not None and chain[0] in names:
                    full = ".".join([names[chain[0]], *chain[1:]])
                    if full not in ALLOWED:
                        problems.append(f"{path}: {full}")
    return problems


def _import_problem(path: str, module: str) -> list[str]:
    return [] if path == ONLY_MODULE else [f"{path}: imports {module}"]


def used_names(text: str) -> set[str]:
    """The full ``yaml`` names a module uses (attribute chains and ``from`` imports)."""
    tree = ast.parse(text)
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            chain = _dotted(node)
            if chain is not None and chain[0] == "yaml":
                out.add(".".join(chain))
    return out


def test_the_source_tree_uses_yaml_in_one_module_by_allowed_names() -> None:
    sources = {
        path.relative_to(SRC.parent).as_posix(): path.read_text()
        for path in sorted(SRC.rglob("*.py"))
    }
    assert ONLY_MODULE in sources
    assert yaml_problems(sources) == []


def test_the_module_uses_what_the_criterion_lists() -> None:
    text = (SRC / "references" / "openapi_yaml.py").read_text()
    used = used_names(text)
    assert "yaml.SafeLoader" in used
    assert "yaml.YAMLError" in used
    assert "yaml.events.AliasEvent" in used
    assert {name for name in used if name.startswith("yaml.nodes.")} <= {
        "yaml.nodes.MappingNode",
        "yaml.nodes.ScalarNode",
        "yaml.nodes.SequenceNode",
        "yaml.nodes.Node",
    }


def check(body: str, module: str = ONLY_MODULE) -> list[str]:
    return yaml_problems({module: body})


def test_the_allowed_forms_pass() -> None:
    assert check("import yaml\nclass L(yaml.SafeLoader): pass\nx: yaml.nodes.Node\n") == []
    assert check("from yaml import SafeLoader, YAMLError\n") == []
    assert check("import yaml.nodes as n\nx = n.ScalarNode\n") == []
    assert check("from yaml.events import AliasEvent\n") == []


def test_every_dangerous_form_is_reported() -> None:
    bodies = [
        "import yaml\nyaml.load(x)\n",
        "import yaml\nyaml.safe_load(x)\n",
        "import yaml\nyaml.full_load(x)\n",
        "import yaml\nyaml.unsafe_load(x)\n",
        "import yaml\nyaml.load_all(x)\n",
        "import yaml\nyaml.CSafeLoader\n",
        "import yaml\nyaml.Loader\n",
        "from yaml import CLoader\n",
        "from yaml import load\n",
        "import yaml\nyaml.add_constructor('a', f)\n",
        "import yaml\nyaml.add_implicit_resolver('a', r)\n",
        "import yaml as y\ny.safe_load(x)\n",
        "import yaml.cyaml\nyaml.cyaml.CSafeLoader\n",
        "import yaml\nyaml.constructor.SafeConstructor\n",
        "import yaml\nyaml.nodes.Other\n",
        "from yaml import constructor\n",
    ]
    for body in bodies:
        assert check(body), body


def test_an_import_in_another_module_is_reported() -> None:
    for body in ("import yaml\n", "from yaml import SafeLoader\n", "import yaml.nodes\n"):
        problems = check(body, "brain/core/other.py")
        assert any("imports yaml" in problem for problem in problems), body
