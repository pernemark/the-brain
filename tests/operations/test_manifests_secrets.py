"""The Secrets of the manifests (M12-11 criteria 3 and 4): each process mounts the keys of the
README's table and no other, no file holds a value, a real host or a registry, and the read API's
store user is not the one that writes. No cluster and no service."""

from __future__ import annotations

import ipaddress
import json
import re

import pytest

from brain.core.secret_binding_policy import PLATFORM_SECRET_NAMES
from tests.operations.manifest_support import (
    DEPLOY,
    OVERLAYS,
    REPO,
    WINDOW,
    containers,
    environment,
    installed,
    pod_spec,
    pods,
    secret_sources,
    table,
)

README = (DEPLOY / "README.md").read_text()
EVERY = ("every key",)
OWN = "database_password"
STORE = ("content_store_access_key", "content_store_secret_key")
# What each process's code reads. A source's secrets and the embeddings credential have no fixed
# name.
READS = {
    "migrate": {OWN},
    "api": {OWN, *STORE, "search_password", "caller_tokens"},
    "mcp": {OWN, *STORE, "search_password", "caller_tokens"},
    "worker": {OWN, *STORE, "search_password"},
    "console": {OWN, "operator_token", "operator_mcp_token"},
    "metrics": {OWN},
    "purge": {OWN, *STORE, "search_password"},
    "request-runner": {OWN, *STORE, "search_password"},
    "content-check": {OWN, *STORE},
    "prepare-store": {*STORE},
    "operator": {OWN, *STORE, "search_password"},
    "tika": set(),
    "office-extractor": set(),
    "zoekt": set(),
}


def _table() -> dict[str, dict[str, set[str]]]:
    """The README's table: component -> Secret -> keys."""
    found: dict[str, dict[str, set[str]]] = {name: {} for name in READS}
    for secret, keys, mounted in table(README, "## Secrets"):
        names = set(EVERY) if keys == EVERY[0] else set(re.findall(r"`([^`]+)`", keys))
        for component in mounted.split(", "):
            found[component][secret.split("`")[1]] = names
    return found


@pytest.mark.parametrize("name", OVERLAYS)
def test_each_process_mounts_what_the_table_says(name: str) -> None:
    listed = _table()
    found = pods(installed(name))
    assert set(found) == set(READS)
    for component, obj in found.items():
        spec = pod_spec(obj)
        mounted = {secret: set(keys or EVERY) for secret, keys in secret_sources(spec).items()}
        if component in ("console", "metrics", "migrate", "content-check"):
            # The table names both certificates for the Secret; these mount the database's only.
            listed[component]["brain-ca"] = {"database_ca.pem"}
        assert mounted == listed[component], component
        keys = [key for secret, each in mounted.items() for key in each if key != EVERY[0]]
        assert len(keys) == len(set(keys)), component
        assert set(keys) - {"database_ca.pem", "search_ca.pem"} == READS[component], component
        for each in containers(spec):
            mounts = [m for m in each["volumeMounts"] if m["name"] == "secrets"]
            if mounts:
                assert mounts == [
                    {"name": "secrets", "mountPath": "/run/secrets", "readOnly": True}
                ]
        for volume in spec["volumes"]:
            assert "secret" not in volume, component  # one projected volume, keys named
            if volume["name"] == "secrets":
                assert volume["projected"]["defaultMode"] == 0o440, component


def test_a_pod_waits_for_every_secret_but_the_optional_ones() -> None:
    """The table says which; the token of the operator MCP server is one (M13-15 decision 2)."""
    rows = table(README, "## Secrets")
    said = {name.split("`")[1] for name, _, _ in rows if name.endswith("(optional)")}
    found: dict[str, set[bool]] = {}
    for obj in pods(installed("kubernetes")).values():
        for volume in pod_spec(obj)["volumes"]:
            for source in volume.get("projected", {}).get("sources", ()):
                secret = source["secret"]
                found.setdefault(secret["name"], set()).add(secret.get("optional", False))
    assert found == {name.split("`")[1]: {name.split("`")[1] in said} for name, _, _ in rows}
    assert "brain-operator-mcp-token" in said
    # M10-19 criterion 11: without it the pod starts, and everybody is refused.
    assert "brain-caller-tokens" in said


