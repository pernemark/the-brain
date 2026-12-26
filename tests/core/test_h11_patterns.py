"""h11's two slow patterns and the ones that replace them (``docs/work/M12-102.md``).

Limits of time are of this thread's CPU, never of the clock on the wall, and each is far above what
is needed and far below what it must catch. Lines are synthetic.
"""

from __future__ import annotations

import ast
import importlib
import itertools
import pkgutil
import random
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

import h11
import pytest
from h11 import _abnf, _readers

import brain.core.h11_patterns  # noqa: F401
from tests.test_architecture import SRC_ROOT, h11_importers, module_name, modules

REPO = Path(__file__).resolve().parents[2]
HEADER, CHUNK = "header_field_re", "chunk_header_re"
OWN = {  # h11's own, from its own texts: `_readers` has the item's by now
    HEADER: re.compile(_abnf.header_field.encode("ascii")),
    CHUNK: re.compile(_abnf.chunk_header.encode("ascii")),
}
BLANKS = 31_000


def in_force(name: str) -> re.Pattern[bytes]:
    found = getattr(_readers, name)
    assert isinstance(found, re.Pattern)
    return found


def cpu(call: Callable[[], object], limit: float = 0.0) -> float:
    """The seconds of CPU of ``call``: the least of three when the first is over ``limit``."""
    taken: list[float] = []
    while not taken or (min(taken) > limit and len(taken) < 3):
        began = time.thread_time()
        call()
        taken.append(time.thread_time() - began)
    return min(taken)


# --- 1. the same is accepted ------------------------------------------------------------------


def strings(alphabet: Iterable[bytes], most: int) -> Iterator[bytes]:
    """Every string of up to ``most`` of the characters."""
    for length in range(most + 1):
        yield from map(b"".join, itertools.product(alphabet, repeat=length))


def differences(name: str, lines: Iterable[bytes]) -> tuple[list[bytes], int]:
    """The lines that the two patterns take differently, and how many h11's own accepts."""
    old, new = OWN[name], in_force(name)
    assert old.pattern != new.pattern  # or nothing would be compared
    wrong, accepted = [], 0
    for line in lines:
        was, now = old.fullmatch(line), new.fullmatch(line)
        accepted += was is not None
        if (was and was.groupdict()) != (now and now.groupdict()):
            wrong.append(line)
    return wrong, accepted


HEADER_BYTES = (b" ", b"\t", b"a", b":", b"\0", b"\r", b"\n", b"\x80")
CHUNK_BYTES = (b"1", b";", b" ", b"\t", b"x", b"\r", b"\n", b"\0")


def test_the_short_headers_are_taken_as_h11_takes_them() -> None:
    lines = [b"a:" + rest for rest in strings(HEADER_BYTES, 5)]
    assert len(lines) == 37_449
    assert differences(HEADER, lines) == ([], 3_906)


def test_the_short_lines_of_a_chunk_are_taken_as_h11_takes_them() -> None:
    lines = [b"1" + rest + end for rest in strings(CHUNK_BYTES, 5) for end in (b"", b"\r\n")]
    assert len(lines) == 74_898
    assert differences(CHUNK, lines) == ([], 3_479)


def a_header(rng: random.Random) -> bytes:
    """A line that is accepted: a name, words with blanks between them, and blanks around."""

    def blanks(least: int) -> bytes:
        return bytes(rng.choices(b" \t", k=rng.randint(least, 6)))

    words = [bytes(rng.choices(b"ab:;=\x01\x80\xff", k=rng.randint(1, 5))) for _ in range(3)]
    value = b"".join(word + blanks(1) for word in words[: rng.randint(0, 3)])
    return bytes(rng.choices(b"aB-1", k=rng.randint(1, 5))) + b":" + blanks(0) + value


def a_chunk(rng: random.Random) -> bytes:
    size = bytes(rng.choices(b"0129afAF", k=rng.randint(1, 20)))
    extension = b";" + bytes(rng.choices(b" \tx=;\r\0\x80", k=rng.randint(0, 20)))
    return size + rng.choice((extension, b"")) + b" \t"[: rng.randint(0, 2)] + b"\r\n"


