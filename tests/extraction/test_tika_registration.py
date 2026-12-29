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

from brain.config import Settings
from brain.extraction import adapters, tika_policy
from brain.extraction.extractor import SelectedExtractor
from brain.testing import services

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "scripts" / "dev" / "tika" / "tika-config.json"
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
        assert tika.version == "3/tika-4.3.0/t240s/h512m"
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


def digest(config: object, service: dict[str, Any]) -> str:
    covered = {key: service.get(key) for key in COVERED}
    covered["mem_limit"] = str(covered["mem_limit"])
    canonical = json.dumps(
        {"config": config, "service": covered}, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def test_the_version_names_the_image_the_time_out_and_the_heap() -> None:
    config = json.loads(CONFIG.read_text())
    service = compose_config()["services"]["tika"]
    limits = config["parse-context"]["timeout-limits"]
    assert service["image"] == f"apache/tika:{tika_policy.TIKA_VERSION}"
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
        ("command", ["-c", "/other.json"]),
        ("mem_limit", "1"),
    ):
        assert digest(config, {**service, key: value}) != tika_policy.TIKA_SETTINGS_DIGEST
    changed = copy.deepcopy(config)
    changed["pipes"]["numClients"] = 2
    assert digest(changed, service) != tika_policy.TIKA_SETTINGS_DIGEST


def test_the_worker_has_the_endpoint_and_waits_for_tika() -> None:
    worker = compose_config()["services"]["worker"]
    assert worker["environment"]["BRAIN_TIKA_ENDPOINT"] == "http://tika:9998"
    assert worker["depends_on"]["tika"]["condition"] == "service_healthy"
