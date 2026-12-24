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
    config_maps,
    environment,
    installed,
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
                assert settings.zoekt_url
                assert settings.zoekt_spool_dir
            if component in ("console", "metrics", "operator"):
                assert settings.operator_identities == ["operator"]
            if component in ("console", "metrics"):
                assert settings.operator_http_host == "0.0.0.0"  # reachable through the service
            if component == "purge":
                assert settings.purge_retention_seconds is None  # the operator's decision


def test_who_runs_a_connector_has_the_same_settings_for_it() -> None:
    objects = installed("kubernetes")
    found = [
        {k: v for k, v in environment(objects, each).items() if k.startswith(ALIKE)}
        for each in ("worker", "console", "operator")
    ]
    assert found[0].keys() - {"BRAIN_GIT_MIRROR_DIR"} == found[1].keys() - {"BRAIN_GIT_MIRROR_DIR"}
    assert found[0] == found[1] == found[2]
