"""The operator MCP server in Compose and the manifests (M13-23). Its name is listed where it must
be, and nothing makes its Secret or its identity unasked. The commands of the guide for Compose are
those that the smoke script runs, and those for a cluster fit the built objects. No service."""

from __future__ import annotations

import json
import re
import shlex
from typing import Any

import pytest
import yaml

from brain.operations import mcp_edge
from brain.operations.operator_access import MCP_NAME
from brain.operations.operator_identity import parser
from brain.worker.console_listeners import FULL
from tests.operations.manifest_support import (
    DEPLOY,
    OVERLAYS,
    REPO,
    config_maps,
    containers,
    installed,
    pod_spec,
    pods,
)

COMPOSE = yaml.safe_load((REPO / "compose.yaml").read_text())["services"]
README = (DEPLOY / "README.md").read_text()
COMMANDS = (REPO / "docs/developer-commands.md").read_text()
SMOKE = (REPO / "scripts/dev/smoke-operator-mcp.sh").read_text()
SOURCED = (REPO / "scripts/dev/operator_mcp_commands.sh").read_text()
SECRET, KEY = "brain-operator-mcp-token", "operator_mcp_token"
BOTH = ["operator", MCP_NAME]
NAMES = "BRAIN_OPERATOR_IDENTITIES"
PORT = "BRAIN_OPERATOR_MCP_HTTP_PORT"
ONE_SHOT = "operator-mcp-identity"
LONGEST_CALL_SECONDS = 120  # docs/work/M13-20.md: `list_gaps`


def _section(text: str, heading: str) -> str:
    """What stands under ``heading`` up to the next one of its level or above, outside of code."""
    (_, found) = text.split(f"\n{heading}\n", 1)
    level, code, kept = len(heading.split(" ", 1)[0]), False, []
    for line in found.splitlines(keepends=True):
        code ^= line.lstrip().startswith("```")
        if not code and re.match(rf"#{{1,{level}}} \S", line):
            break
        kept.append(line)
    return "".join(kept)


def _lines(text: str) -> list[str]:
    """The commands of a shell text: continued lines are joined, indentation goes, nothing else."""
    joined = re.sub(r"\\\n\s*", "", text)
    return [line.strip() for line in joined.splitlines() if line.strip()]


def _blocks(section: str, language: str) -> list[str]:
    return re.findall(rf"(?ms)^\s*```{language}\n(.*?)^\s*```$", section)


def _commands(section: str) -> list[str]:
    """Every command of a guide. A block that is not marked ``bash`` would hide its commands."""
    marks = [line.strip() for line in section.splitlines() if re.match(r"\s*(```|~~~)", line)]
    assert set(marks[::2]) == {"```bash"}, marks
    assert set(marks[1::2]) == {"```"}, marks
    return [line for block in _blocks(section, "bash") for line in _lines(block)]


def _compose_guide() -> str:
    return _section(COMMANDS, "### On, off and a new token in the Compose stack (M13-23)")


def _cluster_guide() -> str:
    return _section(README, "## The operator MCP server")


def _proxy() -> str:
    return _section(README, "## A proxy in front of the console and the operator MCP server")


# --- who lists the name, and who has the token ----------------------------------------------------


@pytest.mark.parametrize("name", OVERLAYS)
def test_the_name_is_listed_for_the_console_and_the_operator_pod_alone(name: str) -> None:
    listed = {
        each: json.loads(data[NAMES])
        for each, data in config_maps(installed(name)).items()
        if NAMES in data
    }
    assert listed == {"brain-console": BOTH, "brain-operator": BOTH, "brain-metrics": ["operator"]}


def test_the_name_is_listed_in_compose_from_the_start() -> None:
    listed = {
        each: json.loads(service["environment"][NAMES])
        for each, service in COMPOSE.items()
        if NAMES in service.get("environment", {})
    }
    assert listed == {"console": BOTH, "operator-identity": BOTH, ONE_SHOT: BOTH}


