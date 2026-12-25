"""The volumes of the manifests and the script that makes a shared directory (M12-11 criterion 5).
The script runs here as the test's own user, in a parent directory with mode 2777 as a volume gives
it, and what it makes is checked by the indexer itself."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from tests.operations.manifest_support import (
    DEPLOY,
    OVERLAYS,
    REPO,
    config_maps,
    containers,
    installed,
    overlay,
    pod_spec,
    pods,
)

SCRIPT = DEPLOY / "base" / "shared-directory.sh"
INDEXER = REPO / "scripts" / "zoekt-indexer" / "indexer.sh"
RW, RO = False, True

# component -> claim -> (path, read-only), for the containers that run the process.
CLAIMS = {
    "worker": {
        "git-mirrors": ("/data/git-mirrors", RW),
        "source-credentials": ("/data/source-credentials", RO),
        "zoekt-spool": ("/data/spool", RW),
    },
    "purge": {"git-mirrors": ("/data/git-mirrors", RW), "zoekt-spool": ("/data/spool", RW)},
    "request-runner": {
        "git-mirrors": ("/data/git-mirrors", RW),
        "zoekt-spool": ("/data/spool", RW),
    },
    "console": {
        "console-mirrors": ("/data/git-mirrors", RW),
        "source-credentials": ("/data/source-credentials", RW),
    },
    "operator": {"source-credentials": ("/data/source-credentials", RO)},
    "zoekt/indexer": {"zoekt-spool": ("/data/spool", RW), "zoekt-index": ("/data/index", RW)},
    "zoekt/webserver": {"zoekt-index": ("/data/index", RO)},
}
# Who makes which directory first: every pod that writes in a shared volume.
MADE = {
    "worker": "/data/spool/requests",
    "purge": "/data/spool/requests",
    "request-runner": "/data/spool/requests",
    "zoekt": "/data/spool/requests",
    "console": "/data/source-credentials/entered",
}


@pytest.mark.parametrize("name", OVERLAYS)
def test_who_mounts_what(name: str) -> None:
    found: dict[str, dict[str, tuple[str, bool]]] = {}
    emptied = {}
    for component, obj in pods(installed(name)).items():
        spec = pod_spec(obj)
        claims = {
            v["name"]: v["persistentVolumeClaim"]["claimName"]
            for v in spec["volumes"]
            if "persistentVolumeClaim" in v
        }
        for each in spec["containers"]:
            key = f"{component}/{each['name']}" if component == "zoekt" else component
            mounted = {
                claims[m["name"]]: (m["mountPath"], bool(m.get("readOnly")))
                for m in each["volumeMounts"]
                if m["name"] in claims
            }
            assert not any("subPath" in m for m in each["volumeMounts"]), key
            if mounted:
                found[key] = mounted
        if component in ("api", "mcp"):
            assert [v["name"] for v in spec["volumes"]] == ["tmp", "secrets"]
        if component == "operator":
            emptied = {v["name"]: v["emptyDir"] for v in spec["volumes"] if "emptyDir" in v}
    assert found == CLAIMS
    assert emptied["mirrors"]["sizeLimit"]
    claimed = {
        o["metadata"]["name"]: o["spec"]
        for o in overlay(name)
        if o["kind"] == "PersistentVolumeClaim"
    }
    assert set(claimed) == {claim for each in CLAIMS.values() for claim in each}
    for claim, spec in claimed.items():
        holders = {key.split("/")[0] for key, each in CLAIMS.items() if claim in each}
        assert spec["accessModes"] == ["ReadWriteMany" if len(holders) > 1 else "ReadWriteOnce"]
        assert spec["resources"]["requests"]["storage"]


def test_the_directories_are_made_before_the_process() -> None:
    objects = installed("kubernetes")
    for component, obj in pods(objects).items():
        spec = pod_spec(obj)
        made = [
            each["args"]
            for each in spec.get("initContainers", [])
            if "/etc/shared-directory/shared-directory.sh" in each["args"]
        ]
        expected = MADE.get(component)
        wanted = ["/bin/sh", "/etc/shared-directory/shared-directory.sh", expected]
        assert made == ([wanted] if expected else []), component
    maps = config_maps(objects)
    assert maps["shared-directory"] == {SCRIPT.name: SCRIPT.read_text()}
    assert maps["zoekt-indexer"] == {INDEXER.name: INDEXER.read_text()}
    for component, path in (("worker", "spool/requests"), ("console", "credentials/entered")):
        name = "BRAIN_ZOEKT_SPOOL_DIR" if component == "worker" else "BRAIN_SOURCE_SECRETS_DIR"
        assert maps[f"brain-{component}"][name].endswith(path)
    for each in containers(pod_spec(pods(objects)["zoekt"])):
        if each["name"] == "indexer":
            assert each["args"][2] == MADE["zoekt"]
    tika = (REPO / "scripts/dev/tika/tika-config.json").read_text()
    assert maps["tika-config"] == {"tika-config.json": tika}


# --- the script -----------------------------------------------------------------------------------


@pytest.fixture
def volume(tmp_path: Path) -> Path:
    root = tmp_path / "volume"
    root.mkdir()
    root.chmod(0o2777)
    return root


def make(directory: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/sh", str(SCRIPT), str(directory)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def indexer_accepts(spool: Path, tmp: Path) -> bool:
    index = tmp / "index"
    index.mkdir(exist_ok=True)
    done = subprocess.run(
        ["/bin/sh", str(INDEXER), "--once", str(spool), str(index)],
        capture_output=True,
        env={**os.environ, "ZOEKT_INDEXER_ALIVE": str(tmp / "alive")},
        timeout=30,
        check=False,
    )
    return done.returncode == 0


def assert_made(directory: Path) -> None:
    found = directory.lstat()
    assert stat.S_ISDIR(found.st_mode)
    assert found.st_uid == os.geteuid()
    assert stat.S_IMODE(found.st_mode) == 0o2770


@pytest.mark.parametrize("parent", [0o2777, 0o777])
def test_it_makes_a_directory_the_indexer_accepts(
    volume: Path, tmp_path: Path, parent: int
) -> None:
    volume.chmod(parent)
    spool = volume / "requests"
    assert not indexer_accepts(volume, tmp_path)  # the volume's own root is refused
    for _ in range(2):
        done = make(spool)
        assert (done.returncode, done.stderr) == (0, "")
        assert_made(spool)
    assert indexer_accepts(spool, tmp_path)


def test_two_at_once(volume: Path, tmp_path: Path) -> None:
    for round_ in range(20):
        spool = volume / f"requests{round_}"
        started = [
            subprocess.Popen(["/bin/sh", str(SCRIPT), str(spool)], stderr=subprocess.PIPE)
            for _ in range(2)
        ]
        assert [(p.wait(30), p.stderr.read() if p.stderr else b"") for p in started] == [
            (0, b""),
            (0, b""),
        ]
        for process in started:
            assert process.stderr is not None
            process.stderr.close()
        assert_made(spool)


@pytest.mark.parametrize(
    ("what", "said"),
    [
        ("link", "it is a link"),
        ("dangling", "it is a link"),
        ("file", "it is not a directory"),
        ("readable", "others have a right"),
        ("enterable", "others have a right"),
        ("sticky", "sticky bit"),
    ],
)
def test_it_refuses_what_it_did_not_make(volume: Path, what: str, said: str) -> None:
    spool = volume / "requests"
    other = volume / "other"
    if what == "link":
        other.mkdir(mode=0o770)
        spool.symlink_to(other)
    elif what == "dangling":
        spool.symlink_to(other)
    elif what == "file":
        spool.write_text("")
    else:
        spool.mkdir()
        spool.chmod({"readable": 0o2774, "enterable": 0o2771, "sticky": 0o3770}[what])
    before = spool.lstat().st_mode
    done = make(spool)
    assert done.returncode == 1
    assert said in done.stderr
    assert spool.lstat().st_mode == before
    assert not (what == "dangling" and other.exists())


@pytest.mark.parametrize("arguments", [[], ["relative"], ["/a", "/b"]])
def test_its_usage(arguments: list[str]) -> None:
    done = subprocess.run(
        ["/bin/sh", str(SCRIPT), *arguments], capture_output=True, timeout=30, check=False
    )
    assert done.returncode == 2
