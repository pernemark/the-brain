"""What the manifests wire together (M12-11): services to pods, addresses inside the namespace to
services, the verified database connection, and the README's example overlays, which build."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from tests.operations.manifest_support import (
    DEPLOY,
    OVERLAYS,
    build,
    config_maps,
    containers,
    environment,
    installed,
    pod_labels,
    pod_spec,
    pods,
    secret_sources,
)

README = (DEPLOY / "README.md").read_text()
# Service -> the component behind it.
SERVICES = {name: name for name in ("api", "mcp", "console", "metrics", "tika", "zoekt")}
SERVICES |= {"office-extractor": "office-extractor"}
ADDRESSES = {"BRAIN_ZOEKT_URL": "zoekt", "BRAIN_TIKA_ENDPOINT": "tika"}
ADDRESSES |= {"BRAIN_OFFICE_EXTRACTOR_ENDPOINT": "office-extractor"}


PORTS = {name: [8000 if name in ("api", "mcp") else 8081] for name in ("api", "mcp", "metrics")}
PORTS |= {"console": [8081, 8082], "tika": [9998], "zoekt": [6070], "office-extractor": [8000]}


def test_each_service_selects_its_pods_on_the_ports_they_open() -> None:
    objects = installed("kubernetes")
    services = {o["metadata"]["name"]: o["spec"] for o in objects if o["kind"] == "Service"}
    assert set(services) == set(SERVICES)
    every = pods(objects)
    for name, spec in services.items():
        selected = [
            component
            for component, obj in every.items()
            if spec["selector"].items() <= pod_labels(obj).items()
        ]
        assert selected == [SERVICES[name]], name
        assert [port["port"] for port in spec["ports"]] == PORTS[name], name
        opened = [
            each
            for container in containers(pod_spec(every[selected[0]]))
            for each in container.get("ports", [])
        ]
        for port in spec["ports"]:
            (target,) = [e for e in opened if port["targetPort"] in (e["name"], e["containerPort"])]
            assert target["containerPort"] == port["port"], name


def test_an_address_inside_the_namespace_is_that_of_its_service() -> None:
    objects = installed("kubernetes")
    ports = {
        o["metadata"]["name"]: [each["port"] for each in o["spec"]["ports"]]
        for o in objects
        if o["kind"] == "Service"
    }
    found = set()
    for data in config_maps(objects).values():
        for key, value in data.items():
            if key in ADDRESSES:
                url = urlsplit(value)
                service = ADDRESSES[key]
                assert (url.hostname, [url.port]) == (service, ports[service]), key
                found.add(key)
    assert found == set(ADDRESSES)


@pytest.mark.parametrize("name", OVERLAYS)
def test_every_process_with_a_database_verifies_its_server(name: str) -> None:
    objects = installed(name)
    checked = set()
    for component, obj in pods(objects).items():
        values = environment(objects, component)
        if "BRAIN_DATABASE_HOST" not in values:
            continue
        assert values.get("PGSSLMODE") == "verify-full", component
        assert values.get("PGSSLROOTCERT") == "/run/secrets/database_ca.pem", component
        assert "database_ca.pem" in secret_sources(pod_spec(obj))["brain-ca"], component
        checked.add(component)
    assert {"api", "worker", "console", "metrics", "migrate", "purge", "operator"} <= checked
    assert "request-runner" in checked


def _blocks(first_line: str) -> str:
    (found,) = re.findall(rf"```yaml\n# {re.escape(first_line)}[^\n]*\n(.*?)```", README, re.DOTALL)
    return str(found)


@pytest.mark.parametrize("openshift", [False, True])
def test_the_readme_examples_build(tmp_path: Path, openshift: bool) -> None:
    shutil.copytree(DEPLOY, tmp_path / "deploy")
    shutil.copytree(DEPLOY.parent / "scripts" / "zoekt-indexer", tmp_path / "scripts/zoekt-indexer")
    tools = _blocks("overlay-tools/kustomization.yaml")
    if openshift:
        tools += _blocks("on OpenShift, under patches")
    examples = {"overlay": _blocks("overlay/kustomization.yaml"), "overlay-tools": tools}
    for name, text in examples.items():
        # The namespace and the image are Kustomize's own work; the helper has neither.
        kustomization = yaml.safe_load(text)
        del kustomization["namespace"], kustomization["images"]
        (tmp_path / name).mkdir()
        (tmp_path / name / "kustomization.yaml").write_text(yaml.safe_dump(kustomization))
    build(tmp_path / "overlay")
    objects = build(tmp_path / "overlay-tools")
    (policy,) = [o for o in objects if o["kind"] == "NetworkPolicy"]
    namespaces, addresses = [], []
    for rule in policy["spec"]["egress"]:
        for peer in rule["to"]:
            if "namespaceSelector" in peer:
                namespaces += peer["namespaceSelector"]["matchLabels"].values()
            else:
                addresses.append(peer["ipBlock"]["cidr"])
    assert namespaces == ["openshift-dns" if openshift else "kube-system"]
    assert not [each for each in addresses if each.startswith("192.0.2.")]
