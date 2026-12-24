"""A seam for a node that moves while its access facts are read (``docs/work/M12-43.md``).

A race is forced at a chosen request, never by timing: :class:`Moving` changes the ``ChangeTime``
(or an attribute) that the handles of one path report, and runs an action before a request. A
descriptor is answered by the stand-in itself, as it is at that request. The requests are counted
from 1 on each handle: a read is three of them (basic information, the descriptor, basic
information). Synthetic trees only.
"""

from __future__ import annotations

import struct
from collections.abc import Callable, Collection, Mapping
from typing import Any

from brain.connectors.files import smb_wire as w
from brain.connectors.files.smb_paths import DESCRIBE
from tests.connectors.files.smb_support import Wires

READS = 8
STOP = 40  # a handle asked for more than this has lost its bound
HIDDEN = 0x2
CHANGE_AT, ATTRIBUTES_AT = 24, 32
IN_EVERY_READ = range(2, STOP + 3, 3)


def in_reads(count: int, of: int = 2) -> range:
    """A move before the request ``of`` of each of the first ``count`` reads."""
    return range(of, 3 * count + 1, 3)


def _basic(name: str, args: tuple[Any, ...]) -> bool:
    return name == "query_info" and args[1:3] == (w.INFO_FILE, w.FILE_BASIC)


def _access_fact(name: str, args: tuple[Any, ...]) -> bool:
    return _basic(name, args) or (name == "query_info" and args[1] == w.INFO_SECURITY)


class Moving:
    """The node at ``path`` (``\\``-joined from the share root) moves before each request in
    ``moves``, on the first ``handles`` handles opened to read its access facts while ``when()``;
    ``actions`` run before their request.

    The last ``ChangeTime`` reported is the real
    one and those before it are earlier, so a read after the last move gives what an undisturbed
    one gives. With ``what="attributes"`` each handle's ``ChangeTime`` stands still, whatever the
    actions do, and an attribute differs until the last move."""

    def __init__(
        self,
        wires: Wires,
        path: str,
        moves: Collection[int],
        actions: Mapping[int, Callable[[], object]] | None = None,
        *,
        what: str = "change",
        handles: int | None = None,
        when: Callable[[], bool] = lambda: True,
    ) -> None:
        self.asked: list[int] = []  # for each handle followed, its requests so far
        self._moves, self._actions, self._what = moves, actions or {}, what
        self._path, self._handles, self._when = path, handles, when
        self._followed: dict[bytes, int] = {}  # an open handle's place in ``asked``
        self._held: dict[int, bytes] = {}  # by that place, the first ``ChangeTime`` reported
        wires.hooks.append(self._before)
        wires.afters.append(self._after)

    def _before(self, name: str, args: tuple[Any, ...]) -> None:
        if not _access_fact(name, args) or args[0] not in self._followed:
            return
        place = self._followed[args[0]]
        self.asked[place] += 1
        assert self.asked[place] <= STOP, "read without end"
        if self.asked[place] in self._actions:
            self._actions[self.asked[place]]()

    def _after(self, name: str, args: tuple[Any, ...], result: Any) -> Any:
        if name == "create":
            self._followed.pop(result.file_id, None)
            free = self._handles is None or len(self.asked) < self._handles
            if free and self._when() and (args[0], args[1]) == (self._path, DESCRIBE):
                self._followed[result.file_id] = len(self.asked)
                self.asked.append(0)
        elif _basic(name, args) and args[0] in self._followed:
            place = self._followed[args[0]]
            request = self.asked[place]
            left = sum(1 for at in self._moves if at > request)
            changed = bytearray(result)
            if self._what == "change":
                (now,) = struct.unpack_from("<Q", result, CHANGE_AT)
                struct.pack_into("<Q", changed, CHANGE_AT, now - 10 * left)
            else:
                first = self._held.setdefault(place, result[CHANGE_AT:ATTRIBUTES_AT])
                changed[CHANGE_AT:ATTRIBUTES_AT] = first
                (now,) = struct.unpack_from("<I", result, ATTRIBUTES_AT)
                struct.pack_into("<I", changed, ATTRIBUTES_AT, now ^ (HIDDEN * (left % 2)))
            return bytes(changed)
        return result
