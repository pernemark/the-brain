"""XML safety of ``parse_pom`` (M09-4 criterion 3). Synthetic documents; a loopback server."""

from __future__ import annotations

import http.server
import threading
import time
import tracemalloc
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar

import pytest

from brain.references import (
    MAX_ELEMENT_CHARS,
    MAX_POM_BYTES,
    MAX_POM_DEPTH,
    MAX_POM_ELEMENTS,
    ParseRefused,
    parse_pom,
)
from tests.references.pom_support import NS, pom


def refused(data: object) -> str:
    with pytest.raises(ParseRefused) as caught:
        parse_pom(data, path="pom.xml")  # type: ignore[arg-type]
    assert str(caught.value) == "the document was refused"
    return caught.value.reason


class Handler(http.server.BaseHTTPRequestHandler):
    log: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        type(self).log.append(self.path)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"<!ENTITY x 'y'>")

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def server() -> Iterator[tuple[str, list[str]]]:
    Handler.log = []
    httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}", Handler.log
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


BODY = "<project><artifactId>a</artifactId></project>"


@pytest.mark.parametrize(
    "doctype",
    [
        "<!DOCTYPE project>",
        "<!DOCTYPE project [<!ENTITY e 'v'>]>",
        "<!DOCTYPE project [ ]>",
        '<!DOCTYPE project SYSTEM "http://127.0.0.1:9/x.dtd">',
        '<!DOCTYPE project PUBLIC "-//X//Y" "http://127.0.0.1:9/x.dtd">',
        '<!DOCTYPE project [<!ENTITY % p SYSTEM "http://127.0.0.1:9/p"> %p;]>',
    ],
)
def test_any_document_type_declaration_is_dtd(doctype: str) -> None:
    assert refused(f"<?xml version='1.0'?>{doctype}{BODY}".encode()) == "dtd"
    assert refused(f"{doctype}{BODY}".encode()) == "dtd"


def test_billion_laughs_and_quadratic_blowup_are_refused_cheaply() -> None:
    lol = "".join(f'<!ENTITY l{i} "&l{i - 1};&l{i - 1};&l{i - 1};&l{i - 1};">' for i in range(1, 9))
    laughs = f'<!DOCTYPE project [<!ENTITY l0 "ha">{lol}]><project>&l8;</project>'
    big = "x" * 20_000
    quad = f'<!DOCTYPE project [<!ENTITY a "{big}">]><project>{"&a;" * 20_000}</project>'
    for text in (laughs, quad):
        tracemalloc.start()
        started = time.monotonic()
        try:
            assert refused(text.encode()) == "dtd"
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert time.monotonic() - started < 1
        assert peak < 16 * 1024 * 1024


@pytest.mark.parametrize("system", [True, False])
def test_external_entity_and_dtd_over_http_make_no_request(
    server: tuple[str, list[str]], system: bool
) -> None:
    url, log = server
    ident = f'SYSTEM "{url}/e"' if system else f'PUBLIC "-//X//Y" "{url}/e"'
    entity = f"<!DOCTYPE project [<!ENTITY e {ident}>]><project>&e;</project>"
    external = f"<!DOCTYPE project {ident}><project/>"
    assert refused(entity.encode()) == "dtd"
    assert refused(external.encode()) == "dtd"
    assert log == []


def test_file_url_is_refused_and_its_content_never_appears(tmp_path: Path) -> None:
    secret = "synthetic-secret-content-4711"
    target = tmp_path / "data.txt"
    target.write_text(secret)
    text = f'<!DOCTYPE project [<!ENTITY e SYSTEM "{target.as_uri()}">]><project>&e;</project>'
    with pytest.raises(ParseRefused) as caught:
        parse_pom(text.encode(), path="pom.xml")
    assert caught.value.reason == "dtd"
    assert secret not in repr(caught.value) + str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


def test_xinclude_is_an_ordinary_element(server: tuple[str, list[str]]) -> None:
    url, log = server
    data = pom(
        f'<xi:include xmlns:xi="http://www.w3.org/2001/XInclude" href="{url}/i"/>'
        "<artifactId>a</artifactId><groupId>org.example</groupId>"
    )
    parsed = parse_pom(data, path="pom.xml")
    assert [r.target for r in parsed.references] == ["maven:org.example:a"]
    assert log == []


def test_comments_and_processing_instructions_are_ignored() -> None:
    data = (
        b"<?xml version='1.0'?><?pi data?><!-- c --><project><!-- c2 --><?pi2 x?>"
        b"<artifactId>a</artifactId><groupId>org.example</groupId></project>"
    )
    assert [r.target for r in parse_pom(data, path="pom.xml").references] == ["maven:org.example:a"]


def test_utf16_with_bom_parses() -> None:
    text = "<project><groupId>org.example</groupId><artifactId>a</artifactId></project>"
    parsed = parse_pom(text.encode("utf-16"), path="pom.xml")
    assert [r.target for r in parsed.references] == ["maven:org.example:a"]


