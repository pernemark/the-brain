"""The processes of the manifests (M12-11 criteria 1, 2 and 10): each process of Compose has its
object with the same command, every entry point of the image is named, every pod is restricted, and
what differs from Compose is listed with its reason. No cluster and no service."""

from __future__ import annotations

import re
from typing import Any

import pytest
import yaml

from tests.operations.manifest_support import (
    DEPLOY,
    OVERLAYS,
    POD_KINDS,
    REPO,
    build,
    container,
    containers,
    installed,
    overlay,
    pod_spec,
    pods,
    table,
)

COMPOSE = yaml.safe_load((REPO / "compose.yaml").read_text())["services"]
README = (DEPLOY / "README.md").read_text()
STARTUP_SECONDS = 300

# Compose service -> the component and the container that run it.
OBJECTS = {
    "brain": ("api", "api"),
    "mcp": ("mcp", "mcp"),
    "s3-init": ("prepare-store", "ensure-bucket"),
    "migrate": ("migrate", "upgrade"),
    "worker": ("worker", "worker"),
    "request-runner": ("request-runner", "request-runner"),
    "console": ("console", "console"),
    "tika": ("tika", "tika"),
    "office-extractor": ("office-extractor", "office-extractor"),
    "zoekt": ("zoekt", "webserver"),
    "zoekt-indexer": ("zoekt", "indexer"),
}
# What has no object, and why.
WITHOUT_OBJECT = {
    "postgres": "the operator's",
    "opensearch": "the operator's",
    "opensearch-plain": "a stand-in of the tests",
    "opensearch-secure": "a stand-in of the tests",
    "s3": "the operator's",
    "samba": "a stand-in of a source",
    "zoekt-index": "a tool for a developer",
    "operator-identity": "a person runs it in the operator pod",
    "operator-mcp-identity": "a person runs it in the operator pod: a job would make it unasked",
    "source-credentials-init": "the init container of the console makes the directory",
    "git-mirrors-init": "the volume's group (fsGroup) gives the write right",
    "spool-init": "it needs root; the init container of each pod makes the directory",
}
# Commands, probes and limits that differ from Compose, each with its reason.
DIFFERENCES = {
    **{
        (service, "probe"): "HTTP probes: /healthz for liveness, /readyz for readiness"
        for service in ("brain", "mcp")
    },
    ("office-extractor", "probe"): "over HTTP: what a command starts inside, its sweep kills",
    ("zoekt-indexer", "command"): "the spool is the subdirectory that the init container makes",
    **{
        (service, "cpu"): "a Python process: a request is enough, and an operator can set a limit"
        for service in ("brain", "mcp", "s3-init", "migrate", "worker", "console", "request-runner")
    },
}


def test_every_liveness_probe_waits_for_the_start() -> None:
    for obj in overlay("kubernetes"):
        if obj["kind"] in POD_KINDS:
            for each in containers(pod_spec(obj)):
                if "livenessProbe" in each:
                    start = each["startupProbe"]
                    assert start["periodSeconds"] * start["failureThreshold"] >= STARTUP_SECONDS


def test_every_service_of_compose_is_accounted_for() -> None:
    assert set(COMPOSE) == set(OBJECTS) | set(WITHOUT_OBJECT)
    assert not set(OBJECTS) & set(WITHOUT_OBJECT)


def _command(service: str) -> list[str]:
    command = COMPOSE[service].get("command", ["python", "-m", "brain.api"])  # the image's CMD
    return [str(part) for part in command]


def _memory(text: str) -> int:
    found = re.fullmatch(r"(\d+)(m|Mi)", text)
    assert found is not None, text
    return int(found[1])


def _probe(test: list[str]) -> list[str]:
    kind, *rest = [part.replace("$$", "$") for part in test]
    return rest if kind == "CMD" else ["/bin/sh", "-c", *rest]


def _seconds(value: str) -> int:
    return int(value.removesuffix("s"))


