import logging
from collections.abc import Callable
from functools import partial
from pathlib import Path

import httpx
import psycopg
import pytest

from brain.testing import services
from brain.testing.netguard import NetworkAccessBlocked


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
    url = services.database_url()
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


# The Samba, Tika and Zoekt stand-ins (M02-16).

CANARY = "canary-Pw-8f3k2q9x"  # synthetic; stands for the generated SMB password

STAND_INS = {
    "SMB_HOST": "BRAIN_TEST_SMB_HOST",
    "SMB_PORT": "BRAIN_TEST_SMB_PORT",
    "SMB_SHARE": "BRAIN_TEST_SMB_SHARE",
    "SMB_USER": "BRAIN_TEST_SMB_USER",
    "SMB_PASSWORD_FILE": "BRAIN_TEST_SMB_PASSWORD_FILE",
    "TIKA_URL": "BRAIN_TEST_TIKA_URL",
    "ZOEKT_URL": "BRAIN_TEST_ZOEKT_URL",
    "ZOEKT_INDEX_DIR": "BRAIN_TEST_ZOEKT_INDEX_DIR",
    "OPENSEARCH_SECURE_URL": "BRAIN_TEST_OPENSEARCH_SECURE_URL",
    "OPENSEARCH_SECURE_CA_FILE": "BRAIN_TEST_OPENSEARCH_SECURE_CA_FILE",
    "OPENSEARCH_SECURE_USERNAME": "BRAIN_TEST_OPENSEARCH_SECURE_USERNAME",
    "OPENSEARCH_SECURE_PASSWORD_FILE": "BRAIN_TEST_OPENSEARCH_SECURE_PASSWORD_FILE",
}


@pytest.mark.parametrize(("constant", "spelling"), sorted(STAND_INS.items()))
def test_stand_in_constant_is_spelled_exactly(constant: str, spelling: str) -> None:
    assert getattr(services, constant) == spelling


def test_stand_in_variables_are_the_twelve_and_all_variables_keeps_five() -> None:
    assert tuple(STAND_INS.values()) == services.STAND_IN_VARIABLES
    assert len(services.ALL_VARIABLES) == 5
    assert not set(services.ALL_VARIABLES) & set(services.STAND_IN_VARIABLES)


@pytest.mark.parametrize("name", sorted(STAND_INS.values()))
def test_stand_in_variable_skips_locally_fails_in_ci_and_hides_its_value(name: str) -> None:
    with pytest.raises(pytest.skip.Exception) as skipped:
        services.require(name, {})
    assert name in str(skipped.value)
    failed = _failure(lambda: services.require(name, {"CI": "true", "OTHER": "sentinel-value"}))
    assert name in str(failed)
    assert "sentinel-value" not in str(failed)
    assert services.require(name, {name: "x"}) == "x"


def _failure(call: Callable[[], object]) -> BaseException:
    """The failure ``call`` raises. A skip (which pytest does not show as red) is an error here."""
    try:
        call()
    except pytest.fail.Exception as error:
        return error
    except pytest.skip.Exception:
        raise AssertionError("the test was skipped where it must fail") from None
    raise AssertionError("the call returned where it must fail")


def _write(tmp_path: Path, content: bytes, name: str = "smb_password") -> dict[str, str]:
    """Write ``content`` to ``tmp_path/name`` and return the env naming exactly that file.

    Every call that must be told apart from another uses its own ``name``.
    """
    path = tmp_path / name
    path.write_bytes(content)
    assert path.read_bytes() == content
    return {services.SMB_PASSWORD_FILE: str(path)}


def test_smb_password_removes_one_trailing_newline_only(tmp_path: Path) -> None:
    assert services.smb_password(_write(tmp_path, b"pw\n")) == "pw"
    assert services.smb_password(_write(tmp_path, b"pw")) == "pw"
    assert services.smb_password(_write(tmp_path, b"pw\n\n")) == "pw\n"
    value = services.smb_password(_write(tmp_path, CANARY.encode() + b"\n"))
    assert value == CANARY
    assert type(value) is str


