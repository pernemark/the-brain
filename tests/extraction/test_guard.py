"""The guard (M07-1 criterion 9)."""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any

import pytest

from brain.extraction import (
    MAX_ELEMENTS,
    Document,
    Element,
    ExtractionFailure,
    ExtractionRequest,
    ExtractionResult,
    InvalidLimits,
    PageAnchor,
    document_codec,
    encode,
    extractor_guard,
    run,
)
from tests.extraction.adapter_support import Held, Turns, bound_document
from tests.extraction.support import Adapter, request, selected, small_text

pytestmark = pytest.mark.anyio

MAX = 1_000_000


def document(*elements: Element) -> Document:
    return Document("paged", elements or (small_text(),))


async def go(adapter: Adapter, req: ExtractionRequest | None = None, **limits: Any) -> Any:
    options: dict[str, Any] = {"max_bytes": MAX, "timeout": 5.0} | limits
    return await run(selected(adapter), req or request(), **options)


def answering(value: object) -> Adapter:
    async def behaviour(_: ExtractionRequest) -> object:
        return value

    return Adapter(behaviour)


def raising(error: BaseException) -> Adapter:
    async def behaviour(_: ExtractionRequest) -> object:
        raise error

    return Adapter(behaviour)


async def hang(_: ExtractionRequest) -> object:
    await asyncio.Event().wait()
    return None


def reason_of(result: Any) -> str:
    assert isinstance(result.outcome, ExtractionFailure)
    return result.outcome.reason


async def test_content_over_max_bytes_is_too_large_without_a_call() -> None:
    adapter = answering(document())
    assert reason_of(await go(adapter, request(b"x" * 11), max_bytes=10)) == "too_large"
    assert adapter.calls == 0
    result = await go(adapter, request(b"x" * 10), max_bytes=10)
    assert result.ok
    assert adapter.calls == 1


async def test_an_unsupported_media_type_is_recorded_without_a_call() -> None:
    adapter = answering(document())
    result = await go(adapter, request(b"x", "text/plain"))
    assert reason_of(result) == "unsupported_media_type"
    assert result.media_type == "text/plain"
    assert adapter.calls == 0


async def test_an_exception_is_extractor_error_and_leaves_no_trace() -> None:
    result = await go(raising(RuntimeError("LEAK-CANARY-9")))
    assert reason_of(result) == "extractor_error"
    assert "LEAK-CANARY-9" not in repr(result)
    assert b"LEAK-CANARY-9" not in encode(result)
    assert "RuntimeError" not in repr(result)
    assert b"RuntimeError" not in encode(result)


async def test_a_hanging_adapter_times_out() -> None:
    async with asyncio.timeout(3):  # a guard without a time-out fails here, not by hanging
        result = await go(Adapter(hang), timeout=0.05)
    assert reason_of(result) == "timeout"


async def test_an_adapter_that_ignores_cancellation_still_times_out() -> None:
    async def stubborn(_: ExtractionRequest) -> object:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return document()
        return None

    assert reason_of(await go(Adapter(stubborn), timeout=0.05)) == "timeout"


async def test_a_timeout_error_of_the_adapter_is_not_the_guards_timeout() -> None:
    assert reason_of(await go(raising(TimeoutError()))) == "extractor_error"


class Sub(Document):
    pass


def changed_document() -> Document:
    element = Element("heading", PageAnchor(1, 1), None, "H", 1)
    changed = Document("paged", (element,))
    object.__setattr__(element, "level", 9)
    return changed


def changed_rows() -> Document:
    element = Element("table", PageAnchor(1, 1), None, "t", None, (("a",),))
    changed = Document("paged", (element,))
    object.__setattr__(element, "rows", [["a"]])
    return changed


def changed_elements() -> Document:
    changed = document()
    object.__setattr__(changed, "elements", [small_text()])
    return changed


def changed_layout() -> Document:
    changed = document()
    object.__setattr__(changed, "layout", "slides")
    return changed


INVALID = {
    "none": lambda: None,
    "dict": lambda: {"layout": "paged"},
    "str": lambda: "not a result",
    "document subclass": lambda: Sub("paged", ()),
    "guard-only failure": lambda: ExtractionFailure("timeout"),
    "guard-only failure 2": lambda: ExtractionFailure("extractor_error"),
    "level changed to 9": changed_document,
    "rows changed to a list": changed_rows,
    "elements changed to a list": changed_elements,
    "layout changed": changed_layout,
}


@pytest.mark.parametrize("name", list(INVALID))
async def test_a_wrong_output_is_invalid_output(name: str) -> None:
    result = await go(answering(INVALID[name]()))
    assert reason_of(result) == "invalid_output"


async def test_a_result_is_not_accepted_as_an_outcome() -> None:
    assert reason_of(await go(answering(await go(answering(document()))))) == "invalid_output"


