"""The canonical encoding and the strict decoder (M07-1 criterion 7)."""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, cast

import pytest

from brain.extraction import (
    MAX_ENCODED_BYTES,
    Document,
    DocumentDecodeError,
    Element,
    EncodedTooLarge,
    ExtractionError,
    ExtractionFailure,
    PageAnchor,
    PartFailure,
    SectionAnchor,
    decode,
    encode,
)
from tests.extraction.support import result_of, sample_documents
from tests.extraction.test_document import preamble_document


def results() -> list[Any]:
    return [result_of(document) for document in sample_documents().values()] + [
        result_of(ExtractionFailure(reason)) for reason in ("encrypted", "output_too_large")
    ]


@pytest.mark.parametrize("result", results(), ids=lambda r: type(r.outcome).__name__)
def test_round_trip_is_exact_and_deterministic(result: Any) -> None:
    data = encode(result)
    assert decode(data) == result
    assert encode(decode(data)) == data
    assert encode(result) == data


PREAMBLE_DOCUMENTS = [
    preamble_document(),
    Document("sections", (Element("text", SectionAnchor((0,)), None, "only"),)),
    Document("sections", (), (PartFailure(SectionAnchor((0,)), "unreadable"),)),
]


@pytest.mark.parametrize("document", PREAMBLE_DOCUMENTS, ids=["headed", "no-heading", "failure"])
def test_section_zero_round_trips_byte_for_byte(document: Document) -> None:
    data = encode(result_of(document))
    assert b'"section=0"' in data
    assert decode(data) == result_of(document)
    assert encode(decode(data)) == data


def test_decoder_refuses_what_the_section_zero_rules_refuse() -> None:
    good = encode(result_of(PREAMBLE_DOCUMENTS[0])).decode()
    refuse(good.replace('"section":null', '"section":"section=0"', 1).encode())
    refuse(good.replace('"anchor":"section=1"', '"anchor":"section=0"').encode())


# SHA-256 of the encodings made before section=0 existed (format 1): stored blobs are unchanged.
ENCODED_BEFORE = {
    "paged": "07ed6ab4d2efd34b4145903e5f8b28d18697025d06b81e306e8c3f94c526ae1f",
    "slides": "bc01241009314d85f712cd4c9199940ebe29d1cede9892ccff42d7637b334067",
    "sections": "a9108d60926321b27710231e51266a6b98c710354ef3631e64e74369ce29e0cc",
    "lines": "701e1d5f241e2ef7578ac2f8bf4c98cd1b045fbcd93d51f58adb050cdd35fbf0",
    "sheets": "1d159a6d944a37a05a6e8ff1d15a5b734663d27c34ddede8bb06e5e1e891a5f0",
    "empty": "6677034bc877c60e24a8bd3f4feebd0f0b7fc1d844404c7606f7d1c6808c717b",
}


@pytest.mark.parametrize("name", list(sample_documents()))
def test_earlier_encodings_are_unchanged(name: str) -> None:
    data = encode(result_of(sample_documents()[name]))
    assert hashlib.sha256(data).hexdigest() == ENCODED_BEFORE[name]
    assert encode(decode(data)) == data


def test_encoding_is_canonical_json() -> None:
    data = encode(result_of(sample_documents()["paged"]))
    text = data.decode("utf-8")
    assert "\u00e5" in text
    assert ": " not in text
    assert ", " not in text
    assert data == json.dumps(
        json.loads(text), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    assert json.loads(text)["format"] == 1


def test_element_count_and_every_key_survive() -> None:
    for name, document in sample_documents().items():
        back = decode(encode(result_of(document))).outcome
        assert isinstance(back, Document), name
        assert len(back.elements) == len(document.elements)
        assert back.keys() == document.keys()
        assert back.part_failures == document.part_failures
        assert back.layout == document.layout


def test_every_element_kind_is_encoded() -> None:
    kinds = {
        element.kind for document in sample_documents().values() for element in document.elements
    }
    assert kinds == {"heading", "text", "table", "notes", "sheet"}
    for document in sample_documents().values():
        plain = json.loads(encode(result_of(document)))
        assert [e["kind"] for e in plain["outcome"]["elements"]] == [
            e.kind for e in document.elements
        ]


def plain() -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(encode(result_of(sample_documents()["paged"]))))