@pytest.mark.parametrize("ci", [False, True])
def test_smb_password_without_the_variable_skips_or_fails_like_require(ci: bool) -> None:
    env = {"CI": "true"} if ci else {}
    if ci:
        assert services.SMB_PASSWORD_FILE in str(_failure(lambda: services.smb_password(env)))
        return
    with pytest.raises(pytest.skip.Exception) as info:
        services.smb_password(env)
    assert services.SMB_PASSWORD_FILE in str(info.value)


def _problem_files(tmp_path: Path) -> dict[str, tuple[dict[str, str], str]]:
    """Each bad file case: its env (its own file, written now) and the problem it must report."""
    (tmp_path / "a_directory").mkdir()
    (tmp_path / "loop").symlink_to(tmp_path / "loop")
    unreadable = "cannot be read"
    empty = _write(tmp_path, b"", "empty")
    newline = _write(tmp_path, b"\n", "only_a_newline")
    binary = _write(tmp_path, CANARY.encode() + b"\xff\xfe", "not_utf8")
    # Each case reads its own file, with the content its label names.
    assert Path(empty[services.SMB_PASSWORD_FILE]).stat().st_size == 0
    assert Path(newline[services.SMB_PASSWORD_FILE]).read_bytes() == b"\n"
    assert Path(binary[services.SMB_PASSWORD_FILE]).read_bytes().endswith(b"\xff\xfe")
    paths = [env[services.SMB_PASSWORD_FILE] for env in (empty, newline, binary)]
    assert len(set(paths)) == 3
    return {
        "missing": ({services.SMB_PASSWORD_FILE: str(tmp_path / "absent")}, unreadable),
        "directory": ({services.SMB_PASSWORD_FILE: str(tmp_path / "a_directory")}, unreadable),
        "unreadable": ({services.SMB_PASSWORD_FILE: str(tmp_path / "loop")}, unreadable),
        "nul in the path": ({services.SMB_PASSWORD_FILE: str(tmp_path / "x\0y")}, unreadable),
        "empty": (empty, "is empty"),
        "only a newline": (newline, "is empty"),
        "not UTF-8": (binary, "is not UTF-8"),
    }


@pytest.mark.parametrize("ci", [False, True])
def test_a_bad_password_file_always_fails_and_leaks_nothing(
    tmp_path: Path,
    ci: bool,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    for label, (env, problem) in _problem_files(tmp_path).items():
        full = {**env, **({"CI": "true"} if ci else {})}
        error = _failure(partial(services.smb_password, full))
        assert services.SMB_PASSWORD_FILE in str(error), label
        assert problem in str(error), label
        text = " ".join([str(error), repr(error), repr(error.args)])
        assert error.__cause__ is None, label
        assert error.__context__ is None, label
        assert str(tmp_path) not in text, label
        for part in (CANARY, CANARY[:4], CANARY[-4:]):
            assert part not in text, label
    captured = capsys.readouterr()
    assert CANARY[:4] not in captured.out + captured.err + caplog.text
    assert str(tmp_path) not in captured.out + captured.err + caplog.text


def test_a_good_password_file_prints_and_logs_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    assert services.smb_password(_write(tmp_path, CANARY.encode() + b"\n")) == CANARY
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    assert caplog.text == ""


def test_smb_host_accepts_loopback_literals_only() -> None:
    for host in ("127.0.0.1", "127.8.9.10", "::1", "::ffff:127.0.0.1"):
        assert services.smb_host({services.SMB_HOST: host}) == host
    for host in ("10.0.0.5", "192.0.2.1", "localhost", "files.example.invalid", "::2", "0.0.0.0"):
        with pytest.raises(NetworkAccessBlocked) as info:
            services.smb_host({services.SMB_HOST: host})
        assert host not in str(info.value)
        assert services.SMB_HOST in str(info.value)


@pytest.mark.parametrize("ci", [False, True])
def test_smb_host_without_the_variable_skips_or_fails_like_require(ci: bool) -> None:
    env = {"CI": "true"} if ci else {}
    if ci:
        _failure(lambda: services.smb_host(env))
        return
    with pytest.raises(pytest.skip.Exception):
        services.smb_host(env)
