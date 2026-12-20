import httpx
import psycopg
import pytest

from brain.testing import services


def test_get_reads_the_variable_and_treats_empty_as_unset() -> None:
    env = {services.DATABASE_URL: "postgresql://x", services.S3_ENDPOINT: ""}
    assert services.get(services.DATABASE_URL, env) == "postgresql://x"
    assert services.get(services.S3_ENDPOINT, env) is None
    assert services.get(services.OPENSEARCH_URL, env) is None


def test_all_five_variables_are_known() -> None:
    assert services.ALL_VARIABLES == (
        "BRAIN_TEST_DATABASE_URL",
        "BRAIN_TEST_OPENSEARCH_URL",
        "BRAIN_TEST_S3_ENDPOINT",
        "BRAIN_TEST_S3_ACCESS_KEY",
        "BRAIN_TEST_S3_SECRET_KEY",
    )


def test_require_returns_the_value_when_set() -> None:
    env = {services.OPENSEARCH_URL: "http://127.0.0.1:9200"}
    assert services.require(services.OPENSEARCH_URL, env) == "http://127.0.0.1:9200"


def test_missing_variable_skips_locally() -> None:
    with pytest.raises(pytest.skip.Exception) as info:
        services.require(services.DATABASE_URL, {})
    assert "BRAIN_TEST_DATABASE_URL" in str(info.value)


def test_missing_variable_fails_in_ci() -> None:
    with pytest.raises(pytest.fail.Exception):
        services.require(services.DATABASE_URL, {"CI": "true"})
    with pytest.raises(pytest.fail.Exception):
        services.require(services.DATABASE_URL, {"CI": "TRUE", services.DATABASE_URL: ""})


def test_ci_other_than_true_still_skips() -> None:
    for value in ("", "false", "0"):
        with pytest.raises(pytest.skip.Exception):
            services.require(services.S3_ENDPOINT, {"CI": value})


def test_in_ci_reads_the_process_environment_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI", "true")
    monkeypatch.delenv(services.DATABASE_URL, raising=False)
    assert services.in_ci()
    with pytest.raises(pytest.fail.Exception):
        services.require(services.DATABASE_URL)
    monkeypatch.delenv("CI")
    with pytest.raises(pytest.skip.Exception):
        services.require(services.DATABASE_URL)


def test_failure_message_never_contains_a_value() -> None:
    with pytest.raises(pytest.fail.Exception) as info:
        services.require(
            services.S3_ACCESS_KEY, {"CI": "true", services.S3_SECRET_KEY: "sentinel-secret-value"}
        )
    assert "sentinel-secret-value" not in str(info.value)


# The three real services (criterion 7). They are skipped locally without the variables and fail
# in CI; the guard allows them only on loopback.


def test_postgresql_answers_select_1() -> None:
    url = services.require(services.DATABASE_URL)
    with psycopg.connect(url, connect_timeout=5) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)


def test_opensearch_cluster_health() -> None:
    base = services.require(services.OPENSEARCH_URL)
    response = httpx.get(f"{base}/_cluster/health", timeout=10)
    assert response.status_code == 200
    assert response.json()["status"] in {"green", "yellow"}


def test_object_store_endpoint_answers_http() -> None:
    endpoint = services.require(services.S3_ENDPOINT)
    services.require(services.S3_ACCESS_KEY)
    services.require(services.S3_SECRET_KEY)
    response = httpx.get(endpoint, timeout=10)
    # An unsigned request is refused or answered, but the store is reachable over HTTP.
    assert response.status_code < 500
