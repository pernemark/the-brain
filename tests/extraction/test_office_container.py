"""The service for Office files in a container (M07-16 criteria 2, 3 and 9).

The container is the base image of the ``Dockerfile`` with the source and the locked packages
mounted read-only, not the built image: a read-only root, no capability, no network and no secret.
``office_container/start.py`` is its first process and ``office_container/child.py`` the child,
which leaves something behind when a file says so. A file is posted by a second process: one in the
container under another user, which the service's kill does not reach, or, for a service that runs
as root and so may kill every user's, one in a container of its own on the same network. All content
is synthetic.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sysconfig
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from brain.extraction import docling_wire as wire
from brain.testing import services
from tests.extraction import docling_inputs as inputs

ROOT = Path(__file__).resolve().parents[2]
HOOKS = Path(__file__).resolve().parent / "office_container"
SERVICE_USER = 10001
OTHER_USER = 777
CONFINED = ("--read-only", "--tmpfs", "/tmp", "--network", "none", "--memory", "1536m")


def image() -> str:
    for line in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines():
        if line.startswith("ARG PYTHON_IMAGE="):
            return line.split("=", 1)[1]
    raise AssertionError("the Dockerfile names no base image")


def docker(*words: str, **options: Any) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["docker", *words], capture_output=True, timeout=300, **options)


@pytest.fixture(scope="module", autouse=True)
def _docker() -> None:
    if shutil.which("docker") is None or docker("info").returncode != 0:
        if services.in_ci():
            pytest.fail("docker is required")
        pytest.skip("docker is not available")
    if docker("image", "inspect", image()).returncode != 0:
        script = str(ROOT / "scripts" / "dev" / "pull-images.sh")
        subprocess.run([script, "--image", image()], check=True, timeout=600)


class Service:
    def __init__(self, name: str, *, sidecar: bool = False) -> None:
        self.name = name
        self.sidecar = sidecar

    def run(self, user: int, *command: str, stdin: bytes = b"") -> bytes:
        done = docker("exec", "-i", "--user", str(user), self.name, *command, input=stdin)
        assert done.returncode == 0, done.stderr.decode()
        return done.stdout

    def post(self, content: bytes, media_type: str = wire.DOCX) -> tuple[int, Any]:
        command = ("python", "/hooks/post.py", media_type)
        if self.sidecar:
            network = f"container:{self.name}"
            done = docker(
                "run", "--rm", "-i", "--network", network, "-v", f"{HOOKS}:/hooks:ro",
                image(), *command, input=content,
            )  # fmt: skip
            assert done.returncode == 0, done.stderr.decode()
            said = done.stdout
        else:
            said = self.run(OTHER_USER, *command, stdin=content)
        status, _, body = said.partition(b"\n")
        return int(status), json.loads(body) if body else None

    def said(self, content: bytes) -> Any:
        """What the hook child answered, as the value its one element holds."""
        status, answer = self.post(content)
        assert status == 200, status
        return json.loads(answer["elements"][0]["text"])

    def state(self) -> tuple[str, int]:
        found = docker("inspect", "-f", "{{.State.Status}} {{.State.ExitCode}}", self.name)
        status, code = found.stdout.decode().split()
        return status, int(code)

    def logs(self) -> str:
        done = docker("logs", self.name)
        return (done.stdout + done.stderr).decode()


@contextmanager
def started(
    *options: str, arguments: tuple[str, ...] = (), ready: bool = True, sidecar: bool = False
) -> Iterator[Service]:
    paths = sysconfig.get_paths()
    name = f"brain-office-{uuid.uuid4().hex[:12]}"
    mounts = {
        ROOT / "src": "/src",
        Path(paths["purelib"]): "/site",
        HOOKS: "/hooks",
        HOOKS / "brain.pth": "/usr/local/lib/python3.12/site-packages/brain.pth",
    }
    volumes = [word for host, inside in mounts.items() for word in ("-v", f"{host}:{inside}:ro")]
    done = docker(
        "run", "-d", "--name", name, *CONFINED, *options, *volumes,
        "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "HOME=/tmp",
        image(), "python", "/hooks/start.py", *arguments,
    )  # fmt: skip
    try:
        assert done.returncode == 0, done.stderr.decode()
        service = Service(name, sidecar=sidecar)
        if ready:
            _wait_for(service)
        yield service
    finally:
        docker("rm", "-f", "-v", name)


def _wait_for(service: Service) -> None:
    deadline = time.monotonic() + 120
    check = ("exec", "--user", str(OTHER_USER), service.name, "python", "/hooks/post.py")
    while docker(*check).returncode != 0:
        assert service.state()[0] == "running", service.logs()
        assert time.monotonic() < deadline, service.logs()
        time.sleep(0.2)


def confined(*options: str, **keywords: Any) -> Any:
    """As a platform runs it: a user of its own, no capability."""
    return started(
        "--user", f"{SERVICE_USER}:0", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", *options, **keywords,
    )  # fmt: skip


def test_it_starts_with_nothing_and_holds_nothing_and_reads_a_real_file() -> None:
    with confined() as service:
        status, answer = service.post(inputs.word())
        assert (status, answer["layout"]) == (200, "sections")
        look = (
            "import json, os\n"
            "fds = [os.readlink(f'/proc/1/fd/{n}') for n in os.listdir('/proc/1/fd')]\n"
            "env = open('/proc/1/environ').read().split('\\0')\n"
            "print(json.dumps([fds, env, os.path.exists('/run/secrets'), os.listdir('/tmp')]))\n"
        )
        fds, environment, secrets, temporary = json.loads(
            service.run(SERVICE_USER, "python", "-c", look)
        )
        held = [each for each in fds if not each.startswith(("pipe:", "socket:", "anon_inode:"))]
        assert set(held) <= {"/dev/null"}
        names = {each.split("=", 1)[0] for each in environment if each}
        assert not {each for each in names if each.startswith("BRAIN_")}
        assert not {each for each in names if "PASSWORD" in each or "TOKEN" in each}
        assert (secrets, temporary) == (False, [])
        assert "office_extraction" in service.logs()


def test_what_a_child_leaves_is_gone_before_the_next_file() -> None:
    with confined() as service:
        left = service.said(b"leave")
        assert left["left"] >= 1  # the control: it was there when the child answered
        found = service.said(b"look")
        assert found["others"] == []
        assert (found["tmp"], found["shm"]) == ([], [])
        assert found["user"] == SERVICE_USER
        assert service.state()[0] == "running"


def test_a_process_whose_main_thread_has_ended_is_ended_too() -> None:
    """It reads as a zombie in ``/proc``, and it is all that the file leaves."""
    with confined() as service:
        assert service.said(b"linger")["states"] == [["Z", 2]]  # the control
        found = service.said(b"look")
        assert (found["others"], found["tmp"]) == ([], [])
        assert service.state()[0] == "running"


def test_a_service_that_cannot_end_what_is_left_ends_itself() -> None:
    with confined(arguments=("--no-kill",)) as service:
        done = docker(
            "exec", "-i", "--user", str(OTHER_USER), service.name,
            "python", "/hooks/post.py", wire.DOCX, input=b"leave",
        )  # fmt: skip
        assert not done.stdout.startswith(b"200")
        assert docker("wait", service.name).stdout.strip() == b"1"
        assert "office_extraction_processes_left" in service.logs()


def test_a_container_that_allows_it_runs_the_child_as_a_second_user() -> None:
    """As root with the default capabilities, which the platform's own manifests do not give."""
    with started("--user", "0:0", sidecar=True) as service:
        service.said(b"leave")
        found = service.said(b"look")
        assert (found["user"], found["others"]) == (65534, [])
        assert (found["tmp"], found["shm"]) == ([], [])


def test_under_another_first_process_it_does_not_start() -> None:
    with confined("--init", ready=False) as service:
        assert docker("wait", service.name).stdout.strip() == b"2"
        assert "office_extractor_must_be_the_first_process" in service.logs()
