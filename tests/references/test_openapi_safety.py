"""YAML and JSON safety of ``parse_openapi`` (M09-5 criterion 3). Synthetic documents only."""

from __future__ import annotations

import random
import signal
import time
import tracemalloc
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import yaml

import brain.references.openapi_yaml as openapi_yaml
from brain.references import (
    MAX_OPENAPI_BYTES,
    MAX_OPENAPI_DEPTH,
    MAX_OPENAPI_NODES,
    MAX_SCALAR_CHARS,
    Parsed,
    ParseRefused,
    parse_openapi,
)
from tests.references.openapi_support import API_YAML

HEAD = "openapi: 3.1.0\n"
CALLS: list[str] = []


def record(*args: object) -> object:
    CALLS.append("called")
    return None


@contextmanager
def deadline(seconds: int) -> Iterator[None]:
    """Fails the test (instead of hanging it) when the block runs longer than ``seconds``."""

    def expired(signum: int, frame: object) -> None:
        raise AssertionError("the parser did not stop in time")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def refused(data: object, seconds: int = 20) -> str:
    with deadline(seconds), pytest.raises(ParseRefused) as caught:
        parse_openapi(data, path="api.yaml")  # type: ignore[arg-type]
    assert str(caught.value) == "the document was refused"
    return caught.value.reason


def nested(depth: int) -> bytes:
    """A document whose deepest node is ``depth`` open at once (the root mapping is 1)."""
    return (HEAD + "x: " + "[" * (depth - 1) + "]" * (depth - 1) + "\n").encode()


def test_billion_laughs_stops_at_the_first_alias() -> None:
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    for level in range(1, 10):
        refs = ", ".join([f"*a{level - 1}"] * 10)
        lines.append(f"a{level}: &a{level} [{refs}]")
    data = (HEAD + "\n".join(lines) + "\n").encode()
    tracemalloc.start()
    started = time.monotonic()
    assert refused(data) == "alias"
    elapsed = time.monotonic() - started
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert elapsed < 1
    assert peak < 16 * 1024 * 1024


def test_merge_key_is_an_alias() -> None:
    assert refused((HEAD + "base: &b {a: 1}\nother:\n  <<: *b\n").encode()) == "alias"


def test_an_anchor_without_an_alias_is_accepted() -> None:
    assert isinstance(parse_openapi((HEAD + "a: &x 1\n").encode(), path="a.yaml"), Parsed)


@pytest.mark.parametrize(
    "data",
    [b"[" * 100_000, b"{a: " * 100_000, HEAD.encode() + b"x: " + b"[" * 100_000, nested(65)],
)
def test_deep_nesting_is_refused_early(data: bytes) -> None:
    started = time.monotonic()
    assert refused(data) == "too_deep"
    assert time.monotonic() - started < 1


def test_the_depth_boundary_is_exact() -> None:
    assert MAX_OPENAPI_DEPTH == 64
    assert isinstance(parse_openapi(nested(64), path="a.yaml"), Parsed)
    assert refused(nested(65)) == "too_deep"


def flow(count: int) -> bytes:
    return (HEAD + "x: [" + ",".join(["a"] * (count - 5)) + "]\n").encode()


def test_node_bound() -> None:
    # root map, key ``openapi``, its value, key ``x``, the sequence: 5 nodes besides the items.
    assert isinstance(parse_openapi(flow(MAX_OPENAPI_NODES), path="a.yaml"), Parsed)
    assert refused(flow(MAX_OPENAPI_NODES + 1)) == "too_many_elements"


def test_byte_bound_is_checked_before_decoding_and_before_the_loader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("the loader was created")

    monkeypatch.setattr(openapi_yaml, "_Loader", fail)
    assert refused(b"\xff" * (MAX_OPENAPI_BYTES + 1)) == "too_large"


def test_a_document_of_exactly_the_byte_bound_is_accepted() -> None:
    padding = " " * (MAX_OPENAPI_BYTES - len(HEAD) - 1) + "\n"
    started = time.monotonic()
    assert isinstance(parse_openapi((HEAD + padding).encode(), path="a.yaml"), Parsed)
    assert time.monotonic() - started < 30


def test_scalar_bound() -> None:
    assert MAX_SCALAR_CHARS == 65_536
    ok = HEAD + "x: " + "a" * MAX_SCALAR_CHARS + "\n"
    assert isinstance(parse_openapi(ok.encode(), path="a.yaml"), Parsed)
    assert refused((HEAD + "x: " + "a" * (MAX_SCALAR_CHARS + 1) + "\n").encode()) == "too_large"


def test_python_tags_are_text_and_run_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    CALLS.clear()
    name = f"{__name__}.record"
    text = (
        HEAD
        + f"a: !!python/object/apply:{name} [x]\n"
        + f"b: !!python/name:{name}\n"
        + f"c: !!python/object:{name} {{}}\n"
        + "components:\n  schemas:\n    Z: {}\n"
    )

    def fail(*args: object) -> None:
        raise AssertionError("a constructor ran")

    monkeypatch.setattr(yaml.SafeLoader, "construct_document", fail)
    parsed = parse_openapi(text.encode(), path="a.yaml")
    assert CALLS == []
    assert [r.target for r in parsed.references] == ["openapi:a.yaml#/components/schemas/Z"]