@pytest.mark.parametrize("name", OVERLAYS)
def test_the_optional_secret_is_in_the_consoles_volume_alone(name: str) -> None:
    objects = installed(name)
    assert not [each for each in objects if each["kind"] == "Secret"]
    found = {
        component: (volume["name"], volume["projected"]["defaultMode"], source["secret"])
        for component, obj in pods(objects).items()
        for volume in pod_spec(obj)["volumes"]
        for source in volume.get("projected", {}).get("sources", ())
        if source.get("secret", {}).get("name") == SECRET
    }
    entry = {"name": SECRET, "optional": True, "items": [{"key": KEY, "path": KEY}]}
    assert found == {"console": ("secrets", 0o440, entry)}
    # No other place of an object names it.
    named = [obj["metadata"]["name"] for obj in objects if SECRET in json.dumps(obj)]
    assert named == ["console"]


# --- nothing switches it on unasked ---------------------------------------------------------------


@pytest.mark.parametrize("name", OVERLAYS)
def test_no_object_makes_an_identity(name: str) -> None:
    for obj in installed(name):
        said = json.dumps(obj)
        assert "operator_identity" not in said, obj["metadata"]["name"]
        if obj["kind"] != "ConfigMap":
            assert MCP_NAME not in said.replace(SECRET, ""), obj["metadata"]["name"]


def test_the_one_shot_is_that_of_the_operator_but_for_profile_and_command() -> None:
    mine, theirs = COMPOSE[ONE_SHOT], COMPOSE["operator-identity"]
    own = ("command", "profiles")
    assert {k: v for k, v in mine.items() if k not in own} == {
        k: v for k, v in theirs.items() if k not in own
    }
    # No shell: a refusal keeps its exit code.
    assert mine["command"] == [
        "python",
        "-m",
        "brain.operations.operator_identity",
        "add",
        MCP_NAME,
    ]
    assert mine["profiles"] == ["operator-mcp"]
    assert not [each for each, s in COMPOSE.items() if ONE_SHOT in s.get("depends_on", {})]


@pytest.mark.parametrize("name", OVERLAYS)
def test_the_console_has_its_two_ports_and_the_memory_it_had(name: str) -> None:
    objects = installed(name)
    (service,) = [
        o for o in objects if o["kind"] == "Service" and o["metadata"]["name"] == "console"
    ]
    assert [each["port"] for each in service["spec"]["ports"]] == [8081, 8082]
    (only,) = [c for c in containers(pod_spec(pods(objects)["console"])) if c["name"] == "console"]
    assert [each["containerPort"] for each in only["ports"]] == [8081, 8082]
    assert only["resources"]["requests"]["memory"] == "256Mi"
    assert only["resources"]["limits"]["memory"] == "384Mi"
    assert COMPOSE["console"]["mem_limit"] == "384m"


@pytest.mark.parametrize("name", OVERLAYS)
def test_the_port_is_set_for_the_console_alone(name: str) -> None:
    """M13-36. The Service and the network lead to the port that the setting names."""
    maps = config_maps(installed(name))
    assert {each: data[PORT] for each, data in maps.items() if PORT in data} == {
        "brain-console": "8082"
    }
    assert maps["brain-console"]["BRAIN_OPERATOR_HTTP_HOST"] == "0.0.0.0"
    # The probes ask the console's port: the other one has no /healthz.
    (only,) = [
        c for c in containers(pod_spec(pods(installed(name))["console"])) if c["name"] == "console"
    ]
    for probe in ("startupProbe", "livenessProbe", "readinessProbe"):
        assert "127.0.0.1:8081/healthz" in only[probe]["exec"]["command"][-1]


def test_compose_publishes_the_port_on_loopback() -> None:
    assert COMPOSE["console"]["ports"] == ["127.0.0.1:8081:8081", "127.0.0.1:8082:8082"]
    assert COMPOSE["console"]["environment"][PORT] == "8082"
    assert [each for each, s in COMPOSE.items() if PORT in s.get("environment", {})] == ["console"]


