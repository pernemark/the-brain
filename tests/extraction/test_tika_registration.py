"""Registration, the version and the settings it pins (M07-4 criteria 1 and 12)."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from brain.config import Settings
from brain.extraction import adapters, tika_policy
from brain.extraction.extractor import SelectedExtractor
from brain.testing import services

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "scripts" / "dev" / "tika" / "tika-config.json"
DOCKERFILE = (ROOT / "Dockerfile").read_text()
PACKAGES = ROOT / "scripts" / "dev" / "tika-image" / "packages.txt"
COVERED = ("command", "environment", "tmpfs", "mem_limit")
OOXML = "application/vnd.openxmlformats-officedocument."
CLAIMED = {
    "application/pdf",
    OOXML + "wordprocessingml.document",
    OOXML + "presentationml.presentation",
    "application/msword",
    "application/vnd.ms-powerpoint",
    "application/vnd.oasis.opendocument.text",
    "application/vnd.oasis.opendocument.presentation",
    "application/rtf",
    "text/rtf",
    "application/epub+zip",
    "message/rfc822",
    "application/vnd.ms-outlook",
    "image/png",
    "image/jpeg",
}


def offered(settings: Settings, media_type: str) -> list[SelectedExtractor]:
    return list(adapters.production_extractors(settings).candidates(media_type))


def test_no_endpoint_no_tika_adapter() -> None:
    for media_type in CLAIMED:
        assert "tika" not in [info.name for info in offered(Settings(), media_type)]


def test_tika_is_last_and_claims_exactly_its_types() -> None:
    settings = Settings(tika_endpoint="http://tika:9998")
    for media_type in CLAIMED:
        tika = offered(settings, media_type)[-1]
        assert (tika.name, tika.family) == ("tika", "generic")
        assert tika.version == "5/tika-4.3.0/t240s/h512m"
        assert tika.media_types == CLAIMED
    for media_type in ("text/plain", "text/markdown", "text/html", "text/x-python"):
        names = [info.name for info in offered(settings, media_type)]
        assert names
        assert "tika" not in names


def compose_config() -> dict[str, Any]:
    if shutil.which("docker") is None:
        if services.in_ci():
            pytest.fail("docker is required")
        pytest.skip("docker is not available")
    command = ["docker", "compose", "--project-directory", str(ROOT), "-f"]
    command += [str(ROOT / "compose.yaml"), "config", "--format", "json"]
    done = subprocess.run(command, capture_output=True, text=True, check=True)
    found: dict[str, Any] = json.loads(done.stdout)
    return found


def image_build(dockerfile: str = DOCKERFILE) -> str:
    """The lines of the Dockerfile that make the image of `tika`: its base and its stage."""
    base = re.findall(r"(?m)^ARG TIKA_IMAGE=.*$", dockerfile)
    stage = re.findall(r"(?ms)^FROM \$\{TIKA_IMAGE\} AS tika\n.*?(?=^FROM |\Z)", dockerfile)
    assert len(base) == len(stage) == 1
    kept = [line for line in stage[0].splitlines() if line and not line.startswith("#")]
    return "\n".join(base + kept)


def digest(config: object, service: dict[str, Any], build: str | None = None) -> str:
    covered = {key: service.get(key) for key in COVERED}
    covered["mem_limit"] = str(covered["mem_limit"])
    whole = {"config": config, "service": covered, "image": build or image_build()}
    canonical = json.dumps(whole, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def test_the_version_names_the_image_the_time_out_and_the_heap() -> None:
    config = json.loads(CONFIG.read_text())
    service = compose_config()["services"]["tika"]
    limits = config["parse-context"]["timeout-limits"]
    assert service["image"] == f"brain-tika:{tika_policy.TIKA_VERSION}"
    assert f"ARG TIKA_IMAGE=apache/tika:{tika_policy.TIKA_VERSION}@sha256:" in DOCKERFILE
    assert limits["totalTaskTimeoutMillis"] == tika_policy.TIMEOUT_SECONDS * 1000
    assert limits["progressTimeoutMillis"] == limits["totalTaskTimeoutMillis"]
    assert limits["throwOnDeadline"] is True
    heaps = [a for a in config["pipes"]["forkedJvmArgs"] if re.fullmatch(r"-Xmx\d+m", a)]
    assert heaps == [f"-Xmx{tika_policy.HEAP_MIB}m"]
    # Time-out and grace (5 s by default) stay under the job's extraction time-out.
    assert tika_policy.TIMEOUT_SECONDS + 5 < 300


def test_every_setting_that_can_change_an_answer_is_in_the_digest() -> None:
    config = json.loads(CONFIG.read_text())
    service = compose_config()["services"]["tika"]
    assert digest(config, service) == tika_policy.TIKA_SETTINGS_DIGEST, (
        "a Tika setting changed: see the rule at TIKA_SETTINGS_DIGEST"
    )
    for key, value in (
        ("tmpfs", ["/tmp:size=64m"]),
        ("environment", {"JDK_JAVA_OPTIONS": "-Xmx128m"}),
        ("environment", {"JDK_JAVA_OPTIONS": "-Xmx256m"}),  # no thread limit
        ("command", ["-c", "/other.json"]),
        ("mem_limit", "1"),
    ):
        assert digest(config, {**service, key: value}) != tika_policy.TIKA_SETTINGS_DIGEST
    changed = copy.deepcopy(config)
    changed["pipes"]["numClients"] = 2
    assert digest(changed, service) != tika_policy.TIKA_SETTINGS_DIGEST
    build = image_build()
    for old, new in (("tesseract-ocr-fin=", "x="), ("OMP_THREAD_LIMIT=1", "X=1")):
        assert old in build
        assert digest(config, service, build.replace(old, new)) != tika_policy.TIKA_SETTINGS_DIGEST


def test_the_manifest_of_tika_has_the_environment_and_the_config_of_compose() -> None:
    documents = yaml.safe_load_all((ROOT / "deploy" / "base" / "tika.yaml").read_text())
    (deployment,) = [d for d in documents if d and d["kind"] == "Deployment"]
    (container,) = deployment["spec"]["template"]["spec"]["containers"]
    given = {entry["name"]: entry["value"] for entry in container["env"]}
    assert given == compose_config()["services"]["tika"]["environment"]
    assert json.loads((ROOT / "deploy" / "base" / "tika-config.json").read_text()) == json.loads(
        CONFIG.read_text()
    )


def test_the_image_has_the_listed_packages_one_thread_and_is_never_the_last_stage() -> None:
    build = image_build()
    pinned = re.findall(r"(?m)^\s+(tesseract-ocr\S*=\S+) \\$", build)
    assert pinned == PACKAGES.read_text().split()
    names = {line.split("=")[0].removeprefix("tesseract-ocr").strip("-") for line in pinned}
    assert names == {"", "osd", "eng", "swe", "nor", "dan", "fin"}
    assert "--no-install-recommends" in build
    assert "ENV OMP_THREAD_LIMIT=1" in build
    assert compose_config()["services"]["tika"]["environment"]["OMP_THREAD_LIMIT"] == "1"
    assert re.findall(r"(?m)^FROM \S+ AS (\S+)$", DOCKERFILE)[-1] == "runtime"


def test_tesseract_reads_the_languages_of_the_image() -> None:
    config = json.loads(CONFIG.read_text())
    parser = config["engines"]["tesseract"]["tesseract-ocr-parser"]
    assert sorted(parser["language"].split("+")) == ["dan", "eng", "fin", "nor", "swe"]
    assert config["parse-context"]["text-recognizers"] == {"enabled": False}
    assert config["parse-context"]["pages"] == {"text": "EXTRACT"}
    preset = config["presets"]["ocr"]
    render = preset["pages"]["render"]
    assert render["maxImagePixels"] == tika_policy.MAX_IMAGE_PIXELS
    assert render["maxWidth"] == render["maxHeight"] == tika_policy.MAX_IMAGE_SIDE
    limits = preset["timeout-limits"]
    assert limits["totalTaskTimeoutMillis"] == tika_policy.OCR_TIMEOUT_SECONDS * 1000
    assert limits["throwOnDeadline"] is True
    assert tika_policy.OCR_TIMEOUT_SECONDS < tika_policy.OCR_EXCHANGE_SECONDS
    assert tika_policy.OCR_ONLY_AFTER_SECONDS + tika_policy.OCR_EXCHANGE_SECONDS < 300


def test_the_worker_has_the_endpoint_and_waits_for_tika() -> None:
    worker = compose_config()["services"]["worker"]
    assert worker["environment"]["BRAIN_TIKA_ENDPOINT"] == "http://tika:9998"
    assert worker["depends_on"]["tika"]["condition"] == "service_healthy"