@pytest.mark.parametrize(
    ("name", "start", "alphabet", "good"),
    [(HEADER, b"a:", HEADER_BYTES, a_header), (CHUNK, b"1", CHUNK_BYTES, a_chunk)],
)
def test_random_lines_are_taken_as_h11_takes_them(
    name: str, start: bytes, alphabet: tuple[bytes, ...], good: Callable[[random.Random], bytes]
) -> None:
    """100,000 for each pattern: every fifth is a good line, and every tenth one with one byte
    changed."""
    rng = random.Random(102)
    letters = b"".join(alphabet) + b"\x0b\x0c\x1f\xa0"

    def line(number: int) -> bytes:
        if number % 5 == 0:
            return good(rng)
        if number % 10 == 1:
            made = bytearray(good(rng))
            made[rng.randrange(len(made))] = rng.choice(letters)
            return bytes(made)
        end = rng.choice((b"", b"\r\n"))
        return start + bytes(rng.choices(letters, k=rng.randint(6, 30))) + end

    wrong, accepted = differences(name, map(line, range(100_000)))
    assert wrong == []
    assert accepted >= 20_000


# --- 2. h11's texts are known -----------------------------------------------------------------

CHANGED = """
import re, sys
from h11 import _readers
name, other, change = sys.argv[1:]
was, beside = getattr(_readers, name), getattr(_readers, other)
text, flags = (was.pattern + b"x?", 0) if change == "text" else (was.pattern, re.DOTALL)
if change == "gone":
    delattr(_readers, name)
else:
    setattr(_readers, name, re.compile(text, flags))
try:
    import brain.core.h11_patterns
except RuntimeError as error:
    assert name in str(error) and other not in str(error), error
    assert "docs/work/M12-102.md" in str(error), error
else:
    raise SystemExit("it was imported")
assert getattr(_readers, other) is beside
"""

TWICE = """
import importlib, re
from h11 import _readers
own = (_readers.header_field_re, _readers.chunk_header_re)
import brain.core.h11_patterns as patterns
first = (_readers.header_field_re, _readers.chunk_header_re)
assert not set(own) & set(first)
import brain.core.h11_patterns
re.purge()  # the reload compiles objects of its own
importlib.reload(patterns)
assert (_readers.header_field_re, _readers.chunk_header_re) == first
assert _readers.header_field_re is first[0] and _readers.chunk_header_re is first[1]
"""


def child(code: str, *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code, *argv],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.mark.parametrize("change", ["text", "flag", "gone"])
@pytest.mark.parametrize(("name", "other"), [(HEADER, CHUNK), (CHUNK, HEADER)])
def test_a_pattern_that_nobody_looked_at_is_refused(name: str, other: str, change: str) -> None:
    """The import raises and the other pattern is not replaced either."""
    done = child(CHANGED, name, other, change)
    assert done.returncode == 0, done.stderr


def test_a_second_import_and_a_reload_do_nothing() -> None:
    done = child(TWICE)
    assert done.returncode == 0, done.stderr


# --- 5. each importing module by itself -------------------------------------------------------

ALONE = """
import importlib, sys
importlib.import_module(sys.argv[1])
readers = sys.modules.get("h11._readers")
if readers is None:
    raise SystemExit(0 if "h11" not in sys.modules else "h11 without its readers")
ours = sys.modules.get("brain.core.h11_patterns")
assert ours is not None, "h11 is loaded and nobody replaced its patterns"
assert set(ours.LINEAR) == {"header_field_re", "chunk_header_re"}
for name, linear in ours.LINEAR.items():
    assert getattr(readers, name) is linear, name
print("h11")
"""


def commands() -> list[str]:
    """Every module that ``python -m`` can start; the worker's by what its ``__main__`` runs."""
    found = []
    for path, _, tree in modules(SRC_ROOT):
        starts = any(
            isinstance(node, ast.If) and "__name__" in ast.unparse(node.test) for node in tree.body
        )
        if starts or path.name == "__main__.py":
            found.append(module_name(SRC_ROOT, path))
    return ["brain.worker.main" if name == "brain.worker.__main__" else name for name in found]


IMPORTERS = h11_importers(SRC_ROOT)


def test_the_lists_are_not_empty() -> None:
    assert {"brain.core.fetch_transport", "brain.core.http_reads"} <= set(IMPORTERS)
    assert {"brain.worker.main", "brain.worker.console", "brain.api.__main__"} <= set(commands())


@pytest.mark.parametrize("module", IMPORTERS)
def test_an_importing_module_brings_the_patterns(module: str) -> None:
    done = child(ALONE, module)
    assert (done.returncode, done.stdout) == (0, "h11\n"), done.stderr


