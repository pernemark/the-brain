"""The limits the ``docling`` child puts on itself before Docling is imported (M07-5 decision 4;
I/O: it changes the process it runs in).

It limits the address space, CPU time, open files and core size, and replaces the ``socket``
functions that connect or resolve with ones that raise, so no Python code opens a connection. The
socket guard is at the Python level only: a native library could bypass it. It is defence in depth
for these pure-Python format libraries, not a network boundary.
"""

from __future__ import annotations

import os
import resource
import socket
from typing import NoReturn

from brain.extraction.docling_wire import CPU_SECONDS, DOCLING_MEMORY_BYTES, OPEN_FILES

EXHAUSTED_MARGIN_BYTES = 64 * 1024 * 1024


def _limit_resources() -> None:
    for which, value in (
        (resource.RLIMIT_AS, DOCLING_MEMORY_BYTES),
        (resource.RLIMIT_CPU, CPU_SECONDS),
        (resource.RLIMIT_NOFILE, OPEN_FILES),
        (resource.RLIMIT_CORE, 0),
    ):
        hard = resource.getrlimit(which)[1]
        limit = value if hard == resource.RLIM_INFINITY else min(value, hard)
        resource.setrlimit(which, (limit, limit))


def _refuse(*args: object, **kwargs: object) -> NoReturn:
    raise OSError("the extraction child opens no connection")


def _guard_network() -> None:
    socket.socket.connect = _refuse  # type: ignore[method-assign]
    socket.socket.connect_ex = _refuse  # type: ignore[method-assign]
    socket.create_connection = _refuse
    socket.getaddrinfo = _refuse


def confine() -> None:
    """Limit this process and refuse its connections; there is no way back."""
    _limit_resources()
    _guard_network()


def memory_exhausted() -> bool:
    """True if the process has come within the margin of its address-space limit. The libraries
    report a failed allocation as a broken file, or log it and go on without the part, so after
    this neither a failure nor a document of theirs can be believed."""
    status = os.open("/proc/self/status", os.O_RDONLY)
    try:
        text = os.read(status, 65536)
    finally:
        os.close(status)
    peak_kib = int(text.partition(b"VmPeak:")[2].split()[0])
    limit = resource.getrlimit(resource.RLIMIT_AS)[0]
    return limit != resource.RLIM_INFINITY and peak_kib * 1024 >= limit - EXHAUSTED_MARGIN_BYTES
