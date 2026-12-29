"""The settings of the manifests (M12-11 criterion 8): every ``BRAIN_*`` name is a setting, and the
example values of each process make a valid ``Settings``, a worker that starts, and the same
connector settings for the three that run a connector."""

from __future__ import annotations

import os

import pytest

from brain.config import Settings
from brain.core import engine
from tests.operations.manifest_support import (
    OVERLAYS,
    WINDOW,
    config_maps,
    container,
    containers,
    environment,
    installed,
    overlay,
    pod_spec,
    pods,
)

LIBPQ = {"PGSSLMODE", "PGSSLROOTCERT"}
# As `scripts/dev/check-compose-services.sh` holds them equal between the worker and the console.
ALIKE = (
    "BRAIN_LOCAL_ROOTS",
    "BRAIN_EMBEDDINGS_CREDENTIAL_REF",
    "BRAIN_MAX_ITEM_BYTES",
    "BRAIN_GIT_",
    "BRAIN_FETCH_",
    "BRAIN_SMB_",
)


def test_every_name_is_a_setting() -> None:
    fields = {f"BRAIN_{name.upper()}" for name in Settings.model_fields}
    for name, data in config_maps(installed("kubernetes")).items():
        if name in ("shared-directory", "zoekt-indexer", "tika-config"):
            continue
        for key, value in data.items():
            assert key in fields or key in LIBPQ, (name, key)
            assert isinstance(value, str), (name, key)


@pytest.mark.parametrize("name", OVERLAYS)
def test_the_example_values_of_each_process_are_valid(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    objects = installed(name)
    for component in pods(objects):
        with monkeypatch.context() as patch:
            for key in [k for k in os.environ if k.startswith("BRAIN_")]:
                patch.delenv(key)
            for key, value in environment(objects, component).items():
                patch.setenv(key, value)
            settings = Settings()
            if component == "worker":
                assert engine.check_pool(settings) == 1
                assert settings.tika_endpoint
                assert settings.office_extractor_endpoint
                assert settings.zoekt_url
                assert settings.zoekt_spool_dir
            # The operator MCP server is the console's; the metrics listener has none (M13-23).
            if component in ("console", "operator"):
                assert settings.operator_identities == ["operator", "operator-mcp"]
            if component == "metrics":
                assert settings.operator_identities == ["operator"]
            if component in ("console", "metrics"):
                assert settings.operator_http_host == "0.0.0.0"  # reachable through the service
            if component in ("purge", "request-runner"):
                assert settings.purge_retention_seconds is None  # the operator's decision


def test_the_purge_can_remove_what_zoekt_still_serves() -> None:
    # Without one of the three the purge leaves its code step out and still ends with exit 0.
    assert "purge" in pods(overlay("kubernetes"))
    values = environment(overlay("kubernetes"), "purge")
    for name in ("BRAIN_ZOEKT_URL", "BRAIN_ZOEKT_SPOOL_DIR", "BRAIN_GIT_MIRROR_DIR"):
        assert values.get(name), name


def test_console_and_metrics_read_the_window_that_the_purge_reads() -> None:
    """``docs/work/M13-25.md`` decision 3: one key of one ConfigMap, so that they cannot differ."""
    objects = installed("kubernetes")
    for component in ("console", "metrics"):
        assert container(objects, component).get("env") == [WINDOW], component
    assert {"configMapRef": {"name": "brain-purge"}} in [
        source
        for each in containers(pod_spec(pods(objects)["purge"]))
        for source in each.get("envFrom", [])
    ]


def test_who_runs_a_connector_has_the_same_settings_for_it() -> None:
    objects = installed("kubernetes")
    found = [
        {k: v for k, v in environment(objects, each).items() if k.startswith(ALIKE)}
        for each in ("worker", "console", "operator")
    ]
    assert found[0].keys() - {"BRAIN_GIT_MIRROR_DIR"} == found[1].keys() - {"BRAIN_GIT_MIRROR_DIR"}
    assert found[0] == found[1] == found[2]