@pytest.mark.parametrize("module", sorted(set(commands()) - set(IMPORTERS)))
def test_a_command_that_loads_h11_has_the_patterns(module: str) -> None:
    done = child(ALONE, module)
    assert done.returncode == 0, done.stderr


# --- 6. every pattern that h11 has ------------------------------------------------------------

SIZE = 16_000
BEGINNINGS = (
    *(b"", b"a:", b"a:x", b"1", b"1;", b"1;x", b"GET ", b"GET / HTTP/1.1"),
    *(b"HTTP/1.1 200 ", b"\n"),
)
PIECES = (b" ", b"\t", b"a", b"1", b"a ", b"\n", b"\r", b";", b"\n\r", b"\x80", b"\r\n ", b" ;")
ENDINGS = (b"", b"\0", b"\n", b"\n\r\n", b"\x0b", b"a\0")
NAMES = {
    "_events.method_re",
    "_events.request_target_re",
    "_headers._content_length_re",
    "_headers._field_name_re",
    "_headers._field_value_re",
    "_readers.header_field_re",
    "_readers.obs_fold_re",
    "_readers.request_line_re",
    "_readers.status_line_re",
    "_readers.chunk_header_re",
    "_receivebuffer.blank_line_regex",
}


def h11_patterns() -> dict[str, re.Pattern[bytes]]:
    """Each compiled pattern by the module and the name it has there."""
    found = {}
    for info in pkgutil.iter_modules(h11.__path__):
        for name, value in vars(importlib.import_module(f"h11.{info.name}")).items():
            if isinstance(value, re.Pattern):
                found[f"{info.name}.{name}"] = value
    return found


