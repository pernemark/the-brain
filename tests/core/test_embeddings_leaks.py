"""M08-1 criterion 13: no leak. The canary is put in one place at a time; every error and log
line of criteria 1 to 9 that the place can reach is checked. Synthetic values only."""

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from brain.config import Settings
from brain.core.embeddings import (
    EmbeddingInputError,
    EmbeddingsConfigError,
    EmbeddingsError,
    EmbeddingsFailed,
    EmbeddingSpace,
    InvalidEmbeddingSpace,
    embed,
)
from brain.core.http_embedder import HttpEmbedder
from brain.testing.embeddings_stand_in import EmbeddingsStandIn, Scripted
from tests.core.embeddings_support import Sleeps, secret_dir, settings_for

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-13"
PLACES = ("text", "prefix", "credential", "response", "adapter", "path")


def scripts() -> list[tuple[Scripted, ...]]:
    c = CANARY.encode()
    return [
        (),
        (Scripted(status=500, reason=CANARY, headers=(("X-Leak", CANARY),), body=c),) * 2,
        (Scripted(status=429, reason=CANARY, headers=(("Retry-After", CANARY),), body=c),) * 2,
        (Scripted(status=401, reason=CANARY, headers=(("X-Leak", CANARY),), body=c),),
        (Scripted(status=400, reason=CANARY, headers=(("X-Leak", CANARY),), body=c),),
        (Scripted(status=302, reason=CANARY, headers=(("Location", "/" + CANARY),), body=c),),
        (Scripted(status=200, reason=CANARY, headers=(("X-Leak", CANARY),), body=c),),
        (Scripted(body=b'{"data":[{"index":0,"embedding":["' + c + b'"]}]}'),),
        (
            Scripted(
                body=b'{"data":[{"index":0,"embedding":[1,2,3,4,5,6,7,8]}],"model":"' + c + b'"}'
            ),
        ),
        (Scripted(close=True),) * 2,
        (Scripted(delay=30.0),) * 2,
    ]


def logged(records: list[logging.LogRecord]) -> str:
    return " ".join(" ".join(str(v) for v in vars(r).values()) for r in records)


def chain(error: BaseException | None) -> list[BaseException]:
    found: list[BaseException] = []
    while error is not None and error not in found:
        found.append(error)
        error = error.__cause__ or error.__context__
    return found


def shown(*things: object) -> str:
    return " ".join(str(t) + repr(t) for t in things)


def clean(
    errors: list[BaseException], objects: list[object], caplog: pytest.LogCaptureFixture
) -> None:
    for error in errors:
        assert CANARY not in shown(*chain(error))
        if isinstance(error, EmbeddingsError):
            assert error.__cause__ is None
            assert error.__context__ is None
    assert CANARY not in shown(*objects)
    assert CANARY not in logged(caplog.records)


async def exercise(
    place: str, tmp_path: Path, *, direct: bool
) -> tuple[list[BaseException], list[object]]:
    errors: list[BaseException] = []
    objects: list[object] = []
    text = f"{CANARY} body text" if place == "text" else "plain body text"
    extra: dict[str, Any] = {"embeddings_timeout_seconds": 0.3, "embeddings_max_attempts": 2}
    if place == "prefix":
        extra["embeddings_query_prefix"] = CANARY
        extra["embeddings_document_prefix"] = CANARY
    if place == "credential":
        extra["secrets_dir"] = secret_dir(tmp_path, "embeddings_token", CANARY)
        extra["embeddings_credential_ref"] = "embeddings_token"
    path = f"/{CANARY}" if place == "path" else ""
    for script in scripts():
        with EmbeddingsStandIn(8) as stand_in:
            for scripted in script:
                stand_in.queue(scripted)
            settings = settings_for(stand_in.url + path, **extra)
            embedder = HttpEmbedder(settings, sleep=Sleeps())
            objects += [settings, embedder]
            try:
                for purpose in ("document", "query"):
                    if direct:  # the adapter's own errors, not only what the guard makes of them
                        await embedder.embed_batch((text, text), purpose)
                    else:
                        objects.append(await embed(embedder, (text, text), purpose, timeout=5.0))
            except EmbeddingsError as error:
                errors.append(error)
            finally:
                await embedder.aclose()
    return errors, objects