async def test_a_document_over_a_bound_is_output_too_large() -> None:
    async def too_many(_: ExtractionRequest) -> object:
        return Document("paged", tuple(small_text() for _ in range(200_001)))

    assert reason_of(await go(Adapter(too_many))) == "output_too_large"
    big = document()
    object.__setattr__(big, "elements", tuple(small_text() for _ in range(200_001)))
    assert reason_of(await go(answering(big))) == "output_too_large"


async def test_an_adapter_failure_is_kept_and_stamped_with_the_request() -> None:
    content = b"\x00secret-looking bytes"
    result = await go(answering(ExtractionFailure("encrypted")), request(content))
    assert reason_of(result) == "encrypted"
    assert result.content_hash == hashlib.sha256(content).hexdigest()
    for reason in ("unsupported_media_type", "too_large", "corrupt"):
        assert reason_of(await go(answering(ExtractionFailure(reason)))) == reason


async def test_the_stamp_comes_from_the_request_and_the_selection() -> None:
    content = b"some bytes"
    adapter = answering(document())
    info = selected(adapter)
    adapter.name = "changed"  # read once, at selection
    adapter.version = "9"
    result = await run(info, request(content, "Text/X-Brain-Test; q=1"), max_bytes=MAX, timeout=5)
    assert result.content_hash == hashlib.sha256(content).hexdigest()
    assert result.media_type == "text/x-brain-test"
    assert (result.extractor, result.extractor_version) == ("test", "1.0")
    assert result.ok
    assert result.outcome == document()


async def test_the_returned_document_is_a_new_object() -> None:
    original = document()
    result = await go(answering(original))
    assert result.outcome == original
    assert result.outcome is not original
    assert result.outcome.elements[0] is not original.elements[0]


class Boom(BaseException):
    pass


class Liar(BaseException):  # claims to be a KeyboardInterrupt
    @property  # type: ignore[misc]
    def __class__(self) -> type:
        return KeyboardInterrupt


@pytest.mark.parametrize("error", [asyncio.CancelledError(), KeyboardInterrupt(), SystemExit(3)])
async def test_cancellation_and_exits_propagate_as_the_same_object(error: BaseException) -> None:
    with pytest.raises(type(error)) as caught:
        await go(raising(error))
    assert caught.value is error


async def test_cancelling_the_task_that_awaits_the_guard_propagates() -> None:
    started = asyncio.Event()

    async def wait(_: ExtractionRequest) -> object:
        started.set()
        await asyncio.Event().wait()
        return None

    task = asyncio.create_task(go(Adapter(wait)))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def converted(error: BaseException) -> str:
    """The reason the guard recorded for ``error``; fails the test if it propagated."""
    try:
        result = await go(raising(error))
    except BaseException:  # a guard that classifies wrongly lets it through
        pytest.fail("the guard let the exception propagate")
    return reason_of(result)


async def test_other_base_exceptions_are_extractor_errors() -> None:
    assert await converted(Boom("LEAK-CANARY-9")) == "extractor_error"
    assert await converted(Liar("LEAK-CANARY-9")) == "extractor_error"
    assert await converted(GeneratorExit()) == "extractor_error"


class Sneaky(BaseExceptionGroup):
    """A group that hides what it holds from every accessor."""

    @property
    def exceptions(self) -> tuple[BaseException, ...]:
        return ()

    def split(self, *args: Any, **kwargs: Any) -> Any:
        return None, self

    def subgroup(self, *args: Any, **kwargs: Any) -> Any:
        return None

    def derive(self, *args: Any, **kwargs: Any) -> Any:
        return self


@pytest.mark.parametrize(
    "build",
    [
        lambda: BaseExceptionGroup("g", [KeyboardInterrupt()]),
        lambda: BaseExceptionGroup("g", [Boom(), SystemExit()]),
        lambda: BaseExceptionGroup(
            "g", [BaseExceptionGroup("n", [BaseExceptionGroup("m", [KeyboardInterrupt()])])]
        ),
        lambda: Sneaky("g", [KeyboardInterrupt()]),
    ],
    ids=["interrupt", "exit", "nested", "hidden"],
)
async def test_a_group_holding_an_interrupt_propagates(build: Any) -> None:
    error = build()
    with pytest.raises(BaseExceptionGroup) as caught:
        await go(raising(error))
    assert caught.value is error


async def test_a_member_that_only_claims_to_be_an_interrupt_does_not_count() -> None:
    group = BaseExceptionGroup("g", [Liar("LEAK-CANARY-9")])
    assert await converted(group) == "extractor_error"


async def cancelled_run(error_on_cancel: BaseException) -> Any:
    started = asyncio.Event()

    async def behaviour(_: ExtractionRequest) -> object:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise error_on_cancel from None
        return None

    task = asyncio.create_task(go(Adapter(behaviour)))
    await started.wait()
    task.cancel()
    return task


