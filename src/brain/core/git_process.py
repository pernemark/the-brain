"""The ``git`` child process of the mirror store (M05-7 decisions 1, 5-7, 9).

The only module under ``src/brain`` that starts ``git`` or builds a ``git`` argument list or
environment (architecture rule ``git``; its one other path is the ``docling`` adapter's child).
Every call runs
``<git_binary> -c ... [--git-dir=<repo>] <subcommand> ...`` with the hardening options of
decision 7 and exactly the environment of decision 6 (a credential only in ``GIT_CONFIG_*``
variables for its origin), in its own process group under ``RLIMIT_FSIZE`` and a wall-clock
time-out. On time-out, cancellation or a ``watch`` reporting the size bound passed, the group is
killed and the process reaped; at most ``git_max_processes`` run at once per worker process.
stdout is read up to its limit, stderr up to :data:`MAX_STDERR`; stderr only chooses a reason
(``git_errors_policy``) and is dropped. A remote call is traced (``GIT_TRACE2_EVENT``, nesting
raised: newer Git sends the handshake event deeper than the default 2 regions) into a private 0700
directory, read (at most 4 MiB) and deleted when the process has exited.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import resource
import shutil
import signal
import tempfile
import weakref
from collections.abc import Callable, Mapping
from pathlib import Path

from brain.core import git_errors_policy
from brain.core.connector_errors import FetchFailed, MirrorFailed
from brain.core.fetch_policy import Url
from brain.core.fetch_values import PinnedTarget
from brain.core.git_calls import (
    MAX_STDOUT,
    Arg,
    GitCall,
    GitResult,
    RemoteSpec,
    Setup,
    read_bounded,
)
from brain.core.git_trace_policy import MAX_TRACE_BYTES

MAX_STDERR = 1024 * 1024
WATCH_SECONDS = 0.2
PIPE = asyncio.subprocess.PIPE
DEVNULL = asyncio.subprocess.DEVNULL


def environment(setup: Setup, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The child's whole environment (decision 6), plus ``extra`` (credential variables)."""
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(setup.home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/bin/false",
        "SSH_ASKPASS": "/bin/false",
        "GIT_PROTOCOL_FROM_USER": "0",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "LC_ALL": "C",
        "GIT_LITERAL_PATHSPECS": "1",
    }
    env.update(extra or {})
    return env


def hardening(setup: Setup, git_dir: Path | None) -> tuple[str, ...]:
    """The ``-c`` options of decision 7 for every call."""
    pairs = [
        f"core.hooksPath={setup.hooks}",
        "transfer.fsckObjects=true",
        "fetch.fsckObjects=true",
        "gc.auto=0",
        "maintenance.auto=false",
        "core.fsmonitor=false",
        "submodule.recurse=false",
        "protocol.version=2",
        "transfer.bundleURI=false",
        "credential.helper=",
    ]
    if git_dir is not None:
        pairs.append(f"safe.directory={git_dir}")
    return tuple(item for pair in pairs for item in ("-c", pair))


def local_call(
    setup: Setup,
    git_dir: Path | None,
    args: tuple[Arg, ...],
    *,
    stdout_limit: int = MAX_STDOUT,
    stdin: bytes | None = None,
) -> GitCall:
    """A call that reaches no remote, in ``git_dir`` (or none: ``version``, ``init``)."""
    repo = () if git_dir is None else (f"--git-dir={git_dir}",)
    return GitCall(
        argv=(str(setup.binary), *hardening(setup, git_dir), *repo, *args),
        env=environment(setup),
        cwd=git_dir if git_dir is not None else setup.home,
        timeout=setup.timeout,
        max_bytes=setup.max_bytes,
        stdin=stdin,
        stdout_limit=stdout_limit,
    )


def remote_call(
    setup: Setup,
    git_dir: Path,
    spec: RemoteSpec,
    args: tuple[Arg, ...],
    *,
    watch: Callable[[], bool] | None = None,
) -> GitCall:
    """A call that reaches ``spec``'s remote, traced, every object in one pack."""
    unpack = ("-c", "fetch.unpackLimit=1", "-c", "transfer.unpackLimit=1")
    head = (str(setup.binary), *hardening(setup, git_dir), *unpack, *spec.config)
    return GitCall(
        argv=(*head, f"--git-dir={git_dir}", *args),
        env=environment(setup, spec.env),
        cwd=git_dir,
        timeout=setup.timeout,
        max_bytes=setup.max_bytes,
        trace_dir=setup.tmp,
        watch=watch,
    )


