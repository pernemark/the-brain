"""M08-1 criterion 3: the guard. Adapters here are written in the test. Synthetic texts only."""

import asyncio
import contextlib
import math
import time
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from brain.core.embeddings import (
    EmbeddingInputError,
    EmbeddingsFailed,
    EmbeddingSpace,
    embed,
)

pytestmark = pytest.mark.anyio

Answer = Callable[[tuple[str, ...]], Awaitable[object]]


class Adapter:
    def __init__(
        self,
        answer: Answer | None = None,
        *,
        dimension: int = 4,
        max_batch: int = 32,
        max_text_chars: int = 50,
    ) -> None:
        self.space = EmbeddingSpace("test-model", "1", dimension)
        self.max_batch = max_batch
        self.max_text_chars = max_text_chars
        self.calls: list[tuple[str, ...]] = []
        self._answer = answer

    async def embed_batch(self, texts: tuple[str, ...], purpose: str) -> Any:
        self.calls.append(texts)
        if self._answer is not None:
            return await self._answer(texts)
        return tuple((float(len(t)), 1.0, 2.0, 3.0) for t in texts)

    async def aclose(self) -> None:
        return None


def returning(value: object) -> Answer:
    async def answer(texts: tuple[str, ...]) -> object:
        return value

    return answer


def raising(error: BaseException) -> Answer:
    async def answer(texts: tuple[str, ...]) -> object:
        raise error

    return answer


async def run(adapter: Adapter, texts: object = ("a",), purpose: object = "document") -> object:
    return await embed(adapter, texts, purpose, timeout=1.0)  # type: ignore[arg-type]


class Float(float):
    pass


@pytest.mark.parametrize(
    ("texts", "purpose"),
    [
        ("a", "query"),
        (("a",) * 0, "query"),
        (["a"] * 1025, "query"),
        ({"a"}, "query"),
        (("a", 1), "query"),
        (("",), "query"),
        ((" \t\n",), "query"),
        (("x" * 51,), "query"),
        (("\ud800",), "query"),
        (("a",), "other"),
        (("a",), None),
        (("a",), "Query"),
    ],
)
async def test_input_refusals_make_no_call(texts: object, purpose: object) -> None:
    adapter = Adapter()
    with pytest.raises(EmbeddingInputError):
        await run(adapter, texts, purpose)
    assert adapter.calls == []


async def test_a_str_subclass_is_refused() -> None:
    class S(str):
        pass

    adapter = Adapter()
    with pytest.raises(EmbeddingInputError):
        await run(adapter, (S("a"),))
    assert adapter.calls == []


async def test_a_text_at_the_limit_and_a_list_are_accepted() -> None:
    batch = await run(Adapter(), ["x" * 50])
    assert len(batch.vectors) == 1  # type: ignore[attr-defined]


async def test_texts_are_split_at_max_batch_in_order() -> None:
    adapter = Adapter(max_batch=32)
    texts = tuple("t" * (1 + i % 7) + str(i) for i in range(70))
    batch = await run(adapter, texts)
    assert [len(call) for call in adapter.calls] == [32, 32, 6]
    assert [t for call in adapter.calls for t in call] == list(texts)
    assert len(batch.vectors) == 70  # type: ignore[attr-defined]
    expected = [math.hypot(float(len(t)), 1.0, 2.0, 3.0) for t in texts]
    assert [v[1] * e for v, e in zip(batch.vectors, expected, strict=True)] == pytest.approx(  # type: ignore[attr-defined]
        [1.0] * 70
    )


@pytest.mark.parametrize(
    "answer",
    [
        ((1.0, 1.0, 1.0, 1.0),) * 2,  # wrong count
        [(1.0, 1.0, 1.0, 1.0)],  # a list
        None,
        ([1.0, 1.0, 1.0, 1.0],),  # a list vector
        ((1.0, 1.0, 1.0),),  # one too short
        ((1.0, 1.0, 1.0, 1.0, 1.0),),  # one too long
        ((1, 1.0, 1.0, 1.0),),  # an int member
        ((Float(1.0), 1.0, 1.0, 1.0),),  # a float subclass
        ((True, 1.0, 1.0, 1.0),),
        ((math.nan, 1.0, 1.0, 1.0),),
        ((math.inf, 1.0, 1.0, 1.0),),
        ((0.0, 0.0, 0.0, 0.0),),
        ((1e308, 1e308, 1e308, 1e308),),
    ],
)
async def test_a_bad_answer_is_an_invalid_response(answer: object) -> None:
    with pytest.raises(EmbeddingsFailed) as info:
        await run(Adapter(returning(answer)))
    assert info.value.reason == "invalid_response"


async def test_every_slice_is_checked() -> None:
    good = (1.0, 0.0, 0.0, 0.0)

    async def answer(texts: tuple[str, ...]) -> object:
        return (good,) * len(texts) if len(texts) == 2 else ((0.0,) * 4,) * len(texts)

    with pytest.raises(EmbeddingsFailed) as info:
        await run(Adapter(answer, max_batch=2), ("a", "b", "c"))
    assert info.value.reason == "invalid_response"


async def test_an_adapter_error_is_fixed_text_without_cause_or_context() -> None:
    with pytest.raises(EmbeddingsFailed) as info:
        await run(Adapter(raising(RuntimeError("LEAK-CANARY-3"))))
    error = info.value
    assert error.reason == "adapter_error"
    assert "LEAK-CANARY-3" not in str(error) + repr(error)
    assert error.__cause__ is None
    assert error.__context__ is None