def test_the_settings_and_the_secrets_agree() -> None:
    objects = installed("kubernetes")
    for component, obj in pods(objects).items():
        mounted = {key for keys in secret_sources(pod_spec(obj)).values() for key in keys}
        settings = environment(objects, component)
        assert (OWN in mounted) == ("BRAIN_DATABASE_HOST" in settings), component
        assert (OWN in mounted) == ("database_ca.pem" in mounted), component
        assert ("BRAIN_CONTENT_STORE_ENDPOINT" in settings) == (set(STORE) <= mounted), component
        for key in ("search_password", "search_ca.pem"):
            assert ("BRAIN_SEARCH_URL" in settings) == (key in mounted), component
        if "PGSSLROOTCERT" in settings:
            assert settings["PGSSLMODE"] == "verify-full"
            assert settings["PGSSLROOTCERT"] == "/run/secrets/database_ca.pem"
        for each in containers(pod_spec(obj)):
            own = [v for v in each.get("env", []) if v["name"].startswith(("BRAIN_", "PG"))]
            # The purge's window alone, for the two that show it (M13-25).
            shows = component in ("console", "metrics") and each["name"] == component
            assert own == ([WINDOW] if shows else []), component
            assert not any("secretKeyRef" in v.get("valueFrom", {}) for v in each.get("env", []))
    assert set().union(*READS.values()) >= PLATFORM_SECRET_NAMES


def test_the_owner_of_the_tables_is_the_migrations_alone() -> None:
    objects = installed("kubernetes")
    for component, obj in pods(objects).items():
        owner = "brain-database-owner" in secret_sources(pod_spec(obj))
        assert owner == (component == "migrate"), component
        user = environment(objects, component).get("BRAIN_DATABASE_USER")
        assert (user == "brain") == (component == "migrate"), component


def test_the_read_api_has_the_store_user_that_reads() -> None:
    found = {
        component: set(secret_sources(pod_spec(obj)))
        for component, obj in pods(installed("kubernetes")).items()
    }
    readers = {name for name, secrets in found.items() if "brain-store-reader" in secrets}
    writers = {name for name, secrets in found.items() if "brain-store-writer" in secrets}
    assert readers == {"api", "mcp", "operator"}
    assert writers == {"worker", "purge", "request-runner", "content-check", "prepare-store"}


def test_the_example_policies_of_the_store() -> None:
    section = README.split("### Store users", 1)[1].split("### OpenSearch users", 1)[0]
    reader, writer = (
        {action for statement in json.loads(block)["Statement"] for action in statement["Action"]}
        for block in re.findall(r"```json\n(.*?)```", section, re.DOTALL)
    )
    assert reader == {"s3:GetObject", "s3:ListBucket"}
    assert writer == reader | {"s3:PutObject", "s3:DeleteObject", "s3:CreateBucket"}


def _files() -> list[tuple[str, str]]:
    paths = [p for p in DEPLOY.rglob("*") if p.is_file()]
    paths.append(REPO / "scripts/zoekt-indexer/kustomization.yaml")
    return [(str(p.relative_to(REPO)), p.read_text()) for p in paths]


def test_no_file_holds_a_secret_a_real_host_or_a_registry() -> None:
    reserved = re.compile(r"(^|\.)(example\.(org|com|net)|example|test|invalid)$")
    for path, text in _files():
        assert not re.search(r"(?m)^\s*kind:\s*Secret\s*$", text), path
        assert "BEGIN " not in text, path
        assert not re.search(r"(?i)(password|secret_key|access_key|token)\s*:\s*[\"']?\w{6,}", text)
        for host in re.findall(r"https?://([A-Za-z0-9.-]+)", text):
            internal = "." not in host or host == "127.0.0.1"
            assert internal or reserved.search(host) or host == "docs.invalid", (path, host)
        for address in re.findall(r"cidr:\s*(\d+\.\d+\.\d+\.\d+)/\d+", text):
            ip = ipaddress.ip_address(address)
            assert not ip.is_global or address == "0.0.0.0", (path, address)
        for image in re.findall(r"(?m)^\s*(?:image|newName):\s*(\S+)", text):
            known = image.startswith(("brain", "ghcr.io/sourcegraph/zoekt:", "apache/tika:"))
            assert known or reserved.search(image.split("/", 1)[0]), (path, image)
