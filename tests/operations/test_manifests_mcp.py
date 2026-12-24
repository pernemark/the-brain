"""The MCP server in Compose and the manifests (M12-37): it is the read API but for its name and
command, with its secrets and mounts and nothing more. No cluster and no service."""

from __future__ import annotations

import copy
from typing import Any

import pytest
import yaml

from tests.operations.manifest_support import (
    DEPLOY,
    OVERLAYS,
    REPO,
    installed,
    overlay,
    pod_spec,
    pods,
    secret_sources,
)
from tests.operations.test_manifests_network import allowed

COMPOSE = yaml.safe_load((REPO / "compose.yaml").read_text())["services"]
README = (DEPLOY / "README.md").read_text()


def _as_api(value: Any) -> Any:
    """An object of the MCP server with the API's name, label and command."""
    if isinstance(value, dict):
        return {key: _as_api(each) for key, each in value.items()}
    if isinstance(value, list):
        return [_as_api(each) for each in value]
    return {"mcp": "api", "brain.mcp": "brain.api"}.get(value, value)


@pytest.mark.parametrize("name", OVERLAYS)
@pytest.mark.parametrize("kind", ["Deployment", "Service", "PodDisruptionBudget"])
def test_it_is_the_api_but_for_name_labels_and_command(name: str, kind: str) -> None:
    found = {o["metadata"]["name"]: o for o in overlay(name) if o["kind"] == kind}
    assert _as_api(found["mcp"]) == found["api"]
    assert found["mcp"] != found["api"]


@pytest.mark.parametrize("name", OVERLAYS)
def test_it_has_the_secrets_and_mounts_of_the_api_and_no_more(name: str) -> None:
    found = pods(installed(name))
    api, mcp = pod_spec(found["api"]), pod_spec(found["mcp"])
    assert secret_sources(mcp) == secret_sources(api) != {}
    assert mcp["volumes"] == api["volumes"]
    assert [v["name"] for v in mcp["volumes"]] == ["tmp", "secrets"]
    (mine,), (theirs,) = mcp["containers"], api["containers"]
    assert mine["volumeMounts"] == theirs["volumeMounts"]
    assert mine["envFrom"] == theirs["envFrom"]
    assert "initContainers" not in mcp
    assert "env" not in mine
    assert mine["args"] == ["python", "-m", "brain.mcp"]


@pytest.mark.parametrize("name", OVERLAYS)
def test_the_network_gives_it_what_the_api_has_and_no_more(name: str) -> None:
    objects = installed(name)
    for direction in ("Egress", "Ingress"):
        pairs = allowed(objects, direction)
        mine = {(peer, port) for pod, peer, port in pairs if pod == "mcp"}
        assert mine == {(peer, port) for pod, peer, port in pairs if pod == "api"}
        assert mine
    # What the others allow from or to the API, they allow for it too.
    for direction in ("Egress", "Ingress"):
        pairs = allowed(objects, direction)
        assert {(pod, port) for pod, peer, port in pairs if peer == "mcp"} == {
            (pod, port) for pod, peer, port in pairs if peer == "api"
        }


def test_in_compose_it_is_brain_but_for_command_port_and_profile() -> None:
    brain, mcp = COMPOSE["brain"], COMPOSE["mcp"]
    # By name: check-compose-services.sh takes a service with a profile for a tool and does not
    # look at these three.
    for key in ("healthcheck", "mem_limit", "cpus"):
        assert mcp[key] == brain[key], key
    assert mcp["secrets"] == brain["secrets"]
    assert "volumes" not in mcp
    assert "volumes" not in brain
    own = ("command", "ports", "profiles")
    assert {k: v for k, v in mcp.items() if k not in own} == {
        k: v for k, v in brain.items() if k not in own
    }
    assert mcp["command"] == ["python", "-m", "brain.mcp"]
    assert mcp["ports"] == ["127.0.0.1:8001:8000"]
    assert mcp["profiles"] == ["mcp"]  # the default stack does not start it
    assert "profiles" not in brain


def test_the_api_and_the_mcp_server_have_512_mib() -> None:
    # Amendment point 8. As numbers: the comparisons above hold also if all three go back together.
    assert COMPOSE["brain"]["mem_limit"] == COMPOSE["mcp"]["mem_limit"] == "512m"
    found = pods(overlay("kubernetes"))
    for name in ("api", "mcp"):
        (only,) = pod_spec(found[name])["containers"]
        assert only["resources"]["limits"]["memory"] == "512Mi", name


def test_the_readme_shows_how_to_leave_it_out() -> None:
    assert "{op: replace, path: /spec/replicas, value: 0}" in README
    objects = copy.deepcopy(overlay("kubernetes"))
    (deployment,) = [
        o for o in objects if o["kind"] == "Deployment" and o["metadata"]["name"] == "mcp"
    ]
    assert deployment["spec"]["replicas"] == 2  # so that the patch has something to replace