async def test_a_known_reason_is_kept_and_a_forged_one_is_not() -> None:
    with pytest.raises(EmbeddingsFailed) as known:
        await run(Adapter(raising(EmbeddingsFailed("rate_limited"))))
    assert known.value.reason == "rate_limited"
    assert known.value.__context__ is None
    with pytest.raises(EmbeddingsFailed) as forged:
        await run(Adapter(raising(EmbeddingsFailed("LEAK-CANARY-3"))))
    assert forged.value.reason == "adapter_error"
    assert "LEAK-CANARY-3" not in str(forged.value)


async def test_a_subclass_of_the_failure_is_an_adapter_error() -> None:
    class Sneaky(EmbeddingsFailed):
        pass

    with pytest.raises(EmbeddingsFailed) as info:
        await run(Adapter(raising(Sneaky("rate_limited"))))
    assert info.value.reason == "adapter_error"


async def test_a_stalled_adapter_times_out() -> None:
    async def stall(texts: tuple[str, ...]) -> object:
        await asyncio.Event().wait()
        return None

    started = time.monotonic()
    with pytest.raises(EmbeddingsFailed) as info:
        await embed(Adapter(stall), ("a",), "query", timeout=0.05)
    assert info.value.reason == "timeout"
    assert time.monotonic() - started < 1.0


async def test_the_time_out_covers_the_whole_call_not_each_slice() -> None:
    async def slow(texts: tuple[str, ...]) -> object:
        await asyncio.sleep(0.06)
        return tuple((1.0, 0.0, 0.0, 0.0) for _ in texts)

    with pytest.raises(EmbeddingsFailed) as info:
        await embed(Adapter(slow, max_batch=1), ("a", "b", "c", "d"), "query", timeout=0.15)
    assert info.value.reason == "timeout"


async def test_an_adapter_time_out_of_its_own_is_an_adapter_error() -> None:
    with pytest.raises(EmbeddingsFailed) as info:
        await run(Adapter(raising(TimeoutError())))
    assert info.value.reason == "adapter_error"


async def test_late_answer_after_a_swallowed_cancellation_is_refused() -> None:
    async def stubborn(texts: tuple[str, ...]) -> object:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(10)
        return tuple((1.0, 0.0, 0.0, 0.0) for _ in texts)

    with pytest.raises(EmbeddingsFailed) as info:
        await embed(Adapter(stubborn), ("a",), "query", timeout=0.05)
    assert info.value.reason == "timeout"


@pytest.mark.parametrize(
    "error", [asyncio.CancelledError(), KeyboardInterrupt(), SystemExit(3)], ids=repr
)
async def test_cancellation_and_exits_propagate_as_the_same_object(error: BaseException) -> None:
    with pytest.raises(BaseException) as info:  # noqa: PT011
        await run(Adapter(raising(error)))
    assert info.value is error


async def test_cancelling_the_awaiting_task_propagates_cancelled_error() -> None:
    started = asyncio.Event()

    async def wait(texts: tuple[str, ...]) -> object:
        started.set()
        await asyncio.Event().wait()
        return None

    task = asyncio.ensure_future(run(Adapter(wait)))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_another_base_exception_is_an_adapter_error() -> None:
    class Boom(BaseException):
        pass

    with pytest.raises(EmbeddingsFailed) as info:
        await run(Adapter(raising(Boom("LEAK-CANARY-3"))))
    assert info.value.reason == "adapter_error"
    assert info.value.__context__ is None


@pytest.mark.parametrize(
    "broken",
    [
        {"max_batch": 0},
        {"max_batch": True},
        {"max_batch": 2000},
        {"max_text_chars": "50"},
        {"space": None},
    ],
)
async def test_a_bad_limit_or_space_is_an_adapter_error(broken: dict[str, object]) -> None:
    adapter = Adapter()
    for name, value in broken.items():
        setattr(adapter, name, value)
    with pytest.raises(EmbeddingsFailed) as info:
        await run(adapter)
    assert info.value.reason == "adapter_error"
    assert adapter.calls == []


async def test_a_property_that_raises_is_an_adapter_error() -> None:
    class Broken(Adapter):
        @property
        def max_batch(self) -> int:
            raise RuntimeError("LEAK-CANARY-3")

        @max_batch.setter
        def max_batch(self, value: int) -> None:
            pass

    with pytest.raises(EmbeddingsFailed) as info:
        await run(Broken())
    assert info.value.reason == "adapter_error"
    assert info.value.__context__ is None
    assert "LEAK-CANARY-3" not in str(info.value)


@pytest.mark.parametrize("timeout", [0, -1.0, math.nan, math.inf, True, "1", None])
async def test_a_bad_timeout_is_refused_before_any_call(timeout: object) -> None:
    adapter = Adapter()
    with pytest.raises(EmbeddingInputError):
        await embed(adapter, ("a",), "query", timeout=timeout)  # type: ignore[arg-type]
    assert adapter.calls == []


async def test_every_vector_has_unit_norm() -> None:
    batch = await run(Adapter(), tuple("t" * n for n in range(1, 40)))
    for vector in batch.vectors:  # type: ignore[attr-defined]
        assert abs(math.sqrt(sum(v * v for v in vector)) - 1.0) < 1e-9
        assert all(type(v) is float for v in vector)
    assert batch.space.key.startswith("emb1-")  # type: ignore[attr-defined]


async def test_the_batch_is_the_same_for_the_same_input() -> None:
    first = await run(Adapter(), ("a", "bb"))
    second = await run(Adapter(), ("a", "bb"))
    assert first == second
    assert repr(first) == "<EmbeddingBatch 2 vectors>"