# --- the guides are what was run ------------------------------------------------------------------


def test_the_guide_for_compose_is_what_the_smoke_script_runs() -> None:
    guide = _commands(_compose_guide())
    _, rest = SOURCED.split("# --- the commands of the guide ---", 1)
    part, _ = rest.split("# --- end of the commands of the guide ---", 1)
    assert "\n. scripts/dev/operator_mcp_commands.sh\n" in SMOKE
    script = SMOKE
    # Each function that holds a command is called, not only written down.
    functions = re.findall(r"(?m)^(\w+)\(\) \{", part)
    assert len(functions) == 7
    before = r"(?:^|\bquietly|\bif|\$\(|&&|\|\||;)"
    called = [each for each in functions if re.search(rf"(?m){before}\s*{each}\b", script)]
    assert called == functions
    run = [
        line for line in _lines(part)[1:] if not re.match(r"#|\w+\(\) \{|\}$", line)
    ]  # the first line is what is left of the heading
    assert len(run) == 7
    assert set(guide) == set(run)
    assert len(guide) == 8  # the token is written twice: when it is switched on, and a new one
    identity = [line for line in run if ONE_SHOT in line]
    assert len(identity) == 4
    for line in identity:
        assert line.startswith("BRAIN_UID=$(id -u) docker compose run --rm --no-deps " + ONE_SHOT)
    # The comment at the service names the first of them too.
    assert f"  #   {identity[0]}\n" in (REPO / "compose.yaml").read_text()


def _kubectl(line: str) -> list[str]:
    words = shlex.split(line)
    assert words[words.index("-n") + 1] == "brain", line
    return words


def test_the_guide_for_a_cluster_fits_the_objects() -> None:
    objects = installed("kubernetes")
    names = {(o["kind"], o["metadata"]["name"]) for o in objects}
    (console,) = [
        o for o in objects if (o["kind"], o["metadata"]["name"]) == ("Deployment", "console")
    ]
    mounted = json.dumps(pod_spec(console))
    done = []
    for line in _commands(_cluster_guide()):
        if line == f'(umask 077 && openssl rand -hex 32 >"$HOME/{KEY}")':
            done.append("token")
            continue
        words = _kubectl(line)
        assert words[0] == "kubectl"
        if words[1] == "exec":
            assert ("Pod", words[4]) in names
            assert words[5:9] == ["--", "python", "-m", "brain.operations.operator_identity"]
            asked = parser().parse_args(words[9:])
            assert asked.name == MCP_NAME
            done.append(asked.command)
        elif words[1:3] == ["rollout", "restart"]:
            assert words[5:] == ["deployment/console"]
            done.append("restart")
        else:
            assert SECRET in words, line
            assert f'"{SECRET}"' in mounted
            if words[1] == "create":
                assert f"--from-file={KEY}=$HOME/{KEY}" in words
                assert "--from-literal" not in line
            done.append(f"{words[1]} secret")
    assert done == [
        *("token", "create secret", "add", "show", "restart"),
        *("token", "create secret"),
        *("disable", "delete secret", "enable"),
    ]


def test_the_patch_that_leaves_the_server_out_fits_the_objects() -> None:
    (patch,) = _blocks(_proxy(), "yaml")
    (entry,) = yaml.safe_load(patch)
    ((kind, name),) = [(entry["target"]["kind"], entry["target"]["name"])]
    (operation,) = yaml.safe_load(entry["patch"])
    (found,) = [
        obj
        for obj in installed("kubernetes")
        if (obj["kind"], obj["metadata"]["name"]) == (kind, name)
    ]
    assert operation == {"op": "remove", "path": f"/data/{PORT}"}
    assert name == "brain-console"
    assert PORT in found["data"]