@pytest.mark.parametrize("service", OBJECTS)
def test_a_process_is_as_in_compose(service: str) -> None:
    compose = COMPOSE[service]
    objects = overlay("kubernetes")
    component, name = OBJECTS[service]
    made = container(objects, component, name)
    differs = {what for each, what in DIFFERENCES if each == service}

    assert ("command" in differs) == (made["args"] != _command(service))
    assert "command" not in made  # `args` keeps the image's entrypoint, as Compose's `command`
    assert _memory(made["resources"]["limits"]["memory"]) == _memory(compose["mem_limit"])
    # Java and Go size themselves by the CPUs they see, so theirs are those of Compose.
    cpu = made["resources"]["limits"].get("cpu")
    assert ("cpu" in differs) == (cpu is None)
    assert cpu is None or cpu == compose["cpus"]
    if "healthcheck" not in compose:
        assert "livenessProbe" not in made
        return
    health = compose["healthcheck"]
    timing = {
        "initialDelaySeconds": _seconds(health["start_period"]),
        "periodSeconds": _seconds(health["interval"]),
        "timeoutSeconds": _seconds(health["timeout"]),
        "failureThreshold": health["retries"],
    }
    assert {key: made["livenessProbe"][key] for key in timing} == timing
    # Compose only marks a slow starter unhealthy. A liveness probe kills it, so each container
    # with one gets five minutes to start.
    start = made["startupProbe"]
    assert start["periodSeconds"] * start["failureThreshold"] == STARTUP_SECONDS
    for handler in ("exec", "httpGet"):
        assert start.get(handler) == made["livenessProbe"].get(handler)
    same = made["livenessProbe"].get("exec") == {"command": _probe(health["test"])}
    assert ("probe" in differs) == (not same)


def test_the_probes_of_the_api_and_the_grace_periods() -> None:
    objects = overlay("kubernetes")
    api = container(objects, "api")
    assert api["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert api["readinessProbe"]["httpGet"]["path"] == "/readyz"
    console = pod_spec(pods(objects)["console"])
    assert console["terminationGracePeriodSeconds"] == _seconds(
        COMPOSE["console"]["stop_grace_period"]
    )
    assert console["shareProcessNamespace"] is True  # in place of Compose's `init`
    assert pod_spec(pods(objects)["worker"])["terminationGracePeriodSeconds"] == 600
    runner = pod_spec(pods(objects)["request-runner"])
    assert runner["terminationGracePeriodSeconds"] == _seconds(
        COMPOSE["request-runner"]["stop_grace_period"]
    )
    by_name = {(each["kind"], each["metadata"]["name"]): each for each in objects}
    for name in ("worker", "console"):
        deployment = by_name["Deployment", name]["spec"]
        assert (deployment["replicas"], deployment["strategy"]["type"]) == (1, "Recreate")
    assert by_name["Deployment", "api"]["spec"]["replicas"] == 2
    assert by_name["PodDisruptionBudget", "api"]["spec"]["minAvailable"] == 1
    for name in ("purge", "content-check"):
        cron = by_name["CronJob", name]["spec"]
        assert cron["concurrencyPolicy"] == "Forbid"
        assert cron["suspend"] is False  # or an apply leaves a suspended schedule off
        assert cron["jobTemplate"]["spec"]["activeDeadlineSeconds"] > 0
        assert cron["successfulJobsHistoryLimit"] <= 3
    assert by_name["CronJob", "purge"]["spec"]["schedule"].split()[2:] == ["*", "*", "*"]
    assert by_name["CronJob", "content-check"]["spec"]["schedule"].split()[4] == "0"


def test_the_migration_runs_upgrade_and_then_the_rights() -> None:
    spec = pod_spec(pods(overlay("kubernetes"))["migrate"])
    assert [each["args"][2:] for each in containers(spec)] == [
        ["brain.core.migrate", "upgrade"],
        ["brain.operations.database_roles", "apply"],
    ]
    assert [each["name"] for each in spec["initContainers"]] == ["upgrade"]  # it ends first


def _entry_points() -> set[str]:
    source = REPO / "src"
    found = set()
    for path in (source / "brain").rglob("*.py"):
        parts = path.relative_to(source).with_suffix("").parts
        if parts[-1] == "__main__":
            found.add(".".join(parts[:-1]))
        elif '__name__ == "__main__"' in path.read_text():
            found.add(".".join(parts))
    return found


def test_every_entry_point_of_the_image_is_named() -> None:
    listed = {row[0].split("`")[1].split()[2] for row in table(README, "## Commands a person runs")}
    assert listed == _entry_points()
    run = {
        each["args"][2]
        for obj in overlay("kubernetes")
        if obj["kind"] in POD_KINDS
        for each in containers(pod_spec(obj))
        if each["args"][:2] == ["python", "-m"]
    }
    assert run <= listed
    assert "brain.mcp" in run


def _restricted(obj: dict[str, Any]) -> None:
    spec = pod_spec(obj)
    where = obj["metadata"]["name"]
    assert spec["securityContext"]["runAsNonRoot"] is True, where
    assert spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}, where
    assert spec["automountServiceAccountToken"] is False, where
    assert not {"hostNetwork", "hostPID", "hostIPC", "serviceAccountName"} & set(spec), where
    temporary = {
        volume["name"]
        for volume in spec["volumes"]
        if "emptyDir" in volume and volume["emptyDir"].get("sizeLimit")
    }
    assert not any("hostPath" in volume for volume in spec["volumes"]), where
    for each in containers(spec):
        name = f"{where}/{each['name']}"
        context = each["securityContext"]
        assert context["allowPrivilegeEscalation"] is False, name
        assert context["readOnlyRootFilesystem"] is True, name
        assert context["capabilities"] == {"drop": ["ALL"]}, name
        assert set(context) == {
            "allowPrivilegeEscalation",
            "readOnlyRootFilesystem",
            "capabilities",
        }, name
        assert [
            m["name"] in temporary for m in each["volumeMounts"] if m["mountPath"] == "/tmp"
        ] == [True], name
        assert each["resources"]["requests"]["cpu"], name
        assert each["resources"]["requests"]["memory"], name
        assert each["resources"]["limits"]["memory"], name
        assert not any("hostPort" in port for port in each.get("ports", [])), name
        tag = each["image"].rsplit("/", 1)[-1].partition(":")[2]
        assert tag not in ("", "latest"), name