def https_remote(
    url: Url, pinned: PinnedTarget, ca_bundle: Path, authorization: str | None
) -> RemoteSpec:
    """The ``http(s)`` remote of decision 5: only ``url``'s scheme allowed, the host answered by
    ``pinned``'s addresses only (``http.curloptResolve``), no redirect, no proxy, TLS checked on
    the host name against ``ca_bundle``; the ``Authorization`` value only in the environment."""
    pairs = [
        "protocol.allow=never",
        f"protocol.{url.scheme}.allow=always",
        "http.followRedirects=false",
        "http.proxy=",
        "http.sslVerify=true",
        f"http.sslCAInfo={ca_bundle}",
    ]
    if url.literal is None:
        addresses = ",".join(
            f"[{address}]" if address.version == 6 else str(address) for address in pinned.addresses
        )
        pairs.append(f"http.curloptResolve={url.host}:{url.port}:{addresses}")
    env: dict[str, str] = {}
    if authorization is not None:
        env = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"http.{url.origin_text}/.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: {authorization}",
        }
    config = tuple(item for pair in pairs for item in ("-c", pair))
    return RemoteSpec(target=url.text, config=config, env=env)


def local_remote(path: Path) -> RemoteSpec:
    """A local repository as the remote (the D7 fake's transport, ``brain.testing.fake_git``)."""
    pairs = ("protocol.allow=never", "protocol.file.allow=always")
    return RemoteSpec(
        target=str(path), config=tuple(item for pair in pairs for item in ("-c", pair))
    )


def _kill(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


class ProcessRunner:
    """Runs a :class:`GitCall` as described in the module docstring."""

    __slots__ = ("_limit", "_slots")

    def __init__(self, max_processes: int) -> None:
        self._limit = max_processes
        self._slots: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]
        self._slots = weakref.WeakKeyDictionary()

    def _slot(self) -> asyncio.Semaphore:
        """This runner's semaphore on the running loop (one runner per limit and process)."""
        loop = asyncio.get_running_loop()
        slot = self._slots.get(loop)
        if slot is None:
            slot = self._slots[loop] = asyncio.Semaphore(self._limit)
        return slot

    def __repr__(self) -> str:
        return "<ProcessRunner>"

    async def run(self, call: GitCall) -> GitResult:
        async with self._slot():
            trace_dir = None
            if call.trace_dir is not None:
                trace_dir = Path(tempfile.mkdtemp(dir=call.trace_dir))
            try:
                return await self._run(call, trace_dir)
            finally:
                if trace_dir is not None:
                    shutil.rmtree(trace_dir, ignore_errors=True)

    async def _run(self, call: GitCall, trace_dir: Path | None) -> GitResult:
        env = dict(call.env)
        if trace_dir is not None:
            env["GIT_TRACE2_EVENT"] = str(trace_dir / "trace")
            env["GIT_TRACE2_EVENT_NESTING"] = "16"
        size = call.max_bytes

        def limit() -> None:
            resource.setrlimit(resource.RLIMIT_FSIZE, (size, size))

        failed = False  # raised outside the handler: no __context__
        try:
            process = await asyncio.create_subprocess_exec(
                *call.argv,
                stdin=PIPE if call.stdin is not None else DEVNULL,
                stdout=PIPE,
                stderr=PIPE,
                cwd=call.cwd,
                env=env,
                start_new_session=True,
                preexec_fn=limit,
                pass_fds=call.pass_fds,
            )
        except OSError:
            failed = True
        if failed:
            raise MirrorFailed("unavailable")
        try:
            status, out, over, err, watched = await self._wait(process, call)
        except BaseException:
            _kill(process.pid)
            with contextlib.suppress(BaseException):
                await asyncio.shield(process.wait())
            raise
        _kill(process.pid)  # anything the process left behind in its group
        trace = None
        if trace_dir is not None:
            trace = _read_trace(trace_dir / "trace")
        too_large = watched or status == -signal.SIGXFSZ
        return GitResult(status, out, over, git_errors_policy.reason_of(err), trace, too_large)

    async def _wait(
        self, process: asyncio.subprocess.Process, call: GitCall
    ) -> tuple[int, bytes, bool, bytes, bool]:
        watched = asyncio.Event()

        async def feed() -> None:
            if process.stdin is not None and call.stdin is not None:
                with contextlib.suppress(ConnectionError):
                    process.stdin.write(call.stdin)
                    await process.stdin.drain()
                process.stdin.close()

        async def watch() -> None:
            while call.watch is not None:
                await asyncio.sleep(WATCH_SECONDS)
                if await asyncio.to_thread(call.watch):
                    watched.set()
                    _kill(process.pid)
                    return

        timed_out = False
        watcher = asyncio.create_task(watch())
        try:
            async with asyncio.timeout(call.timeout):
                _, (out, over), (err, _) = await asyncio.gather(
                    feed(),
                    read_bounded(process.stdout, call.stdout_limit),
                    read_bounded(process.stderr, MAX_STDERR),
                )
                status = await process.wait()
        except TimeoutError:
            timed_out = True
        finally:
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher
        if timed_out:
            _kill(process.pid)
            await process.wait()
            raise FetchFailed("timeout")
        return status, out, over, err, watched.is_set()


def _read_trace(path: Path) -> bytes | None:
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_TRACE_BYTES + 1)
    except OSError:
        return None
    return None if len(data) > MAX_TRACE_BYTES else data