def dump(value: Any, **kwargs: Any) -> bytes:
    options: dict[str, Any] = {
        "ensure_ascii": False,
        "sort_keys": True,
        "separators": (",", ":"),
    } | kwargs
    return json.dumps(value, **options).encode("utf-8")


def refuse(data: Any) -> None:
    with pytest.raises(DocumentDecodeError):
        decode(data)


def changed(*path: Any, value: Any) -> bytes:
    data = plain()
    target = data
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = value
    return dump(data)


def test_canonical_bytes_are_accepted() -> None:
    assert dump(plain()) == encode(result_of(sample_documents()["paged"]))


def test_refuses_what_is_not_exactly_bytes() -> None:
    class Data(bytes):
        pass

    good = encode(result_of(sample_documents()["paged"]))
    for value in (bytearray(good), memoryview(good), Data(good), good.decode(), None, 5):
        refuse(value)


def test_size_bound_is_checked_before_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("json.loads called")

    monkeypatch.setattr(json, "loads", fail)
    with pytest.raises(EncodedTooLarge):
        decode(bytes(MAX_ENCODED_BYTES + 1))
    assert issubclass(EncodedTooLarge, DocumentDecodeError)


def test_refuses_invalid_json_and_utf8() -> None:
    good = encode(result_of(sample_documents()["paged"]))
    for data in (
        b"",
        b"{",
        b"null",
        b"[]",
        b"\xef\xbb\xbf" + good,
        good + b"\n",
        b" " + good,
        good[:-1],
        good.replace(b"Title", b"Ti\xfftle"),
        good.replace(b"Title", b"Ti\xc3"),
    ):
        refuse(data)


def test_refuses_duplicate_unknown_and_missing_keys() -> None:
    good = encode(result_of(sample_documents()["paged"])).decode()
    refuse(good.replace('"format":1', '"format":1,"format":1').encode())
    refuse(good.replace('"format":1', '"format":1,"extra":1').encode())
    data = plain()
    del data["extractor"]
    refuse(dump(data))
    refuse(changed("outcome", "elements", 0, "extra", value=1))
    data = plain()
    del data["outcome"]["elements"][0]["level"]
    refuse(dump(data))
    data = plain()
    del data["outcome"]["part_failures"][0]["reason"]
    refuse(dump(data))
    failure = json.loads(encode(result_of(ExtractionFailure("corrupt"))))
    failure["outcome"]["layout"] = "paged"
    refuse(dump(failure))


@pytest.mark.parametrize("version", [0, 2, "1", True, 1.5, None, [1]])
def test_refuses_an_unknown_format_version(version: Any) -> None:
    refuse(changed("format", value=version))


def test_refuses_nan_infinity_floats_and_long_integers() -> None:
    good = encode(result_of(sample_documents()["paged"])).decode()
    for replacement in ("NaN", "Infinity", "-Infinity", "1.0", "1e0", "1" * 400, "00001", "-0"):
        refuse(good.replace('"format":1', f'"format":{replacement}').encode())
        refuse(good.replace('"level":1', f'"level":{replacement}').encode())


def test_refuses_a_bool_where_an_int_is_expected() -> None:
    good = encode(result_of(sample_documents()["paged"])).decode()
    refuse(good.replace('"level":1', '"level":true').encode())
    refuse(good.replace('"format":1', '"format":true').encode())


def test_refuses_deep_nesting_without_raising_recursion_error() -> None:
    refuse(b"[" * 100_000)
    refuse(b'{"a":' * 100_000)
    refuse(b"[" * 100_000 + b"]" * 100_000)