@pytest.mark.parametrize("name", [*OVERLAYS, "base"])
def test_every_pod_is_restricted(name: str) -> None:
    objects = build(DEPLOY / name) + build(DEPLOY / "tools")
    found = [each for each in objects if each["kind"] in POD_KINDS]
    assert len(found) == 14
    for each in found:
        _restricted(each)


def test_only_the_kubernetes_overlay_names_users() -> None:
    ids = ("runAsUser", "runAsGroup", "fsGroup", "supplementalGroups")
    for name in ("base", "openshift", "tools"):
        for obj in build(DEPLOY / name):
            if obj["kind"] in POD_KINDS:
                spec = pod_spec(obj)
                assert not set(ids) & set(spec["securityContext"]), obj["metadata"]["name"]
                assert all(not set(ids) & set(c["securityContext"]) for c in containers(spec))
    for component, obj in pods(overlay("kubernetes")).items():
        context = pod_spec(obj)["securityContext"]
        assert (context["runAsUser"], context["runAsGroup"]) == (10001, 0), component
        shared = any("persistentVolumeClaim" in v for v in pod_spec(obj)["volumes"])
        assert context.get("fsGroup") == (2000 if shared else None), component


def test_the_images_are_the_platform_and_those_of_compose() -> None:
    # Tika's image is built by the operator from the stage `tika`, as the platform's is (M07-6).
    known = {"brain:set-your-tag", "brain-tika:set-your-tag", COMPOSE["zoekt"]["image"]}
    for obj in installed("kubernetes"):
        if obj["kind"] in POD_KINDS:
            assert {each["image"] for each in containers(pod_spec(obj))} <= known


def test_each_object_has_the_phase_that_the_installation_selects() -> None:
    phases = {"setup", "migrate", "store", "processes", "schedules"}
    for name in OVERLAYS:
        for obj in overlay(name):
            phase = obj["metadata"]["labels"]["brain.example/phase"]
            assert phase in phases, obj["metadata"]["name"]
            # The request runner stops and starts with the schedules: it does what they do.
            of_schedules = obj["metadata"]["name"] == "request-runner"
            expected = {
                "Deployment": {"schedules" if of_schedules else "processes"},
                "Job": {"migrate", "store"},
                "CronJob": {"schedules"},
            }.get(obj["kind"], {"setup"})
            assert phase in expected, obj["metadata"]["name"]
    for phase in phases:
        assert f"brain.example/phase={phase}" in README