def test_scalars_are_never_constructed(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object) -> None:
        raise AssertionError("a constructor ran")

    monkeypatch.setattr(yaml.SafeLoader, "construct_document", fail)
    text = HEAD + "when: 2001-12-14t21:59:43.10-05:00\nbig: " + "9" * 10_000 + "\ninf: .inf\n"
    parsed = parse_openapi(text.encode(), path="a.yaml")
    assert parsed.references == ()


def test_swagger_version_is_text_whatever_the_tag() -> None:
    assert parse_openapi(b"swagger: 2.0\n", path="a.yaml").references == ()
    assert parse_openapi(b"swagger: !!str 2.0\n", path="a.yaml").references == ()


def test_documents_that_are_not_one_yaml_document() -> None:
    assert refused(HEAD.encode() + b"---\n" + HEAD.encode()) == "not_yaml"
    assert refused(b"") == "not_yaml"
    assert refused(b"  \n\n") == "not_yaml"
    assert refused(b"# only a comment\n") == "not_yaml"
    assert refused(b"\xef\xbb\xbf") == "not_yaml"
    assert refused(b"openapi: \xff\xfe\n") == "not_yaml"
    assert refused(b"a: [1,\n") == "not_yaml"
    assert refused(b"a:\n\tb: 1\n") == "not_yaml"
    assert refused(b"a: *missing\n") == "alias"


def test_encodings() -> None:
    text = HEAD + "components:\n  schemas:\n    A: {}\n"
    for data in (
        text.encode("utf-8"),
        b"\xef\xbb\xbf" + text.encode("utf-8"),
        b"\xff\xfe" + text.encode("utf-16-le"),
        b"\xfe\xff" + text.encode("utf-16-be"),
    ):
        assert len(parse_openapi(data, path="a.yaml").references) == 1
    assert refused(text.encode("utf-16-le")) == "not_yaml"


@pytest.mark.parametrize("char", ["\x85", "\u2028", "\u2029"])
def test_exotic_line_breaks_are_refused(char: str) -> None:
    assert refused((HEAD + f"description: a{char}b\n").encode()) == "not_yaml"


def test_input_that_is_not_bytes_is_too_large() -> None:
    for value in (HEAD, bytearray(HEAD.encode()), memoryview(b"a"), None, 3):
        assert refused(value) == "too_large"


def test_pyyaml_behaviour_relied_on() -> None:
    import inspect

    params = list(inspect.signature(yaml.SafeLoader.compose_node).parameters)
    assert params == ["self", "parent", "index"]
    seen: list[bool] = []

    class Probe(yaml.SafeLoader):
        def compose_node(self, parent, index):  # type: ignore[no-untyped-def]
            seen.append(self.check_event(yaml.events.AliasEvent))
            return super().compose_node(parent, index)

    loader = Probe("a: &x 1\nb: *x\nc: 2\nc: 3\n")
    node = loader.get_single_node()
    loader.dispose()
    assert True in seen
    assert isinstance(node, yaml.nodes.MappingNode)
    assert [key.value for key, _ in node.value] == ["a", "b", "c", "c"]
    assert node.start_mark.line == 0
    assert node.value[2][0].start_mark.line == 2
    assert node.value[0][0].start_mark.column == 0


def test_composed_tags_are_not_acted_on() -> None:
    loader = yaml.SafeLoader("a: !!python/object:builtins.object x\n")
    node = loader.get_single_node()
    loader.dispose()
    assert isinstance(node, yaml.nodes.MappingNode)
    assert node.value[0][1].tag == "tag:yaml.org,2002:python/object:builtins.object"


def mutate(rng: random.Random, data: bytes) -> bytes:
    out = bytearray(data)
    for _ in range(rng.randint(1, 4)):
        kind = rng.randrange(3)
        at = rng.randrange(len(out) + 1)
        if kind == 0 and out:
            out[min(at, len(out) - 1)] ^= 1 << rng.randrange(8)
        elif kind == 1:
            del out[at:]
        else:
            out[at:at] = rng.choice([b"&", b"*", b"!", b"{", b"[", b":", b"\t", b"- ", b"? ", b"%"])
    return bytes(out)


def test_fuzz_returns_parsed_or_refuses() -> None:
    rng = random.Random(95)
    fixtures = [
        API_YAML.encode(),
        (HEAD + "paths:\n  /a:\n    get: {operationId: x}\n").encode(),
        b'{"openapi": "3.1.0", "paths": {"/a": {"get": {}}}}',
        b"swagger: '2.0'\ndefinitions:\n  A: {$ref: '#/definitions/B'}\n",
    ]
    outcomes = {"parsed": 0, "refused": 0}
    for _ in range(2000):
        data = mutate(rng, rng.choice(fixtures))
        try:
            result = parse_openapi(data, path="a/b.yaml")
        except ParseRefused:
            outcomes["refused"] += 1
        else:
            assert isinstance(result, Parsed)
            outcomes["parsed"] += 1
    assert outcomes["parsed"] > 100
    assert outcomes["refused"] > 100


def test_no_fixture_file_is_read(tmp_path: Path) -> None:
    (tmp_path / "other.yaml").write_text("a: 1\n")
    data = (HEAD + "x:\n  $ref: other.yaml\n").encode()
    parsed = parse_openapi(data, path="a.yaml")
    assert [r.target for r in parsed.references] == ["openapi:other.yaml"]