def grid() -> Iterator[bytes]:
    for first, piece, last in itertools.product(BEGINNINGS, PIECES, ENDINGS):
        yield first + piece * (SIZE // len(piece)) + last


def test_every_pattern_of_h11_is_known() -> None:
    assert set(h11_patterns()) == NAMES, (
        "h11 has other patterns than were looked at: see whether the new one is linear in every "
        "line that a client can send, and give it a line of its own syntax in the grid"
    )


@pytest.mark.parametrize("name", sorted(NAMES))
def test_a_pattern_of_h11_is_quick_with_every_line(name: str) -> None:
    pattern = h11_patterns()[name]
    match = pattern.search if name == "_receivebuffer.blank_line_regex" else pattern.fullmatch
    for line in grid():  # the first slow one is enough: all of them would take minutes
        assert cpu(lambda line=line: match(line), 0.05) < 0.05, line[:20]  # type: ignore[misc]


@pytest.mark.parametrize(
    ("name", "line"),
    [(HEADER, b"a:" + b" " * SIZE + b"\0"), (CHUNK, b"1;x" + b" " * SIZE + b"\n\r\n")],
)
def test_the_grid_has_a_line_that_h11s_own_is_slow_with(name: str, line: bytes) -> None:
    assert line in set(grid())
    assert cpu(lambda: OWN[name].fullmatch(line)) > 0.1


# --- 7. through h11 itself --------------------------------------------------------------------

HEAD = b"GET /x HTTP/1.1\r\nHost: x\r\n"
CHUNKED = b"POST /x HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n"
ANSWER = b"HTTP/1.1 200 OK\r\n"
CHUNKED_ANSWER = ANSWER + b"Transfer-Encoding: chunked\r\n\r\n"
HALF = b" " * (BLANKS // 2)
RUNS = {
    "blanks": b" " * BLANKS,
    "tabs": b"\t" * BLANKS,
    "folds": b"\r\n " * (BLANKS // 3),
    "folds without CR": b"\n " * (BLANKS // 2),
    "a fold in the middle": HALF + b"\r\n" + HALF,
}
REFUSED = (b"\0", b"\f", b"\v", b"\rx", b"\r\r\n", b"a\v", b"a" * 200 + b"\0", b"a b\r\n c\0")
FIELDS = {
    f"{name}, {end[-8:]!r}": b"a:" + run + end + b"\r\n\r\n"
    for (name, run), end in itertools.product(RUNS.items(), REFUSED)
}
CHUNK_RUNS = {
    "blanks": b" " * BLANKS,
    "tabs": b"\t" * BLANKS,
    "blanks and tabs": b" \t" * (BLANKS // 2),
    "words": b"x " * (BLANKS // 2),
}
SIZES = {
    f"{start!r}, {name}, {end!r}": start + run + end + b"\r\n"
    for start, (name, run), end in itertools.product(
        (b"1;", b"1;x", b"1;x=\0", b"1", b"1 ;x", b"fF;"),
        CHUNK_RUNS.items(),
        (b"\n", b"x\n", b"\rx\n", b"\n;"),
    )
}


def events(connection: h11.Connection, data: bytes) -> list[h11.Event]:
    """Every event of ``data``, given in one read."""
    connection.receive_data(data)
    found: list[h11.Event] = []
    while (event := connection.next_event()) is not h11.NEED_DATA and event is not h11.PAUSED:
        assert isinstance(event, h11.Event)
        found.append(event)
        if isinstance(event, h11.EndOfMessage):
            break
    return found


def side(which: str) -> h11.Connection:
    """A server with a limit of its head, or a client that has sent its request."""
    if which != "client":
        return h11.Connection(h11.SERVER, max_incomplete_event_size=int(which) * 1024)
    client = h11.Connection(h11.CLIENT)
    client.send(h11.Request(method="GET", target="/x", headers=[("Host", "x")]))
    client.send(h11.EndOfMessage())
    return client


SIDES = ("16", "32", "client")


def refusal(which: str, data: bytes) -> str:
    with pytest.raises(h11.RemoteProtocolError) as caught:
        events(side(which), data)
    return str(caught.value)


def before(which: str, where: str) -> bytes:
    """What stands before a header, a trailer or a chunk's line on that side."""
    head, chunked = (ANSWER, CHUNKED_ANSWER) if which == "client" else (HEAD, CHUNKED)
    return {"header": head, "trailer": chunked + b"1\r\nx\r\n0\r\n", "chunk": chunked}[where]


def held(which: str, data: bytes) -> bool:
    """h11 refuses the data by a pattern, not by a length, after more than 100 ms of CPU."""
    assert "illegal" in refusal(which, data)
    return cpu(lambda: refusal(which, data), 0.1) >= 0.1


@pytest.mark.parametrize("which", SIDES)
@pytest.mark.parametrize("where", ["header", "trailer", "chunk"])
def test_no_line_of_blanks_holds_h11(which: str, where: str) -> None:
    lines = SIZES if where == "chunk" else FIELDS
    assert len(lines) == {"chunk": 96}.get(where, 40)
    for shown, line in lines.items():
        assert not held(which, before(which, where) + line), shown


@pytest.mark.parametrize("which", SIDES)
@pytest.mark.parametrize("where", ["header", "trailer", "chunk"])
def test_no_whole_read_of_blanks_holds_h11(which: str, where: str) -> None:
    """asyncio gives up to 256 KiB in one read, whatever the limit for a head is. A shorter one
    first: with a slow pattern the whole takes minutes."""
    first = before(which, where)
    start, end = (b"1;x", b"\n\r\n") if where == "chunk" else (b"a:", b"a\0\r\n\r\n")
    for size in (16 << 10, 256 << 10):
        blanks = b" " * (size - len(first + start + end))
        assert not held(which, first + start + blanks + end), size


@pytest.mark.parametrize("which", SIDES)
def test_honest_lines_arrive_as_before(which: str) -> None:
    first, chunked = before(which, "header"), before(which, "chunk")
    many = b" " * 300
    fields = b"a:" + many + b"b c" + many + b"\r\nd: e\r\n  f\r\n\tg\r\nh:\r\ni:" + many + b"\r\n"
    expected = [(b"a", b"b c"), (b"d", b"e f g"), (b"h", b""), (b"i", b"")]
    [head, *_] = events(side(which), first + fields + b"Content-Length: 0\r\n\r\n")
    assert isinstance(head, h11.Request | h11.Response)
    assert [pair for pair in head.headers if pair[0] in b"adhi"] == expected
    body = b"1;x=y\r\na\r\n1;" + many + b"x" + many + b"\r\nb\r\n1" + many + b"\r\nc\r\n1\r\nd\r\n"
    found = events(side(which), chunked + body + b"0;x\r\n" + fields + b"\r\n")
    data = [event.data for event in found if isinstance(event, h11.Data)]
    assert b"".join(bytes(part) for part in data) == b"abcd"
    assert isinstance(found[-1], h11.EndOfMessage)
    assert list(found[-1].headers) == expected