@pytest.mark.parametrize("direct", [False, True], ids=["guard", "adapter"])
@pytest.mark.parametrize("place", PLACES)
async def test_no_canary_in_any_error_log_or_repr(
    place: str, direct: bool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    errors, objects = await exercise(place, tmp_path, direct=direct)
    assert errors
    clean(errors, objects, caplog)


class Adapter:
    """An adapter whose failures carry the canary."""

    space = EmbeddingSpace("test-model", "1", 4)
    max_batch = 4
    max_text_chars = 20

    def __init__(self, make: Callable[[], BaseException]) -> None:
        self._make = make

    async def embed_batch(self, texts: tuple[str, ...], purpose: str) -> Any:
        raise self._make()

    async def aclose(self) -> None:
        return None


class Boom(BaseException):
    pass


@pytest.mark.parametrize(
    "make",
    [
        lambda: RuntimeError(CANARY),
        lambda: ValueError(CANARY),
        lambda: EmbeddingsFailed(CANARY),
        lambda: Boom(CANARY),
        lambda: ExceptionGroup(CANARY, [RuntimeError(CANARY)]),
    ],
    ids=["runtime", "value", "forged reason", "base exception", "group"],
)
async def test_an_adapter_exception_with_the_canary_is_not_kept(
    make: Callable[[], BaseException], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(EmbeddingsFailed) as info:
        await embed(Adapter(make), ("a",), "query", timeout=2.0)
    clean([info.value], [Adapter(make)], caplog)


async def test_input_refusals_do_not_describe_the_text(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    adapter = Adapter(lambda: RuntimeError("never called"))
    bad: list[object] = [
        (CANARY + "x" * 30,),  # over the limit
        (CANARY, " "),
        (CANARY, 1),
        (CANARY + "\ud800",),
        CANARY,
    ]
    errors: list[BaseException] = []
    for texts in bad:
        with pytest.raises(EmbeddingInputError) as info:
            await embed(adapter, texts, "query", timeout=1.0)  # type: ignore[arg-type]
        errors.append(info.value)
    with pytest.raises(EmbeddingInputError) as purpose:
        await embed(adapter, (CANARY,), CANARY, timeout=1.0)
    errors.append(purpose.value)
    assert len({str(e) for e in errors}) == 1  # one fixed text for every refusal
    clean(errors, [], caplog)


async def test_adapter_level_refusals_do_not_describe_the_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    embedder = HttpEmbedder(
        settings_for("http://127.0.0.1:9", embeddings_batch_size=2, embeddings_max_text_chars=10)
    )
    errors: list[BaseException] = []
    for texts in ((CANARY,), (CANARY, "a", "b"), ()):
        with pytest.raises(EmbeddingInputError) as info:
            await embedder.embed_batch(texts, "document")
        errors.append(info.value)
    await embedder.aclose()
    clean(errors, [embedder], caplog)


@pytest.mark.parametrize("field", ["model", "version", "query_prefix", "document_prefix"])
def test_a_bad_space_does_not_echo_its_input(field: str) -> None:
    values: dict[str, Any] = {"model": "m", "version": "1", "dimension": 8}
    values[field] = CANARY + "\n"
    with pytest.raises(InvalidEmbeddingSpace) as info:
        EmbeddingSpace(**values)
    assert CANARY not in shown(info.value)
    good = EmbeddingSpace("m", "1", 8, CANARY, CANARY)
    assert CANARY not in repr(good)


@pytest.mark.parametrize(
    "setting",
    [
        {"embeddings_endpoint": f"http://user:{CANARY}@127.0.0.1:9"},
        {"embeddings_endpoint": f"http://127.0.0.1:9/{CANARY}?x=1"},
        {"embeddings_endpoint": f"ftp://{CANARY}.test"},
        {"embeddings_query_prefix": CANARY + "\n"},
        {"embeddings_document_prefix": CANARY * 5},
        {"embeddings_credential_ref": f"../{CANARY}"},
        {"embeddings_credential_ref": CANARY + "=" * 30},
        {"embeddings_model": CANARY + " x"},
        {"embeddings_model_version": CANARY + " x"},
    ],
)
def test_a_refused_setting_is_not_in_the_error(setting: dict[str, Any]) -> None:
    base: dict[str, Any] = {
        "embeddings_endpoint": "http://127.0.0.1:9",
        "embeddings_model": "m",
        "embeddings_model_version": "1",
        "embeddings_dimension": 8,
    }
    with pytest.raises(ValidationError) as info:
        Settings(**{**base, **setting})
    assert CANARY not in shown(info.value)


def test_a_missing_credential_file_does_not_name_the_file(tmp_path: Path) -> None:
    settings = settings_for(
        "http://127.0.0.1:9", secrets_dir=tmp_path, embeddings_credential_ref=CANARY
    )
    with pytest.raises(EmbeddingsConfigError) as info:
        HttpEmbedder(settings)
    assert CANARY not in shown(info.value)
    assert CANARY not in repr(settings)