def test_the_guides_name_the_address_and_what_the_bound_leaves() -> None:
    operator = _section(COMMANDS, "## Operator MCP server (M13-15, M13-17, M13-29)")
    for text in (operator, _cluster_guide()):
        assert PORT in text
        assert "At most 64 connections are open" in text
        assert FULL in text
        assert "ends without an answer" in text
        assert "16 KiB and 100 lines" in text
        assert "before M13-36" in text
    assert "127.0.0.1:8081/mcp" not in README + COMMANDS + SMOKE
    assert "http://127.0.0.1:8082/mcp" in _compose_guide()


def test_what_the_guides_name_is_there() -> None:
    found = set()
    for text in (_compose_guide(), _cluster_guide(), _proxy()):
        found |= set(re.findall(r"`((?:scripts|docs|tests)/[\w./-]+)`", text))
    assert {"scripts/dev/smoke-operator-mcp.sh", "docs/developer-commands.md"} <= found
    assert [each for each in sorted(found) if not (REPO / each).exists()] == []
    headings = set(re.findall(r"(?m)^#+ (.+?)(?: \(M[\w, -]+\))?$", README + COMMANDS))
    for title in ("Operator MCP server", "The operator MCP server", "Commands a person runs"):
        assert title in headings
    assert "A proxy in front of the console and the operator MCP server" in headings


# --- the proxy ------------------------------------------------------------------------------------


def _servers(config: str) -> dict[str, str]:
    """The text of each ``server`` of the example, by its name."""
    found = {}
    for block in re.findall(r"(?ms)^    server \{.*?^    \}", config):
        found[re.search(r"server_name (\S+);", block)[1]] = block  # type: ignore[index]
    return found


def _value(config: str, name: str, unit: str) -> int:
    (found,) = set(re.findall(rf"\b{name} (\d+){unit};", config))
    return int(found)


def test_the_example_of_the_proxy_holds_the_numbers_of_the_server() -> None:
    (config,) = _blocks(_proxy(), "nginx")
    for name in ("client_max_body_size", "client_body_buffer_size"):
        assert _value(config, name, "k") * 1024 == mcp_edge.MAX_BODY_BYTES
    assert _value(config, "proxy_max_temp_file_size", "") == 0
    assert _value(config, "proxy_read_timeout", "s") > LONGEST_CALL_SECONDS
    assert re.findall(r"error_log \S+ (\w+);", config) == ["crit"]
    (quiet,) = re.findall(r"log_format quiet '(.*?)';", config)
    assert set(re.findall(r"\$\w+", quiet)) == {
        *("$remote_addr", "$time_local", "$request_method", "$uri", "$status", "$request_time")
    }
    assert re.findall(r"access_log (.*?);", config) == ["/var/log/nginx/console.log quiet"]
    servers = _servers(config)
    unknown = servers.pop("_")
    assert "default_server" in unknown
    assert "return 444;" in unknown
    assert "proxy_pass" not in unknown
    page, mcp = (
        servers.pop("brain-console.example.org"),
        servers.pop("brain-operator-mcp.example.org"),
    )
    assert not servers
    passed: dict[str, Any] = {
        name: re.findall(r"location (.*?)\s*\{ proxy_pass", block)
        for name, block in (("page", page), ("mcp", mcp))
    }
    assert passed == {"page": ["= /", "/static/", "/api/"], "mcp": ["= /mcp"]}
    # With a path of its own nginx does not pass on what the client wrote, such as /api/x/../../mcp.
    assert "location = /mcp { proxy_pass http://brain_operator_mcp/mcp; }" in mcp
    assert dict(re.findall(r"upstream (\S+)\s*\{ server (\S+);", config)) == {
        "brain_console": "console.brain.svc:8081",
        "brain_operator_mcp": "console.brain.svc:8082",
    }
    assert "brain_operator_mcp" not in page
    assert "brain_console" not in mcp.replace("brain-console", "")
    for block in (page, mcp):
        assert re.search(r"location /\s+\{ return 404; \}", block)
    assert _value(mcp, "limit_conn one_client", "") < _value(mcp, "limit_conn all_clients", "")
    assert _value(mcp, "limit_conn all_clients", "") < mcp_edge.AT_ONCE
