"""The Deployment ``request-runner`` beside the CronJob ``purge`` (M13-22 criteria 9 and 10): it has
what that one has and no more, nothing gets in, and it is off until the patch of the guide. The two
are compared with each other, so no list is here. No cluster, no network.

Mutations: the runner missing in a network rule, or named in one that lets something in; one
credential too many."""

from __future__ import annotations

import re
from typing import Any

import pytest
import yaml

from brain.operations import request_runner, runner_steps
from tests.operations.manifest_support import (
    DEPLOY,
    OVERLAYS,
    Obj,
    _patch,
    installed,
    overlay,
    pod_labels,
    pod_spec,
    pods,
)

README = (DEPLOY / "README.md").read_text()
RUNNER, PURGE = "request-runner", "purge"
COMPONENT = "app.kubernetes.io/component"
OF_A_LISTENER = {"startupProbe", "livenessProbe"}  # a schedule has none: this one is the worker's
pytestmark = pytest.mark.parametrize("name", OVERLAYS)


def both(name: str) -> tuple[Obj, Obj]:
    found = pods(overlay(name))
    return found[RUNNER], found[PURGE]


def main_container(obj: Obj) -> Obj:
    (found,) = pod_spec(obj)["containers"]
    return dict(found)


def by_name(entries: list[Obj]) -> dict[str, Obj]:
    found = {each["name"]: each for each in entries}
    assert len(found) == len(entries)
    return found


def test_it_has_what_the_purge_has(name: str) -> None:
    runner, purge = both(name)
    own, theirs = pod_spec(runner), pod_spec(purge)
    assert by_name(own.pop("volumes")) == by_name(
        theirs.pop("volumes")
    )  # and with them each Secret
    assert own.pop("initContainers") == theirs.pop("initContainers")
    for spec in (own, theirs):
        del spec["containers"]
    assert own.pop("terminationGracePeriodSeconds") == 30 > request_runner.STOP_SECONDS
    theirs.pop("terminationGracePeriodSeconds", None)
    assert (own.pop("restartPolicy", "Always"), theirs.pop("restartPolicy")) == ("Always", "Never")
    assert own == theirs  # the hardening of the pod

    ours, its = main_container(runner), main_container(purge)
    assert set(ours) - set(its) == OF_A_LISTENER
    assert ours.pop("args") == ["python", "-m", "brain.operations.request_runner"]
    assert its.pop("args") == ["python", "-m", "brain.operations.purge"]
    assert (ours.pop("name"), its.pop("name")) == (RUNNER, PURGE)
    assert by_name(ours.pop("volumeMounts")) == by_name(its.pop("volumeMounts"))
    for probe in OF_A_LISTENER:
        shown = ours.pop(probe)
        expected = {
            each["name"]: each for each in pod_spec(pods(overlay(name))["worker"])["containers"]
        }
        like = str(expected["worker"][probe]).replace(
            "brain.worker", "brain.operations.request_runner"
        )
        assert str(shown) == like
    assert ours == its  # the image, the settings, the limits, the hardening
    assert runner["metadata"]["labels"] == purge["metadata"]["labels"]  # the phase of the schedules


def test_a_request_has_the_time_of_the_scheduled_purge(name: str) -> None:
    _, purge = both(name)
    limit = purge["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"]
    assert limit == runner_steps.LIMIT_SECONDS


def selectors(node: Any) -> list[set[str]]:
    """The components that each selector in ``node`` names."""
    found: list[set[str]] = []
    if isinstance(node, list):
        for each in node:
            found += selectors(each)
    elif isinstance(node, dict):
        if COMPONENT in node:
            found.append({node[COMPONENT]})
        if node.get("key") == COMPONENT:
            assert node["operator"] == "In", node
            found.append(set(node["values"]))
        for each in node.values():
            found += selectors(each)
    return found


def test_it_stands_wherever_the_purge_stands_and_nothing_gets_in(name: str) -> None:
    objects = installed(name)
    rules = [each for each in objects if each["kind"] == "NetworkPolicy"]
    named = [(rule["metadata"]["name"], each) for rule in rules for each in selectors(rule["spec"])]
    assert len([each for _, each in named if PURGE in each]) >= 6
    assert [rule for rule, each in named if (PURGE in each) != (RUNNER in each)] == []

    def chosen(spec: Obj) -> bool:
        return not spec["podSelector"] or any(
            RUNNER in each for each in selectors(spec["podSelector"])
        )

    into = [rule["spec"] for rule in rules if "Ingress" in rule["spec"]["policyTypes"]]
    assert [spec.get("ingress", []) for spec in into if chosen(spec)] == [[]]  # all is denied
    (runner,) = [each for each in objects if each["metadata"]["name"] == RUNNER]
    assert runner["kind"] == "Deployment"
    assert "ports" not in main_container(runner)
    for each in objects:
        if each["kind"] == "Service":
            wanted = each["spec"]["selector"].items()
            assert not wanted <= pod_labels(runner).items(), each["metadata"]["name"]


def test_off_until_the_patch_of_the_guide(name: str) -> None:
    objects = overlay(name)
    runner = pods(objects)[RUNNER]
    assert runner["spec"]["replicas"] == 0
    assert runner["spec"]["strategy"] == {"type": "Recreate"}
    (text,) = re.findall(
        r"```yaml\n# switch on the request runner[^\n]*\n(.*?)```", README, re.DOTALL
    )
    (patch,) = yaml.safe_load(text)
    before = {
        each["metadata"]["name"]: each["spec"].get("replicas") for each in objects if "spec" in each
    }
    _patch(objects, patch)
    after = {
        each["metadata"]["name"]: each["spec"].get("replicas") for each in objects if "spec" in each
    }
    assert after == {**before, RUNNER: 1}


def test_the_figures_of_the_guide(name: str) -> None:
    """The runner's three are counted in ``test_the_connections_of_a_purge``."""
    table = README.partition("## Database connections")[2].partition("\n## ")[0]
    rows = re.findall(
        r"^\| (?:`([a-z-]+)`|\*\*Together\*\*) \|(?:.*)\| \**(\d+)\** \|$", table, re.M
    )
    figures = {process: int(most) for process, most in rows}
    together = figures.pop("")
    assert figures[RUNNER] == 3
    assert sum(figures.values()) == together == 138
    assert f"max_connections` of {150} or more" in README
    assert together + 3 < 150  # three of them are the superusers'
    assert set(figures) == {
        component
        for component, obj in pods(overlay(name)).items()
        if "brain-database" in str(pod_spec(obj)) and obj["kind"] != "Job"
    }
