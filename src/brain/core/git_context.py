"""What one source's mirror store works with, and how a failed ``git`` call becomes an error.

``docs/work/M05-7.md`` decisions 9 to 11. A :class:`Context` holds the source's
:class:`~brain.core.git_location.Location`, the settings the store needs, the runner and the
remote transport. :func:`failure` maps a :class:`GitResult` to a fresh error by its reason only
(``git_errors_policy`` chose it from stderr, which is gone by then). :func:`checked_binary`
refuses a ``git`` older than 2.37, once per binary and process.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import UUID

from brain.core import git_process, guard_exceptions
from brain.core.connector_errors import (
    ConnectorError,
    FetchFailed,
    FetchRefused,
    MirrorFailed,
    ResponseTooLarge,
    SecretUnavailable,
)
from brain.core.git_calls import MAX_STDOUT, Arg, GitResult, Runner, Setup
from brain.core.git_location import Location, helper_dirs
from brain.core.git_remote import Remote
from brain.core.git_trace_policy import version_ok

logger = logging.getLogger("brain.core.git")
_CHECKED: set[Path] = set()
Known = FetchRefused | FetchFailed | MirrorFailed


@dataclass(frozen=True, repr=False)
class Context:
    source_id: UUID
    root: Path
    binary: Path
    timeout: float
    lock_timeout: float
    max_bytes: int
    max_item_bytes: int
    runner: Runner
    remote: Remote

    def __repr__(self) -> str:
        return "<git Context>"

    @property
    def location(self) -> Location:
        return Location(self.root, self.source_id)

    def setup(self) -> Setup:
        return _setup(self.root, self.binary, self.timeout, self.max_bytes)

    async def local(
        self,
        git_dir: Path | None,
        args: tuple[Arg, ...],
        *,
        stdout_limit: int = MAX_STDOUT,
        stdin: bytes | None = None,
        ok: bool = False,
        pass_fds: tuple[int, ...] = (),
    ) -> GitResult:
        """Run a local call; a non-zero status raises its :func:`failure` unless ``ok``. The
        child inherits the descriptors of ``pass_fds``."""
        call = git_process.local_call(
            self.setup(), git_dir, args, stdout_limit=stdout_limit, stdin=stdin
        )
        result = await self.runner.run(replace(call, pass_fds=pass_fds))
        if result.status != 0 and not ok:
            raise failure(result)
        return result


@functools.cache
def _setup(root: Path, binary: Path, timeout: float, max_bytes: int) -> Setup:
    home, hooks, tmp = helper_dirs(root)
    return Setup(binary, home, hooks, tmp, timeout, max_bytes)


def failure(result: GitResult) -> ConnectorError:
    """The error for a failed call: ``ResponseTooLarge`` if a size bound stopped it, else the
    reason ``git_errors_policy`` chose."""
    if result.too_large:
        return ResponseTooLarge()
    kind, reason = result.reason
    if kind == "fetch":
        return FetchFailed(reason)
    return MirrorFailed(reason)


async def checked_binary(context: Context) -> None:
    """``git version`` of the binary is 2.37 or later, else ``MirrorFailed("unavailable")``."""
    if context.binary in _CHECKED:
        return
    result = await context.local(None, ("version",), ok=True)
    if result.status != 0 or not version_ok(result.stdout):
        raise MirrorFailed("unavailable")
    _CHECKED.add(context.binary)


async def guarded[T](context: Context, operation: str, work: Callable[[], Awaitable[T]]) -> T:
    """``work`` with every failure turned into a fresh fixed-text error of its class and reason,
    raised outside any ``except`` block (no cause, no context), and one log record with
    ``source_id``, ``reason`` and ``operation`` only. Cancellation is never swallowed."""
    error: ConnectorError
    try:
        return await work()
    except (FetchRefused, FetchFailed, MirrorFailed) as exc:
        error = exc
    except SecretUnavailable:
        error = SecretUnavailable("the credential's secret is not available")
    except OSError:
        error = MirrorFailed("storage")
    except Exception:
        error = MirrorFailed("git")
    except BaseException as exc:
        if guard_exceptions.propagates(exc, guard_exceptions.cancelling()):
            raise
        error = MirrorFailed("git")
    reason = getattr(error, "reason", "secret")
    fields = {"source_id": str(context.source_id), "reason": reason, "operation": operation}
    logger.warning("git mirror failed", extra={"fields": fields})
    if isinstance(error, Known):
        raise type(error)(error.reason) from None
    raise error from None
