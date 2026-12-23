"""The guard: the only way the package calls an adapter. It never raises for anything the adapter
or the content does, with one exception: an adapter that raises exactly
:class:`~brain.extraction.errors.ExtractorUnavailable` (its service cannot be used now, M07-4)
gets a new instance raised from the guard, with no cause or context, and nothing is recorded.

It bounds the input (``max_bytes``) and the time (``timeout``), turns every adapter exception and
every invalid output into a recorded failure with a fixed reason code and nothing else (no
exception class, text, traceback, content or path), and never returns the adapter's own objects:
the result it builds is rebuilt from its canonical encoding, so a value the adapter changed after
construction is validated again. The rebuild runs in a thread and outside the time-out: its cost
is bounded by the model's bounds, so it is never a ``timeout`` record. The result's hash and media
type come from the request, its extractor name and version from the values read at selection.

``BaseException`` decision (as ``docs/work/M02-12.md`` criterion 9, with a failure record in place
of the fixed-text error). A bare ``CancelledError``, ``KeyboardInterrupt`` or ``SystemExit``
propagates as the same object, classified by ``issubclass(type(exc), ...)`` (a ``__class__``
property cannot fool it). Any other ``BaseException`` is decided after the time-out context has
exited (which undoes the guard's own cancellation): a group holding a ``KeyboardInterrupt`` or
``SystemExit`` at any depth propagates; else, if the surrounding task is being cancelled, it
propagates; else, if the guard's time-out fired, the result is ``timeout``; else
``extractor_error``. A group is walked with the base-class accessor only. ``GeneratorExit`` is
converted like any other: ``close()`` on a guard coroutine suspended in an adapter would raise
nothing but also record nothing; nothing in this package closes a guard coroutine that way.
"""

from __future__ import annotations

import asyncio
import math

from brain.extraction.document import Document
from brain.extraction.document_codec import decode, encode
from brain.extraction.document_policy import ADAPTER_REASONS
from brain.extraction.errors import (
    DocumentTooLarge,
    EncodedTooLarge,
    ExtractorUnavailable,
    InvalidLimits,
)
from brain.extraction.extractor import ExtractionRequest, SelectedExtractor
from brain.extraction.result import ExtractionFailure, ExtractionResult
from brain.extraction.slices import off_loop

_PASS_THROUGH = (asyncio.CancelledError, KeyboardInterrupt, SystemExit)
_EXITS = (KeyboardInterrupt, SystemExit)
_MAX_WALK = 10_000


def _holds_exit(group: BaseException) -> bool:
    """True if a group holds a ``KeyboardInterrupt`` or ``SystemExit`` at any depth. Members are
    read with ``BaseExceptionGroup.exceptions`` only (a subclass can override the property) and
    classified by their real type. If the walk fails, it is not found."""
    try:
        pending: list[BaseException] = [group]
        seen = 0
        while pending:
            current = pending.pop()
            seen += 1
            if seen > _MAX_WALK:
                return False
            if issubclass(type(current), _EXITS):
                return True
            if issubclass(type(current), BaseExceptionGroup):
                pending.extend(BaseExceptionGroup.exceptions.__get__(current))
    except Exception:
        return False
    return False


def _cancelling() -> bool:
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


def _classify(error: BaseException, timed_out: bool) -> str | None:
    """The failure reason for an error from the adapter, or ``None`` to propagate it. Called
    after the time-out context has exited."""
    if issubclass(type(error), _PASS_THROUGH):
        return None
    if issubclass(type(error), Exception):
        if timed_out:
            return "timeout"
        return (
            "output_too_large" if issubclass(type(error), DocumentTooLarge) else "extractor_error"
        )
    if issubclass(type(error), BaseExceptionGroup) and _holds_exit(error):
        return None
    if _cancelling():
        return None
    return "timeout" if timed_out else "extractor_error"


async def _call(
    selected: SelectedExtractor, request: ExtractionRequest, timeout: float
) -> tuple[object, str | None]:
    """The adapter's value, or the failure reason. Raises only what must propagate, and a new
    ``ExtractorUnavailable`` when the adapter raised exactly that."""
    scope = asyncio.timeout(timeout)
    value: object = None
    caught: BaseException | None = None
    try:
        async with scope:
            value = await selected.adapter.extract(request)
    except BaseException as error:  # decided below, after the scope has exited
        caught = error
    if type(caught) is ExtractorUnavailable:
        raise ExtractorUnavailable()  # a new one, outside the ``except``: no cause, no context
    if caught is None:
        # An adapter that ignored the cancellation and answered late still timed out.
        return (None, "timeout") if scope.expired() else (value, None)
    reason = _classify(caught, scope.expired())
    if reason is None:
        raise caught
    return None, reason


def _failure(reason: str) -> ExtractionFailure:
    return ExtractionFailure(reason)


def _checked_outcome(value: object) -> ExtractionFailure | Document:
    """The adapter's value if it is exactly a document or an adapter failure."""
    if type(value) is Document:
        return value
    if type(value) is ExtractionFailure and value.reason in ADAPTER_REASONS:
        return value
    return _failure("invalid_output")


def _stamp(
    selected: SelectedExtractor, request: ExtractionRequest, outcome: Document | ExtractionFailure
) -> ExtractionResult:
    return ExtractionResult(
        request.content_hash, request.essence, selected.name, selected.version, outcome
    )


def _rebuilt(result: ExtractionResult) -> tuple[ExtractionResult | None, str]:
    """The result rebuilt from its canonical encoding, or the reason it cannot be."""
    reason = "invalid_output"
    try:
        return decode(encode(result)), ""
    except EncodedTooLarge:
        reason = "output_too_large"
    except Exception:
        pass
    return None, reason


def _valid_limits(max_bytes: object, timeout: object) -> bool:
    if type(max_bytes) is not int or max_bytes < 0:
        return False
    if type(timeout) is not float and type(timeout) is not int:
        return False
    return math.isfinite(timeout) and timeout > 0


async def run(
    selected: SelectedExtractor,
    request: ExtractionRequest,
    *,
    max_bytes: int,
    timeout: float,
) -> ExtractionResult:
    """Extract ``request`` with the selected adapter and return a validated result. Raises only
    for a bad argument, cancellation, an interpreter exit or ``ExtractorUnavailable``; an
    adapter's failure, a wrong output and a time-out are results."""
    if (
        type(selected) is not SelectedExtractor
        or type(request) is not ExtractionRequest
        or not _valid_limits(max_bytes, timeout)
    ):
        raise InvalidLimits("selection, request or limits are not valid")
    if len(request.content) > max_bytes:
        return _stamp(selected, request, _failure("too_large"))
    if request.essence not in selected.media_types:
        return _stamp(selected, request, _failure("unsupported_media_type"))
    value, reason = await _call(selected, request, timeout)
    outcome = _failure(reason) if reason is not None else _checked_outcome(value)
    result, reason = await off_loop(_rebuilt, _stamp(selected, request, outcome))
    if result is not None:
        return result
    return _stamp(selected, request, _failure(reason))