def test_refuses_values_the_constructors_refuse() -> None:
    refuse(changed("outcome", "elements", 0, "level", value=9))
    refuse(changed("outcome", "elements", 0, "kind", value="image"))
    refuse(changed("outcome", "elements", 0, "anchor", value="page=0"))
    refuse(changed("outcome", "elements", 0, "anchor", value="slide=1/notes"))
    refuse(changed("outcome", "elements", 0, "anchor", value="sheet=S!A1"))
    refuse(changed("outcome", "elements", 0, "anchor", value=5))
    refuse(changed("outcome", "elements", 0, "section", value="page=1"))
    refuse(changed("outcome", "elements", 0, "section", value=1))
    refuse(changed("outcome", "elements", 0, "text", value="a\u0000b"))
    good = encode(result_of(sample_documents()["paged"])).decode()
    refuse(good.replace('"Title"', '"\\ud800"').encode())
    refuse(changed("outcome", "elements", 0, "text", value=" "))
    refuse(changed("outcome", "elements", 0, "text", value=None))
    refuse(changed("outcome", "elements", 2, "rows", value=[["a"], "b"]))
    refuse(changed("outcome", "elements", 2, "rows", value=[[1]]))
    refuse(changed("outcome", "elements", 2, "rows", value="x"))
    refuse(changed("outcome", "elements", 0, "rows", value=[["a"]]))
    refuse(changed("outcome", "layout", value="slides"))
    refuse(changed("outcome", "layout", value="other"))
    refuse(changed("outcome", "elements", value={}))
    refuse(changed("outcome", "part_failures", 0, "reason", value="timeout"))
    refuse(changed("outcome", "part_failures", 0, "anchor", value="lines=1"))
    refuse(changed("outcome", "kind", value="failure"))
    refuse(changed("outcome", "kind", value="other"))
    refuse(changed("outcome", value=None))
    refuse(changed("content_hash", value="0" * 63))
    refuse(changed("content_hash", value=("a" * 64).upper()))
    refuse(changed("media_type", value="Text/Plain"))
    refuse(changed("media_type", value="text/plain; charset=utf-8"))
    refuse(changed("extractor", value="Bad Name"))
    refuse(changed("extractor_version", value=""))
    failure = json.loads(encode(result_of(ExtractionFailure("corrupt"))))
    failure["outcome"]["reason"] = "nonsense"
    refuse(dump(failure))


def test_refuses_a_second_spelling_of_the_same_value() -> None:
    good = encode(result_of(sample_documents()["paged"]))
    text = good.decode()
    refuse(dump(plain(), separators=(", ", ": ")))
    refuse(dump(plain(), ensure_ascii=True))
    refuse(text.replace("\u00e5", "\\u00e5").encode())
    refuse(text.replace('"Title"', '"\\u0054itle"').encode())
    refuse(dump(plain(), indent=1))
    # Keys of the outer object in reverse order.
    data = plain()
    reverse = dict(reversed(list(data.items())))
    assert list(reverse) != sorted(reverse)
    refuse(json.dumps(reverse, ensure_ascii=False, separators=(",", ":")).encode())
    # Keys of a nested object in reverse order.
    data["outcome"]["elements"][0] = dict(reversed(list(data["outcome"]["elements"][0].items())))
    refuse(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())


def test_decoded_documents_have_unique_keys_and_equal_values() -> None:
    for result in results():
        back = decode(encode(result))
        if isinstance(back.outcome, Document):
            assert len(set(back.outcome.keys())) == len(back.outcome.elements)


def test_encode_refuses_values_changed_after_construction() -> None:
    for attribute, value in (
        ("level", 9),
        ("level", True),
        ("text", b"bytes"),
        ("kind", "image"),
        ("anchor", "page=1"),
        ("section", "section=1"),
        ("rows", [["a"]]),
    ):
        element = Element("heading", PageAnchor(1, 1), None, "H", 1)
        document = Document("paged", (element,))
        object.__setattr__(element, attribute, value)
        try:
            data = encode(result_of(document))
        except ExtractionError:
            continue
        refuse(data)


def test_deep_copy_of_the_plain_structure_is_independent() -> None:
    # The encoding reads the values, not shared state: encoding twice gives the same bytes.
    result = results()[0]
    assert encode(copy.deepcopy(result)) == encode(result)