async def test_while_the_task_is_cancelled_other_base_exceptions_propagate() -> None:
    boom = Boom("LEAK-CANARY-9")
    task = await cancelled_run(boom)
    with pytest.raises(Boom) as caught:
        await task
    assert caught.value is boom
    for group in (
        BaseExceptionGroup("g", [asyncio.CancelledError()]),
        BaseExceptionGroup("g", [BaseExceptionGroup("n", [asyncio.CancelledError()])]),
        BaseExceptionGroup("g", [Boom()]),
    ):
        task = await cancelled_run(group)
        with pytest.raises(BaseExceptionGroup) as caught_group:
            await task
        assert caught_group.value is group


async def test_without_a_cancellation_a_group_is_an_extractor_error() -> None:
    for group in (
        BaseExceptionGroup("g", [asyncio.CancelledError()]),
        BaseExceptionGroup("g", [Boom("LEAK-CANARY-9")]),
        ExceptionGroup("g", [RuntimeError("LEAK-CANARY-9")]),
    ):
        result = await go(raising(group))
        assert reason_of(result) == "extractor_error"
        assert "LEAK-CANARY-9" not in repr(result)


async def test_a_group_answering_the_guards_timeout_is_a_timeout() -> None:
    for build in (
        lambda: BaseExceptionGroup("g", [asyncio.CancelledError()]),
        lambda: BaseExceptionGroup("g", [Boom("LEAK-CANARY-9")]),
        lambda: ExceptionGroup("g", [RuntimeError("LEAK-CANARY-9")]),
        lambda: Boom("LEAK-CANARY-9"),
        lambda: RuntimeError("LEAK-CANARY-9"),
    ):

        async def behaviour(_: ExtractionRequest, build: Any = build) -> object:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise build() from None
            return None

        result = await go(Adapter(behaviour), timeout=0.05)
        assert reason_of(result) == "timeout"
        assert "LEAK-CANARY-9" not in repr(result)


@pytest.mark.parametrize(
    "limits",
    [
        {"max_bytes": -1, "timeout": 1.0},
        {"max_bytes": True, "timeout": 1.0},
        {"max_bytes": 1.5, "timeout": 1.0},
        {"max_bytes": 1, "timeout": 0},
        {"max_bytes": 1, "timeout": -1.0},
        {"max_bytes": 1, "timeout": float("inf")},
        {"max_bytes": 1, "timeout": float("nan")},
        {"max_bytes": 1, "timeout": True},
        {"max_bytes": 1, "timeout": "1"},
    ],
)
async def test_bad_limits_are_a_caller_error(limits: Any) -> None:
    with pytest.raises(InvalidLimits):
        await run(selected(answering(document())), request(), **limits)


async def test_bad_arguments_are_a_caller_error() -> None:
    adapter = answering(document())
    with pytest.raises(InvalidLimits):
        await run(adapter, request(), max_bytes=1, timeout=1)  # type: ignore[arg-type]
    with pytest.raises(InvalidLimits):
        await run(selected(adapter), b"x", max_bytes=1, timeout=1)  # type: ignore[arg-type]


# --- M07-9: the rebuild runs off the event loop --------------------------------------------------


async def test_the_guard_leaves_the_loop_free() -> None:
    adapter = answering(bound_document())  # built before: only the rebuild is measured
    turns = Turns()
    async with turns.ticking():
        result = await go(adapter)
        taken = turns.count
    assert taken >= 100
    assert result.ok
    assert len(result.outcome.elements) == MAX_ELEMENTS


@pytest.mark.parametrize(
    ("given", "outcome"),
    [
        (document(), document()),
        (ExtractionFailure("encrypted"), ExtractionFailure("encrypted")),
        (None, ExtractionFailure("invalid_output")),
        (changed_layout(), ExtractionFailure("invalid_output")),
    ],
    ids=["document", "failure", "no result", "changed"],
)
async def test_the_result_and_its_bytes_are_as_before(given: object, outcome: Any) -> None:
    asked = request()
    result = await go(answering(given), asked)
    expected = ExtractionResult(asked.content_hash, asked.essence, "test", "1.0", outcome)
    assert result == expected
    assert encode(result) == encode(expected)


async def test_over_the_encoded_bound_is_output_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(document_codec, "MAX_ENCODED_BYTES", 100)
    asked = request()
    result = await go(answering(document()), asked)
    failed = ExtractionFailure("output_too_large")
    expected = ExtractionResult(asked.content_hash, asked.essence, "test", "1.0", failed)
    assert result == expected
    assert encode(result) == encode(expected)


async def test_a_cancellation_during_the_rebuild_propagates_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = Held(monkeypatch, extractor_guard, "encode")
    await held.cancel(asyncio.create_task(go(answering(document()))))
