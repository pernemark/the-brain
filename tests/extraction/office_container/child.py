"""The child of the test container (M07-16 criterion 3). The content says what it does.

``leave``: a process of its own group and session, which ignores signals, holds a file in ``/tmp``
open and waits, and files and a closed directory behind it. ``look``: what is there.
"""

import json
import os
import signal
import sys
import time

from brain.extraction import docling_blocks_calc as blocks
from brain.extraction import docling_child as child
from brain.extraction import docling_wire as wire


def _stay() -> None:
    os.setsid()
    if os.fork():
        os._exit(0)
    for each in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(each, signal.SIG_IGN)
    os.closerange(0, 64)  # or the answer would never end
    held = open("/tmp/held", "w")  # noqa: SIM115
    while held:
        time.sleep(60)


def _others() -> list[str]:
    """The other processes that run, but the service (process 1) and those of another user."""
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) in (1, os.getpid()):
            continue
        try:
            with open(f"/proc/{name}/status") as status:
                fields = dict(line.split(":", 1) for line in status)
        except OSError:
            continue
        mine = str(os.getuid()) in fields["Uid"].split()
        if mine and fields["State"].split()[0] not in ("Z", "X"):
            found.append(name)
    return found


_real = child._answer


def answer(essence: str, content: bytes) -> bytes:
    if content not in (b"leave", b"look"):
        return _real(essence, content)
    said: dict[str, object]
    if content == b"leave":
        os.makedirs("/tmp/closed/inner")
        open("/tmp/closed/inner/file", "w").close()
        os.chmod("/tmp/closed", 0)
        open("/dev/shm/left", "w").close()
        if os.fork() == 0:
            _stay()
        time.sleep(0.5)
        said = {"left": len(_others())}
    else:
        said = {
            "others": _others(),
            "tmp": os.listdir("/tmp"),
            "shm": os.listdir("/dev/shm"),
            "user": os.getuid(),
        }
    block = blocks.Block("text", "lines=1", None, None, json.dumps(said))
    return wire.encode_document("lines", [block], [])


child._answer = answer
child.main(sys.argv[-1:])
