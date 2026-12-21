"""M08-1 criterion 1 and 2: the model space and the port's names. Synthetic values only."""

import dataclasses
import os
import subprocess
import sys

import pytest

from brain.core import embeddings
from brain.core.embeddings import EmbeddingSpace, InvalidEmbeddingSpace

OK = {"model": "m", "version": "1", "dimension": 8, "query_prefix": "", "document_prefix": ""}


def make(**change: object) -> EmbeddingSpace:
    return EmbeddingSpace(**{**OK, **change})  # type: ignore[arg-type]


class Str(str):
    pass


@pytest.mark.parametrize(
    "change",
    [
        {"model": "a" * 128},
        {"model": "A.b:c/d@e+f-g"},
        {"version": "v" * 64},
        {"version": "!~"},
        {"dimension": 1},
        {"dimension": 4096},
        {"query_prefix": "q" * 64, "document_prefix": "d" * 64},
        {"query_prefix": "passage: åäö \u4e2d"},
    ],
)
def test_each_bound_is_accepted_at_the_limit(change: dict[str, object]) -> None:
    assert make(**change).key.startswith("emb1-")


@pytest.mark.parametrize(
    "change",
    [
        {"model": ""},
        {"model": "a" * 129},
        {"model": "-a"},
        {"model": "a b"},
        {"model": "a\n"},
        {"version": ""},
        {"version": "v" * 65},
        {"version": "a b"},
        {"version": "\u00e5"},
        {"version": "a\n"},
        {"dimension": 0},
        {"dimension": 4097},
        {"dimension": True},
        {"dimension": 8.0},
        {"model": Str("m")},
        {"version": Str("1")},
        {"query_prefix": Str("")},
        {"query_prefix": "q" * 65},
        {"document_prefix": "d" * 65},
        {"query_prefix": "a\nb"},
        {"document_prefix": "a\x00b"},
        {"document_prefix": "\ud800"},
        {"model": None},
    ],
)
def test_each_bound_is_refused_one_past_it(change: dict[str, object]) -> None:
    with pytest.raises(InvalidEmbeddingSpace) as info:
        make(**change)
    assert str(info.value) == "the embedding model space is not valid"


def test_the_space_is_frozen_with_slots() -> None:
    space = make()
    with pytest.raises(dataclasses.FrozenInstanceError):
        space.model = "x"  # type: ignore[misc]
    assert not hasattr(space, "__dict__")


def test_the_key_is_a_pinned_value() -> None:
    space = EmbeddingSpace("test-model", "2026-01", 384, "query: ", "passage: ")
    assert space.key == "emb1-d61161808a0679ec557780ec7e863c0f"


@pytest.mark.parametrize(
    "change",
    [
        {"model": "other"},
        {"version": "2"},
        {"dimension": 9},
        {"query_prefix": "q"},
        {"document_prefix": "d"},
    ],
)
def test_the_key_changes_with_every_field(change: dict[str, object]) -> None:
    assert make(**change).key != make().key


def test_the_key_is_the_same_under_another_hash_seed() -> None:
    code = (
        "from brain.core.embeddings import EmbeddingSpace as E;"
        "print(E('test-model','2026-01',384,'query: ','passage: ').key)"
    )
    keys = {
        subprocess.run(
            [sys.executable, "-c", code],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        for seed in ("1", "2", "random")
    }
    assert keys == {"emb1-d61161808a0679ec557780ec7e863c0f"}


def test_the_repr_shows_no_prefix() -> None:
    assert "SECRETPREFIX" not in repr(make(query_prefix="SECRETPREFIX"))


def test_the_public_names_and_the_error_hierarchy() -> None:
    assert sorted(embeddings.__all__) == sorted(
        [
            "FAILURE_REASONS",
            "MAX_DIMENSION",
            "MAX_TEXTS_PER_CALL",
            "PURPOSES",
            "Embedder",
            "EmbeddingBatch",
            "EmbeddingInputError",
            "EmbeddingSpace",
            "EmbeddingsConfigError",
            "EmbeddingsError",
            "EmbeddingsFailed",
            "InvalidEmbeddingSpace",
            "embed",
        ]
    )
    assert embeddings.PURPOSES == ("query", "document")
    assert embeddings.FAILURE_REASONS == (
        "unavailable",
        "timeout",
        "rate_limited",
        "unauthorised",
        "rejected",
        "invalid_response",
        "adapter_error",
    )
    for name in (
        "InvalidEmbeddingSpace",
        "EmbeddingInputError",
        "EmbeddingsFailed",
        "EmbeddingsConfigError",
    ):
        assert issubclass(getattr(embeddings, name), embeddings.EmbeddingsError)
    assert issubclass(embeddings.EmbeddingsError, Exception)


def test_every_failure_reason_has_its_own_fixed_text() -> None:
    texts = {str(embeddings.EmbeddingsFailed(reason)) for reason in embeddings.FAILURE_REASONS}
    assert len(texts) == len(embeddings.FAILURE_REASONS)
