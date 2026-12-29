"""The running Compose stack as ``smoke-console-browser.sh`` sees it: its containers, their logs,
the database, and the override that adds the tracker and then the operator's entry
(``docs/work/M13-13.md`` decision 3). Every command's own error is reported without its output when
that could hold a secret."""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
TRACKER = "synthetic-tracker"
ALIAS = "jira.example.test"
ORIGIN = f"http://{ALIAS}"
ALLOW = "BRAIN_FETCH_ALLOW"
BOTH = ("worker", "console")
# The record that each of the two writes when it has started: the worker's own, and uvicorn's.
STARTED = {"worker": '"msg": "worker_started"', "console": '"msg": "Application startup complete."'}


class Failed(AssertionError):
    """The check failed. The text holds no secret."""


def need(condition: object, text: str) -> None:
    if not condition:
        raise Failed(text)


def until[T](what: str, limit: float, found: Callable[[], T]) -> T:
    """The first true value of ``found``, asked twice a second."""
    deadline = time.monotonic() + limit
    while not (value := found()):
        if time.monotonic() > deadline:
            raise Failed(f"not within {limit:.0f} s: {what}")
        time.sleep(0.5)
    return value


def tail(stream: bytes) -> str:
    return stream[-600:].decode(errors="replace")


def outcome(
    *command: str, env: dict[str, str] | None = None, limit: float = 300, joined: bool = False
) -> subprocess.CompletedProcess[bytes]:
    """A command that succeeded, its two streams apart: ``joined`` puts standard error into
    standard output, for a caller that reads both."""
    done = subprocess.run(
        command,
        cwd=ROOT,
        env={**os.environ, **(env or {})},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if joined else subprocess.PIPE,
        timeout=limit,
        check=False,
    )
    if done.returncode != 0:
        shown = " ".join(command[:6])
        said = f"output: {tail(done.stdout)}"
        if not joined:
            said += f"\nerror output: {tail(done.stderr)}"
        raise Failed(f"exit {done.returncode}: {shown} ...: {said}")
    return done


def run(*command: str, env: dict[str, str] | None = None, limit: float = 300) -> bytes:
    """The standard output of a command: its answer, without what it says beside it."""
    return outcome(*command, env=env, limit=limit).stdout


@dataclass
class Saved:
    """What is kept of a container that is removed during the run."""

    name: str
    log: bytes
    inspect: dict[str, Any]


