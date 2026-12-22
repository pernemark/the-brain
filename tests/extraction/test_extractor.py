"""The request, the adapter attributes and the selection (M07-1 criterion 8)."""

from __future__ import annotations

import dataclasses
import hashlib
from typing import Any

import pytest

from brain.extraction import (
    Document,
    ExtractionFailure,
    ExtractionRequest,
    Extractors,
    ExtractorSetupError,
    InvalidRequest,
)
from brain.extraction.fake_extractor import FakeExtractor


class Good:
    name = "good"
    version = "1"
    family = "text"
    media_types = frozenset({"text/plain", "text/markdown"})

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        return ExtractionFailure("corrupt")


def adapter(**attributes: Any) -> Any:
    """A good adapter with some attributes replaced (values or properties)."""
    return type("Adapter", (Good,), attributes)()


def test_hash_is_the_sha256_of_the_content_and_not_an_argument() -> None:
    request = ExtractionRequest(b"hello", "text/plain")
    assert request.content_hash == hashlib.sha256(b"hello").hexdigest()
    names = {f.name: f.init for f in dataclasses.fields(ExtractionRequest)}
    assert names["content_hash"] is False
    with pytest.raises(TypeError):
        ExtractionRequest(b"hello", "text/plain", content_hash="0" * 64)  # type: ignore[call-arg]
    assert "hello" not in repr(request)


def test_essence_drops_case_and_parameters() -> None:
    assert ExtractionRequest(b"", "Text/Plain; charset=utf-8").essence == "text/plain"
    assert ExtractionRequest(b"", "text/plain").essence == "text/plain"
    assert ExtractionRequest(b"", "TEXT/PLAIN ;x=y").essence == "text/plain"
    assert ExtractionRequest(b"", "application/vnd.a+json").essence == "application/vnd.a+json"


def test_request_refuses_bad_content_and_media_types() -> None:
    class Data(bytes):
        pass

    class Name(str):
        pass

    for content in (bytearray(b"x"), Data(b"x"), "x", None, memoryview(b"x")):
        with pytest.raises(InvalidRequest):
            ExtractionRequest(content, "text/plain")  # type: ignore[arg-type]
    for media_type in (
        "text/plain\n",
        "text",
        "",
        Name("text/plain"),
        "text/\u00e5",
        None,
        "a/b/c",
        "/x",
        "x/",
    ):
        with pytest.raises(InvalidRequest):
            ExtractionRequest(b"", media_type)  # type: ignore[arg-type]


def test_adapter_attributes_are_read_once() -> None:
    reads: list[str] = []

    class Counting(Good):
        @property
        def name(self) -> str:  # type: ignore[override]
            reads.append("name")
            return "counting"

    extractors = Extractors([Counting()])
    extractors.candidates("text/plain")
    extractors.candidates("text/markdown")
    assert reads == ["name"]


def test_candidates_by_essence_in_the_order_given() -> None:
    first = adapter(name="first")
    second = adapter(name="second", media_types=frozenset({"text/plain"}))
    third = adapter(name="third", media_types=frozenset({"image/png"}))
    extractors = Extractors([first, second, third])
    names = [c.name for c in extractors.candidates("text/plain")]
    assert names == ["first", "second"]
    assert [c.adapter for c in extractors.candidates("Text/Plain; charset=x")] == [first, second]
    assert [c.name for c in extractors.candidates("text/markdown")] == ["first"]
    assert [c.name for c in extractors.candidates("image/png")] == ["third"]
    assert extractors.candidates("application/x-none") == ()
    assert extractors.candidates("not a media type") == ()
    assert [c.name for c in Extractors([second, first]).candidates("text/plain")] == [
        "second",
        "first",
    ]


def test_the_fake_is_selected_by_its_media_type() -> None:
    (info,) = Extractors([FakeExtractor()]).candidates("text/x-brain-fake")
    assert (info.name, info.family) == ("fake", "fake")


def test_an_adapter_of_family_generic_is_accepted() -> None:
    (info,) = Extractors([adapter(family="generic")]).candidates("text/plain")
    assert info.family == "generic"


def test_a_duplicate_name_is_refused() -> None:
    with pytest.raises(ExtractorSetupError):
        Extractors([adapter(name="same"), adapter(name="same")])


def raising(message: str) -> property:
    def get(self: object) -> str:
        raise RuntimeError(message)

    return property(get)


BAD_ADAPTERS = {
    "name raises": lambda: adapter(name=raising("LEAK-CANARY")),
    "version raises": lambda: adapter(version=raising("LEAK-CANARY")),
    "family raises": lambda: adapter(family=raising("LEAK-CANARY")),
    "media_types raises": lambda: adapter(media_types=raising("LEAK-CANARY")),
    "bad name": lambda: adapter(name="Bad Name"),
    "empty name": lambda: adapter(name=""),
    "long name": lambda: adapter(name="a" * 33),
    "name not a str": lambda: adapter(name=5),
    "bad version": lambda: adapter(version=""),
    "long version": lambda: adapter(version="1" * 65),
    "version with newline": lambda: adapter(version="1\n2"),
    "unknown family": lambda: adapter(family="video"),
    "media types a list": lambda: adapter(media_types=["text/plain"]),
    "media types a set": lambda: adapter(media_types={"text/plain"}),
    "media type not an essence": lambda: adapter(media_types=frozenset({"Text/Plain"})),
    "media type with parameter": lambda: adapter(media_types=frozenset({"text/plain;x=y"})),
    "media type not a str": lambda: adapter(media_types=frozenset({5})),
    "no extract": lambda: adapter(extract=None),
}


@pytest.mark.parametrize("name", list(BAD_ADAPTERS))
def test_a_bad_adapter_is_a_setup_error_without_text_cause_or_context(name: str) -> None:
    bad = BAD_ADAPTERS[name]()
    with pytest.raises(ExtractorSetupError) as caught:
        Extractors([bad])
    error = caught.value
    assert "LEAK-CANARY" not in str(error) + repr(error)
    assert error.__cause__ is None
    assert error.__context__ is None


def test_the_adapter_list_must_be_a_list_or_tuple() -> None:
    for adapters in (None, {"a": Good()}, iter([Good()]), "x"):
        with pytest.raises(ExtractorSetupError):
            Extractors(adapters)  # type: ignore[arg-type]
    Extractors((Good(),))
    Extractors([])
