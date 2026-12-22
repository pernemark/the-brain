"""Silence the loggers of the fetch transport's and the SMB backend's libraries (M04-1 criterion
13, ``docs/work/M04-20.md`` decision 9).

``httpcore`` traces every request and response header to its loggers at ``DEBUG``, and
``anyio.streams.tls`` logs a TLS shutdown error with its traceback. :func:`quiet_library_logs`
drops every record of those loggers where it is created. It is called by
``brain.core.log.configure`` and again where the real fetch transport is built, so neither the
service's own logging set-up nor a later one can let a header through. No I/O, no import of the
libraries themselves.
"""

from __future__ import annotations

import logging

# Every logger the transport's libraries write to (``tests/core/test_fetch_no_leak_transport.py``
# checks that the installed ``httpcore`` names no other).
QUIET_LOGGERS = (
    "httpcore",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
    "h11",
    "anyio.streams.tls",
    # The SMB library and its authentication package (``docs/work/M04-20.md`` decision 9): they
    # log message structures, names and NTLM tokens at ``DEBUG`` (``spnego._ntlm`` logs every
    # NTLM step). ``tests/connectors/files/test_smb_logs.py`` checks the installed packages.
    "smbprotocol.change_notify",
    "smbprotocol.connection",
    "smbprotocol.open",
    "smbprotocol.session",
    "smbprotocol.transport",
    "smbprotocol.tree",
    "spnego",
    "spnego._credssp",
    "spnego._gss",
    "spnego._negotiate",
    "spnego._ntlm",
    "spnego._sspi",
)


class _DropAll(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return False


_DROP_ALL = _DropAll()


def quiet_library_logs() -> None:
    """Drop every record of :data:`QUIET_LOGGERS` (idempotent).

    A filter on the logger that creates a record runs before any handler, propagation or
    level of an ancestor, and later logging configuration does not remove it
    (``dictConfig`` resets levels, handlers, propagation and ``disabled``, never the filters of
    a logger it is not told to configure, and only adds filters to one it is). The level above
    ``CRITICAL`` also stops ``httpcore`` from formatting its trace at all.
    """
    for name in QUIET_LOGGERS:
        logger = logging.getLogger(name)
        logger.addFilter(_DROP_ALL)  # ``addFilter`` adds a filter once
        logger.setLevel(logging.CRITICAL + 1)