class Stack:
    def __init__(self, work: Path, word: str, group: str) -> None:
        self.work = work
        self.word = word
        self.group = group
        self.files: list[Path] = []
        self.saved: list[Saved] = []
        self.committed = self.rendered()
        self.project = str(self.committed["name"])

    # Compose.

    def _env(self) -> dict[str, str]:
        given = os.environ.get("COMPOSE_FILE", "compose.yaml")
        return {"COMPOSE_FILE": ":".join([given, *map(str, self.files)])}

    def compose(self, *arguments: str, limit: float = 300) -> bytes:
        return run("docker", "compose", *arguments, env=self._env(), limit=limit)

    def rendered(self) -> dict[str, Any]:
        # The same rendering as scripts/dev/compose-config.sh, with the override of this stage.
        found: dict[str, Any] = json.loads(
            self.compose("--profile", "*", "config", "--format", "json")
        )
        return found

    def _add(self, name: str, services: dict[str, Any]) -> None:
        path = self.work / name
        path.write_text(json.dumps({"services": services}))
        self.files.append(path)

    def up(self, *services: str) -> None:
        self.compose("up", "-d", "--no-build", "--no-deps", "--wait", *services)

    def start_tracker(
        self,
        script: Path = HERE / "console_tracker.py",
        aliases: tuple[str, ...] = (ALIAS,),
        environment: dict[str, str] | None = None,
    ) -> None:
        """Stage one: one service more, and nothing else. ``script`` runs beside ``tests/``, the
        tracker of this directory and the file ``credential``."""
        beside = "/opt/tracker"
        mounts = {
            ROOT / "tests": f"{beside}/tests",
            HERE / "console_tracker.py": f"{beside}/console_tracker.py",
            script: f"{beside}/{script.name}",
            self.work / "credential": f"{beside}/credential",
        }
        probe = "import urllib.request as u; u.urlopen('http://127.0.0.1/healthz', timeout=3)"
        worker = self.committed["services"]["worker"]
        service = {
            "image": worker["image"],
            "command": ["python", f"{beside}/{script.name}"],
            **{key: worker[key] for key in ("user", "read_only", "tmpfs", "cap_drop")},
            "security_opt": worker["security_opt"],
            "mem_limit": "128m",
            "cpus": 0.5,
            "environment": {"TRACKER_WORD": self.word, "TRACKER_GROUP": self.group}
            | (environment or {}),
            "networks": {"default": {"aliases": list(aliases)}},
            "volumes": [
                {"type": "bind", "source": str(source), "target": target, "read_only": True}
                for source, target in mounts.items()
            ],
            "healthcheck": {
                "test": ["CMD", "python", "-c", probe],
                "interval": "2s",
                "timeout": "5s",
                "retries": 15,
            },
        }
        self._add("stage-one.json", {TRACKER: service})
        found = self.rendered()
        need(found["services"].pop(TRACKER, None), "stage one does not add the tracker")
        need(found == self.committed, "stage one changes more than the one service")
        self.up(TRACKER)
        self.tracker = self.container(TRACKER)

    def allow(self, source_id: str) -> None:
        """Stage two: the operator's entry in the two services, which are made again."""
        self.allow_entries([self.entry([source_id], ALIAS, 80)])

    def entry(self, sources: list[str], host: str, port: int) -> dict[str, Any]:
        """One entry of ``BRAIN_FETCH_ALLOW`` for the tracker's container."""
        return {
            "sources": sources,
            "host": host,
            "ports": [port],
            "networks": [f"{self.address(TRACKER)}/32"],
            "plain_http_credentials": True,
        }

    def allow_entries(self, entries: list[dict[str, Any]]) -> None:
        one = self.rendered()
        change = {"environment": {ALLOW: json.dumps(entries)}}
        self._add("stage-two.json", dict.fromkeys(BOTH, change))
        two = self.rendered()
        for service in BOTH:
            value = two["services"][service]["environment"].pop(ALLOW, None)
            need(value == change["environment"][ALLOW], f"stage two gives {service} no entry")
        need(two == one, "stage two changes more than the entry of the two services")
        before = {name: self.container(name) for name in self.running()}
        self.compose("stop", *BOTH)
        for service in BOTH:
            self.saved.append(Saved(service, self.log(before[service]), self.inspect(service)))
        self.up(*BOTH)
        after = {name: self.container(name) for name in self.running()}
        changed = sorted(name for name in after if after[name] != before.get(name))
        need(changed == sorted(BOTH), f"stage two made these again: {changed}")

    # Containers.

    def ids(self) -> list[str]:
        """Every container of the project, the stopped ones and the tracker too."""
        label = f"label=com.docker.compose.project={self.project}"
        return run("docker", "ps", "-aq", "--no-trunc", "--filter", label).decode().split()

    def inspect_all(self) -> list[dict[str, Any]]:
        ids = self.ids()
        found: list[dict[str, Any]] = json.loads(run("docker", "inspect", *ids))
        need({each["Id"] for each in found} == set(ids), "docker inspect left a container out")
        return found

    def running(self) -> list[str]:
        return [
            each["Config"]["Labels"]["com.docker.compose.service"]
            for each in self.inspect_all()
            if each["State"]["Running"]
        ]

    def inspect(self, service: str) -> dict[str, Any]:
        found = [
            each
            for each in self.inspect_all()
            if each["Config"]["Labels"]["com.docker.compose.service"] == service
        ]
        need(len(found) == 1, f"{len(found)} containers of {service}")
        return found[0]

    def container(self, service: str) -> str:
        return str(self.inspect(service)["Id"])

    def address(self, service: str) -> str:
        networks = self.inspect(service)["NetworkSettings"]["Networks"]
        return str(networks[f"{self.project}_default"]["IPAddress"])

    def log(self, container: str) -> bytes:
        """The whole log, standard output and error."""
        return outcome("docker", "logs", container, joined=True).stdout

    def records(self, service: str, source_id: str = "") -> list[dict[str, Any]]:
        """The JSON records of a service's log, of this source only when one is given."""
        found = []
        for line in self.log(self.container(service)).decode().splitlines():
            if line.startswith("{") and source_id in line:
                found.append(json.loads(line))
        return found

    def committed_process(self) -> None:
        """``worker`` and ``console`` run the image of the build with the committed command."""
        for service in BOTH:
            wanted = self.committed["services"][service]
            image = json.loads(run("docker", "image", "inspect", wanted["image"]))[0]["Id"]
            found = self.inspect(service)
            need(found["Image"] == image, f"{service} does not run the image {wanted['image']}")
            need(found["Config"]["Cmd"] == wanted["command"], f"{service} runs another command")

    def tracker_stayed(self) -> None:
        found = self.inspect(TRACKER)
        same = found["Id"] == self.tracker and found["RestartCount"] == 0
        need(same and found["State"]["Running"], "the tracker is not the container of the start")

    # Asking.

    def python(self, service: str, script: str, *arguments: str) -> str:
        """The last line that a script of this directory prints on standard output in the
        container."""
        text = (HERE / script).read_text()
        command = ("docker", "compose", "exec", "-T", service, "python", "-c", text, *arguments)
        done = outcome(*command, env=self._env(), limit=60)
        lines = done.stdout.decode().strip().splitlines()
        need(lines, f"{script} in {service} printed no answer; error output: {tail(done.stderr)}")
        return lines[-1]

    def sql(self, query: str) -> list[list[str]]:
        psql = ("psql", "-qAt", "-v", "ON_ERROR_STOP=1", "-U", "brain", "-d", "brain", "-c", query)
        shown = self.compose("exec", "-T", "postgres", *psql).decode()
        return [line.split("|") for line in shown.splitlines()]

    def dump(self) -> bytes:
        return self.compose("exec", "-T", "postgres", "pg_dump", "-U", "brain", "-d", "brain")

    def requests(self) -> list[dict[str, Any]]:
        """What has reached the tracker so far, without its own healthcheck. A request of the
        container itself marks the end of the log, so that nothing before it is still on its way."""
        mark = f"/mark/{time.monotonic_ns()}"
        ask = f"import urllib.request as u; u.urlopen('http://127.0.0.1{mark}')"
        done = subprocess.run(
            ["docker", "exec", self.tracker, "python", "-c", ask], capture_output=True, check=False
        )
        need(b"HTTP Error 401" in done.stderr, "the tracker does not answer its own container")

        def seen() -> list[dict[str, Any]]:
            found = [json.loads(x) for x in self.log(self.tracker).decode().splitlines()]
            return found if any(each["path"] == mark for each in found) else []

        return [
            each
            for each in until("the tracker's log", 20, seen)
            if not (
                each["client"] == "127.0.0.1"
                and (each["path"] == "/healthz" or each["path"].startswith("/mark/"))
            )
        ]
