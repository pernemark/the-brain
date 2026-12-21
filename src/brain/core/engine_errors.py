"""Errors of the sync engine. Every message is fixed text: no path, id, principal or content."""

from __future__ import annotations


class EngineError(Exception):
    """Base of the engine's own failures. The worker records the class name only."""


class SourceUnavailable(EngineError):
    """The job names a source the catalog does not hold."""

    def __init__(self) -> None:
        super().__init__("the source is not in the catalog")


class BatchTooLarge(EngineError):
    """A change batch holds more changes than ``BRAIN_SYNC_BATCH_SIZE``: the run fails closed."""

    def __init__(self) -> None:
        super().__init__("a change batch is larger than the batch size")


class NoProgress(EngineError):
    """The connector says it has more changes but returned none and the same checkpoint."""

    def __init__(self) -> None:
        super().__init__("the connector made no progress")


class PoolTooSmall(EngineError):
    """The database pool cannot serve the configured number of handlers (two connections each)."""

    def __init__(self, setting: str) -> None:
        super().__init__(f"{setting} is too small for the sync handlers")
