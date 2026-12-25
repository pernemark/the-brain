"""Errors of the sync engine. Every message is fixed text: no path, id, principal or content."""

from __future__ import annotations


class EngineError(Exception):
    """Base of the engine's own failures. The worker records the class name only."""


class SourceUnavailable(EngineError):
    """The job names a source the catalog does not hold."""

    def __init__(self) -> None:
        super().__init__("the source is not in the catalog")


class SourceChanging(EngineError):
    """The source was changed twice while its credentials were read: the job is tried again."""

    def __init__(self) -> None:
        super().__init__("the source is being changed")


class BatchTooLarge(EngineError):
    """A change batch holds more changes than ``BRAIN_SYNC_BATCH_SIZE``: the run fails closed."""

    def __init__(self) -> None:
        super().__init__("a change batch is larger than the batch size")


class NoProgress(EngineError):
    """The connector said it has more changes and did not move the checkpoint, in two batches in a
    row."""

    def __init__(self) -> None:
        super().__init__("the connector made no progress")


class RunAbandoned(EngineError):
    """The run no longer belongs to this attempt (the stale-run sweep marked it ``failed``, or a
    later attempt took it over): its result is not recorded and its triggers are not enqueued."""

    def __init__(self) -> None:
        super().__init__("the run is no longer owned by this attempt")


class PoolTooSmall(EngineError):
    """The database pool cannot serve the configured number of handlers (two connections each)."""

    def __init__(self, setting: str) -> None:
        super().__init__(f"{setting} is too small for the sync handlers")