@pytest.mark.parametrize(
    "data",
    [
        b"<?xml version='1.0' encoding='x-unknown-9'?><project/>",
        b"",
        b"   ",
        b"not xml at all",
        b"<project>",
        b"<project>&undefined;</project>",
        b"<project/><project/>",
        b"<project/>trailing",
        b"<project></other>",
        b"\xff\xfe\x00",
    ],
)
def test_not_xml(data: bytes) -> None:
    assert refused(data) == "not_xml"


@pytest.mark.parametrize("data", [None, "<project/>", bytearray(b"<project/>"), 3])
def test_input_must_be_exactly_bytes(data: object) -> None:
    assert refused(data) == "too_large"


def test_bytes_subclass_is_refused() -> None:
    class B(bytes):
        pass

    assert refused(B(b"<project/>")) == "too_large"


def nested(depth: int) -> bytes:
    return ("<project>" + "<a>" * (depth - 1) + "</a>" * (depth - 1) + "</project>").encode()


def test_depth_bound() -> None:
    assert MAX_POM_DEPTH == 64
    parse_pom(nested(64), path="pom.xml")
    assert refused(nested(65)) == "too_deep"


def test_deep_document_stops_early() -> None:
    deep = b"<project>" + b"<a>" * 200_000
    started = time.monotonic()
    assert refused(deep) == "too_deep"
    assert time.monotonic() - started < 1


def test_element_bound() -> None:
    assert MAX_POM_ELEMENTS == 50_000
    parse_pom(b"<project>" + b"<a/>" * 49_999 + b"</project>", path="pom.xml")
    assert refused(b"<project>" + b"<a/>" * 50_000 + b"</project>") == "too_many_elements"


def test_byte_bound() -> None:
    assert MAX_POM_BYTES == 1_048_576
    prefix = b"<project><!--"
    suffix = b"--></project>"
    pad = b"x" * (MAX_POM_BYTES - len(prefix) - len(suffix))
    parse_pom(prefix + pad + suffix, path="pom.xml")
    assert refused(prefix + pad + b"x" + suffix) == "too_large"


def test_character_bound_of_one_element() -> None:
    assert MAX_ELEMENT_CHARS == 65_536
    parse_pom(pom("<a>" + "x" * 65_536 + "</a>"), path="pom.xml")
    assert refused(pom("<a>" + "x" * 65_537 + "</a>")) == "too_large"
    # entity references and several chunks count too
    assert refused(pom("<a>" + "&amp;" * 65_537 + "</a>")) == "too_large"


def test_not_a_pom() -> None:
    assert refused(b"<other/>") == "not_a_pom"
    assert refused(b'<project xmlns="http://example.org/other"/>') == "not_a_pom"
    assert refused(f'<p:project xmlns:p="{NS}x"/>'.encode()) == "not_a_pom"


def test_refusal_text_is_fixed_and_holds_no_input() -> None:
    marker = "synthetic-marker-8123"
    for data in (
        f"<!DOCTYPE {marker}>".encode(),
        f"<{marker}>".encode(),
        f"<project>&{marker};</project>".encode(),
    ):
        with pytest.raises(ParseRefused) as caught:
            parse_pom(data, path="pom.xml")
        assert marker not in repr(caught.value) + str(caught.value) + repr(caught.value.args)


def test_defusedxml_behaviour_this_item_relies_on() -> None:
    import defusedxml
    from defusedxml import ElementTree

    lines: list[int] = []

    class Target:
        parser: ElementTree.DefusedXMLParser

        def start(self, tag: str, attrib: dict[str, str]) -> None:
            lines.append(int(self.parser.parser.CurrentLineNumber))

        def end(self, tag: str) -> None:
            pass

        def close(self) -> None:
            return None

    target = Target()
    parser = ElementTree.DefusedXMLParser(
        target=target, forbid_dtd=True, forbid_entities=True, forbid_external=True
    )
    target.parser = parser
    parser.feed(b"<a>\n<b>\n</b></a>")
    parser.close()
    assert lines == [1, 2]
    for text, error in (
        (b"<!DOCTYPE a><a/>", defusedxml.DTDForbidden),
        (b"<!DOCTYPE a [<!ENTITY e 'v'>]><a/>", defusedxml.DTDForbidden),
    ):
        p = ElementTree.DefusedXMLParser(
            forbid_dtd=True, forbid_entities=True, forbid_external=True
        )
        with pytest.raises(error):
            p.feed(text)
    p = ElementTree.DefusedXMLParser(forbid_dtd=False, forbid_entities=True, forbid_external=True)
    with pytest.raises(defusedxml.EntitiesForbidden):
        p.feed(b"<!DOCTYPE a [<!ENTITY e 'v'>]><a>&e;</a>")
    p = ElementTree.DefusedXMLParser(forbid_dtd=False, forbid_entities=False, forbid_external=True)
    with pytest.raises(defusedxml.ExternalReferenceForbidden):
        p.feed(b'<!DOCTYPE a [<!ENTITY e SYSTEM "file:///x">]><a>&e;</a>')
