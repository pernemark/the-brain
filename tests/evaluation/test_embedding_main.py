"""M11-5 criterion 7: the entry point, against the loopback stand-in. Synthetic data only."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from brain.evaluation.embedding_main import main
from brain.testing.embeddings_stand_in import EmbeddingsStandIn, Scripted
from tests.evaluation.embedding_support import write_set

SET = Path(__file__).resolve().parents[2] / "evaluation" / "embeddings" / "synthetic-nordic"
CANARIES = ("CANARY-CREDENTIAL-7", "CANARY-QUERY-PREFIX", "CANARY-DOCUMENT-PREFIX")
OUTPUTS = ("run.json", "embeddings.json", "embeddings.md")


def configure(monkeypatch: pytest.MonkeyPatch, url: str | None, root: Path, **extra: str) -> None:
    secrets = root / "secrets"
    secrets.mkdir(exist_ok=True)
    (secrets / "embeddings_token").write_text("CANARY-CREDENTIAL-7\n", encoding="utf-8")
    monkeypatch.setenv("BRAIN_SECRETS_DIR", str(secrets))
    values = {
        "BRAIN_EMBEDDINGS_MODEL": "test-model",
        "BRAIN_EMBEDDINGS_MODEL_VERSION": "1",
        "BRAIN_EMBEDDINGS_DIMENSION": "64",
        "BRAIN_EMBEDDINGS_QUERY_PREFIX": "CANARY-QUERY-PREFIX ",
        "BRAIN_EMBEDDINGS_DOCUMENT_PREFIX": "CANARY-DOCUMENT-PREFIX ",
        "BRAIN_EMBEDDINGS_CREDENTIAL_REF": "embeddings_token",
        "BRAIN_EMBEDDINGS_MAX_ATTEMPTS": "1",
        **extra,
    }
    if url is not None:
        values["BRAIN_EMBEDDINGS_ENDPOINT"] = url
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def out_dir(root: Path) -> Path:
    directory = root / "out"
    directory.mkdir(exist_ok=True)
    return directory


def test_a_run_over_the_synthetic_set_writes_three_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    with EmbeddingsStandIn(64) as stand_in:
        configure(monkeypatch, stand_in.url, tmp_path)
        code = main([str(SET), str(out_dir(tmp_path))])
        port = str(stand_in.port)
    assert code == 0
    report = json.loads((out_dir(tmp_path) / "embeddings.json").read_bytes())
    assert report["space"]["model"] == "test-model"
    assert report["space"]["dimension"] == 64
    assert report["failed_queries"]["count"] == 0
    seen = capsys.readouterr()
    everything = [
        seen.out,
        seen.err,
        *(r.getMessage() for r in caplog.records),
        *((out_dir(tmp_path) / name).read_text(encoding="utf-8") for name in OUTPUTS),
    ]
    for text in everything:
        for canary in (*CANARIES, "embeddings_token", port):
            assert canary not in text


def test_an_invalid_endpoint_is_never_printed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    configure(monkeypatch, "ftp://canary-host-7.invalid/x", tmp_path)
    assert main([str(SET), str(out_dir(tmp_path))]) == 2
    seen = capsys.readouterr()
    for text in (seen.out, seen.err, *(r.getMessage() for r in caplog.records)):
        assert "canary-host-7" not in text
    assert seen.err.strip() == "the embeddings settings are not valid"  # fixed text, no pydantic
    assert not list(out_dir(tmp_path).iterdir())


def test_no_endpoint_exits_2_and_makes_no_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with EmbeddingsStandIn(64) as stand_in:
        configure(monkeypatch, None, tmp_path)
        monkeypatch.delenv("BRAIN_EMBEDDINGS_ENDPOINT", raising=False)
        assert main([str(SET), str(out_dir(tmp_path))]) == 2
        assert stand_in.requests == []


def test_an_existing_output_file_is_never_overwritten(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    existing = out_dir(tmp_path) / "embeddings.json"
    existing.write_bytes(b"keep")
    with EmbeddingsStandIn(64) as stand_in:
        configure(monkeypatch, stand_in.url, tmp_path)
        assert main([str(SET), str(out_dir(tmp_path))]) == 2
    assert existing.read_bytes() == b"keep"
    assert not (out_dir(tmp_path) / "run.json").exists()


def test_an_output_file_that_appears_during_the_run_is_not_overwritten(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from brain.evaluation import embedding_report

    tiny = write_set(tmp_path / "tiny")
    target = out_dir(tmp_path) / "embeddings.md"
    real = embedding_report.render_markdown

    def late(report: object) -> str:
        target.write_bytes(b"keep")
        return real(report)  # type: ignore[arg-type]

    monkeypatch.setattr("brain.evaluation.embedding_main.render_markdown", late)
    with EmbeddingsStandIn(64) as stand_in:
        configure(monkeypatch, stand_in.url, tmp_path)
        assert main([str(tiny), str(out_dir(tmp_path))]) == 2
    assert target.read_bytes() == b"keep"


def test_a_failing_document_call_exits_2_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with EmbeddingsStandIn(64) as stand_in:
        stand_in.queue(Scripted(status=500))
        configure(monkeypatch, stand_in.url, tmp_path)
        assert main([str(SET), str(out_dir(tmp_path))]) == 2
    assert "unavailable" in capsys.readouterr().err
    assert not list(out_dir(tmp_path).iterdir())


def test_a_failed_query_exits_1(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    tiny = write_set(tmp_path / "tiny")
    with EmbeddingsStandIn(64) as stand_in:
        configure(monkeypatch, stand_in.url, tmp_path)
        stand_in.queue(Scripted(), times=2)  # the document call and the one warm-up query
        stand_in.queue(Scripted(status=500))  # the timed query
        assert main([str(tiny), str(out_dir(tmp_path))]) == 1
    report = json.loads((out_dir(tmp_path) / "embeddings.json").read_bytes())
    assert report["failed_queries"]["count"] == 1


@pytest.mark.parametrize("args", [[], ["only-one"], ["a", "b", "c"]])
def test_usage_errors_exit_2(args: list[str]) -> None:
    assert main(args) == 2


def test_a_missing_out_dir_or_a_bad_set_exits_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    configure(monkeypatch, "http://127.0.0.1:9", tmp_path)
    assert main([str(SET), str(tmp_path / "nowhere")]) == 2
    assert main([str(tmp_path / "no-set"), str(out_dir(tmp_path))]) == 2
