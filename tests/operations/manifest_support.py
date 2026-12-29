"""Reads ``deploy/`` as ``kubectl kustomize`` would, for the manifest tests (M12-11).

It applies only what the overlays use: ``resources`` (files and other kustomizations),
``configMapGenerator`` of files without a name hash, and ``patches`` of JSON 6902 ``add`` and
``replace`` operations with a target ``kind`` and ``name`` (regular expressions, matched whole).
Anything else in a kustomization is an error, so a new feature cannot be passed over. The
pull request compares the result with the real tool."""

from __future__ import annotations

import copy
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
DEPLOY = REPO / "deploy"
OVERLAYS = ("kubernetes", "openshift")
POD_KINDS = ("Deployment", "Job", "CronJob", "Pod")

Obj = dict[str, Any]


def documents(path: Path) -> list[Obj]:
    return [each for each in yaml.safe_load_all(path.read_text()) if each]


def _generated(directory: Path, kustomization: Obj, generator: Obj) -> Obj:
    options = {**kustomization.get("generatorOptions", {}), **generator.get("options", {})}
    assert set(generator) <= {"name", "files", "options"}, generator
    assert options.pop("disableNameSuffixHash") is True
    labels = options.pop("labels", {})
    assert not options, options
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": generator["name"], "labels": labels},
        "data": {name: (directory / name).read_text() for name in generator["files"]},
    }


def _patch(objects: list[Obj], patch: Obj) -> None:
    target = patch["target"]
    assert set(patch) == {"target", "patch"}, patch
    assert set(target) <= {"kind", "name"}, patch
    matched = [
        each
        for each in objects
        if re.fullmatch(target.get("kind", ".*"), each["kind"])
        and re.fullmatch(target.get("name", ".*"), each["metadata"]["name"])
    ]
    assert matched, f"a patch without a target: {target}"
    for each in matched:
        for operation in yaml.safe_load(patch["patch"]):
            assert operation["op"] in ("add", "replace"), operation
            *path, last = operation["path"].removeprefix("/").split("/")
            node: Any = each
            for part in path:
                node = node[int(part)] if isinstance(node, list) else node[part]
            key = int(last) if isinstance(node, list) else last
            assert operation["op"] == "add" or node[key] is not None
            node[key] = copy.deepcopy(operation["value"])


def build(directory: Path) -> list[Obj]:
    """The objects of the kustomization in ``directory``."""
    kustomization = yaml.safe_load((directory / "kustomization.yaml").read_text())
    known = {
        "apiVersion",
        "kind",
        "resources",
        "configMapGenerator",
        "generatorOptions",
        "patches",
    }
    assert set(kustomization) <= known, set(kustomization) - known
    objects: list[Obj] = []
    for resource in kustomization.get("resources", []):
        path = (directory / resource).resolve()
        objects += build(path) if path.is_dir() else documents(path)
    objects += [
        _generated(directory, kustomization, each)
        for each in kustomization.get("configMapGenerator", [])
    ]
    for patch in kustomization.get("patches", []):
        _patch(objects, patch)
    return objects


def overlay(name: str) -> list[Obj]:
    return build(DEPLOY / name)


def installed(name: str) -> list[Obj]:
    """The overlay and the operator pod: everything that can run in the namespace."""
    return overlay(name) + build(DEPLOY / "tools")


def pod_spec(obj: Obj) -> Obj:
    if obj["kind"] == "Pod":
        return dict(obj["spec"])
    spec = obj["spec"]["jobTemplate"]["spec"] if obj["kind"] == "CronJob" else obj["spec"]
    return dict(spec["template"]["spec"])


def pod_labels(obj: Obj) -> dict[str, str]:
    if obj["kind"] == "Pod":
        return dict(obj["metadata"]["labels"])
    spec = obj["spec"]["jobTemplate"]["spec"] if obj["kind"] == "CronJob" else obj["spec"]
    return dict(spec["template"]["metadata"]["labels"])


WINDOW = {
    "name": "BRAIN_PURGE_RETENTION_SECONDS",
    "valueFrom": {
        "configMapKeyRef": {
            "name": "brain-purge",
            "key": "BRAIN_PURGE_RETENTION_SECONDS",
            "optional": True,
        }
    },
}
"""The one setting that a process takes by itself from a ConfigMap of another: the purge's window,
which the console and the gauge of the metrics show (``docs/work/M13-25.md``
decision 3). The rest of that ConfigMap, its database user among it, is none of theirs."""


def pods(objects: list[Obj]) -> dict[str, Obj]:
    """The pod of each process, by its component."""
    found: dict[str, Obj] = {}
    for obj in objects:
        if obj["kind"] in POD_KINDS:
            component = pod_labels(obj)["app.kubernetes.io/component"]
            assert component not in found, component
            found[component] = obj
    return found


def containers(spec: Obj) -> Iterator[Obj]:
    yield from spec.get("initContainers", [])
    yield from spec["containers"]


def container(objects: list[Obj], component: str, name: str | None = None) -> Obj:
    found = {each["name"]: each for each in containers(pod_spec(pods(objects)[component]))}
    return dict(found[name or component])


def config_maps(objects: list[Obj]) -> dict[str, dict[str, str]]:
    return {
        each["metadata"]["name"]: each.get("data", {})
        for each in objects
        if each["kind"] == "ConfigMap"
    }


def environment(objects: list[Obj], component: str) -> dict[str, str]:
    """The variables that the ConfigMaps give the process (the same for each of its containers
    that runs the platform)."""
    maps = config_maps(objects)
    found: dict[str, str] = {}
    for each in containers(pod_spec(pods(objects)[component])):
        for source in each.get("envFrom", []):
            found.update(maps[source["configMapRef"]["name"]])
    return found


def secret_sources(spec: Obj) -> dict[str, tuple[str, ...]]:
    """The Secrets mounted at ``/run/secrets``: name to keys, ``()`` for every key."""
    for volume in spec.get("volumes", []):
        if volume["name"] == "secrets":
            return {
                source["secret"]["name"]: tuple(
                    item["key"] for item in source["secret"].get("items", [])
                )
                for source in volume["projected"]["sources"]
            }
    return {}


def table(readme: str, heading: str) -> list[list[str]]:
    """The rows of the first table under ``heading`` in a Markdown text."""
    body = readme.split(f"\n{heading}\n", 1)[1]
    rows: list[list[str]] = []
    for line in body.splitlines():
        if line.startswith("|"):
            rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
        elif rows:
            break
    return rows[2:]
