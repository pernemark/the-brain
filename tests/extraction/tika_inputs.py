"""Synthetic documents for the Tika tests, built in code (no real data, nothing downloaded).

A PDF written by hand with computed cross-reference offsets (plain and encrypted with the standard
security handler, so it needs a password), ``.docx``, ``.pptx``, ``.odt`` and ``.odp`` packages
assembled with ``zipfile``, an RTF file and an e-mail. Every word is invented.
"""

from __future__ import annotations

import hashlib
import io
import struct
import zipfile
from collections.abc import Sequence
from email.message import EmailMessage

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
ODT = "application/vnd.oasis.opendocument.text"
ODP = "application/vnd.oasis.opendocument.presentation"
RTF = "application/rtf"
EMAIL = "message/rfc822"

_PAD = bytes.fromhex("28bf4e5e4e758a4164004e56fffa01082e2e00b6d0683e802f0ca9fe6453697a")


def _rc4(key: bytes, data: bytes) -> bytes:
    state = list(range(256))
    j = 0
    for i in range(256):
        j = (j + state[i] + key[i % len(key)]) % 256
        state[i], state[j] = state[j], state[i]
    out = bytearray()
    i = j = 0
    for byte in data:
        i = (i + 1) % 256
        j = (j + state[i]) % 256
        state[i], state[j] = state[j], state[i]
        out.append(byte ^ state[(state[i] + state[j]) % 256])
    return bytes(out)


def _encryption(password: bytes, file_id: bytes) -> tuple[bytes, bytes, bytes]:
    """``O``, ``U`` and the file key of a 40-bit RC4 standard security handler (PDF 1.4)."""
    padded = (password + _PAD)[:32]
    owner = _rc4(hashlib.md5(padded).digest()[:5], padded)
    permissions = struct.pack("<i", -4)
    key = hashlib.md5(padded + owner + permissions + file_id).digest()[:5]
    return owner, _rc4(key, _PAD), key


def pdf(pages: Sequence[str], *, password: str | None = None, attach: bytes | None = None) -> bytes:
    """A PDF of one line of Helvetica text per page; with ``password``, encrypted; with
    ``attach``, that PDF as an embedded file."""
    file_id = bytes(range(16))
    objects: list[bytes] = []
    kids = " ".join(f"{4 + 2 * n} 0 R" for n in range(len(pages)))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    encryption = None if password is None else _encryption(password.encode(), file_id)
    for number, text in enumerate(pages):
        content_object = 5 + 2 * number
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_object} 0 R >>".encode()
        )
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        if encryption is not None:
            salt = struct.pack("<I", content_object)[:3] + b"\x00\x00"
            object_key = hashlib.md5(encryption[2] + salt).digest()[:10]
            stream = _rc4(object_key, stream)
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    trailer = ""
    if attach is not None:
        spec = len(objects) + 1
        objects.append(f"<< /Type /Filespec /F (in.pdf) /EF << /F {spec + 1} 0 R >> >>".encode())
        head = f"<< /Type /EmbeddedFile /Length {len(attach)} >>\nstream\n".encode()
        objects.append(head + attach + b"\nendstream")
        names = f"<< /EmbeddedFiles << /Names [(in.pdf) {spec} 0 R] >> >>".encode()
        objects[0] = b"<< /Type /Catalog /Pages 2 0 R /Names " + names + b" >>"
    if encryption is not None:
        owner, user, _ = encryption
        objects.append(
            f"<< /Filter /Standard /V 1 /R 2 /O <{owner.hex()}> /U <{user.hex()}> /P -4 >>".encode()
        )
        ids = file_id.hex()
        trailer = f" /Encrypt {len(objects)} 0 R /ID [<{ids}><{ids}>]"
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R{trailer} >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


def corrupt_pdf() -> bytes:
    return b"%PDF-1.4\nthis is not a PDF body\n"


def _package(parts: dict[str, str], *, attached: bytes | None = None) -> bytes:
    """A zip with fixed entry times, so the bytes are the same on every call."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in parts.items():
            entry = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            archive.writestr(entry, text)
        if attached is not None:
            entry = zipfile.ZipInfo("ppt/embeddings/in.pptx", date_time=(2020, 1, 1, 0, 0, 0))
            archive.writestr(entry, attached)
    return buffer.getvalue()


_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_OFFICE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_CONTENT_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
_MAIN = "application/vnd.openxmlformats-officedocument"


def _types(overrides: dict[str, str]) -> str:
    listed = "".join(
        f'<Override PartName="/{part}" ContentType="{_MAIN}.{kind}+xml"/>'
        for part, kind in overrides.items()
    )
    return (
        f'{_XML}<Types xmlns="{_CONTENT_TYPES}">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Default Extension="xml" ContentType="application/xml"/>{listed}</Types>'
    )


def _relations(items: Sequence[tuple[str, str]]) -> str:
    listed = "".join(
        f'<Relationship Id="rId{n}" Type="{_OFFICE_REL}/{kind}" Target="{target}"/>'
        for n, (kind, target) in enumerate(items, start=1)
    )
    return f'{_XML}<Relationships xmlns="{_RELS}">{listed}</Relationships>'


_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def docx() -> bytes:
    """A preamble, a level 1 and a level 2 heading, another level 1 and a table."""

    def paragraph(text: str, style: str | None = None) -> str:
        props = "" if style is None else f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>'
        return f"<w:p>{props}<w:r><w:t>{text}</w:t></w:r></w:p>"

    def row(*cells: str) -> str:
        return "<w:tr>" + "".join(f"<w:tc>{paragraph(c)}</w:tc>" for c in cells) + "</w:tr>"

    body = "".join(
        (
            paragraph("Preamble before any heading."),
            paragraph("Widgets", "Heading1"),
            paragraph("Widgets are invented things."),
            paragraph("Sizes", "Heading2"),
            paragraph("Small and large."),
            paragraph("Gadgets", "Heading1"),
            "<w:tbl>" + row("Name", "Count") + row("sprocket", "7") + "</w:tbl>",
            paragraph("Closing words."),
        )
    )
    styles = "".join(
        f'<w:style w:type="paragraph" w:styleId="Heading{n}">'
        f'<w:name w:val="heading {n}"/></w:style>'
        for n in (1, 2)
    )
    return _package(
        {
            "[Content_Types].xml": _types(
                {
                    "word/document.xml": "wordprocessingml.document.main",
                    "word/styles.xml": "wordprocessingml.styles",
                }
            ),
            "_rels/.rels": _relations([("officeDocument", "word/document.xml")]),
            "word/_rels/document.xml.rels": _relations([("styles", "styles.xml")]),
            "word/styles.xml": f'{_XML}<w:styles xmlns:w="{_W}">{styles}</w:styles>',
            "word/document.xml": (
                f'{_XML}<w:document xmlns:w="{_W}"><w:body>{body}</w:body></w:document>'
            ),
        }
    )


_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_NS = f'xmlns:p="{_P}" xmlns:a="{_A}" xmlns:r="{_OFFICE_REL}"'
_GROUP = '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'


def _shape(number: int, text: str) -> str:
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{number}" name="box{number}"/><p:cNvSpPr/><p:nvPr/>'
        "</p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/>"
        f"<a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody></p:sp>"
    )


def pptx(attach: bytes | None = None) -> bytes:
    """Three slides of two text boxes each; slides 1 and 3 have speaker notes. With ``attach``,
    that deck is embedded in slide 2."""
    parts: dict[str, str] = {}
    overrides = {"ppt/presentation.xml": "presentationml.presentation.main"}
    slide_ids = ""
    presentation_rels = []
    for n, noted in ((1, True), (2, False), (3, True)):
        name = f"ppt/slides/slide{n}.xml"
        overrides[name] = "presentationml.slide"
        parts[name] = (
            f"{_XML}<p:sld {_NS}><p:cSld><p:spTree>{_GROUP}"
            f"{_shape(2, f'Title of slide {n}')}{_shape(3, f'Body of slide {n}')}"
            "</p:spTree></p:cSld></p:sld>"
        )
        slide_ids += f'<p:sldId id="{255 + n}" r:id="rId{n}"/>'
        presentation_rels.append(("slide", f"slides/slide{n}.xml"))
        if noted:
            notes = f"ppt/notesSlides/notesSlide{n}.xml"
            overrides[notes] = "presentationml.notesSlide"
            parts[notes] = (
                f"{_XML}<p:notes {_NS}><p:cSld><p:spTree>{_GROUP}"
                f"{_shape(2, f'Speaker note {n}')}</p:spTree></p:cSld></p:notes>"
            )
            parts[f"ppt/slides/_rels/slide{n}.xml.rels"] = _relations(
                [("notesSlide", f"../notesSlides/notesSlide{n}.xml")]
            )
    if attach is not None:
        parts["ppt/slides/_rels/slide2.xml.rels"] = _relations(
            [("package", "../embeddings/in.pptx")]
        )
    parts["ppt/presentation.xml"] = (
        f"{_XML}<p:presentation {_NS}><p:sldIdLst>{slide_ids}</p:sldIdLst>"
        '<p:sldSz cx="9144000" cy="6858000"/><p:notesSz cx="6858000" cy="9144000"/>'
        "</p:presentation>"
    )
    parts["ppt/_rels/presentation.xml.rels"] = _relations(presentation_rels)
    parts["_rels/.rels"] = _relations([("officeDocument", "ppt/presentation.xml")])
    types = _types(overrides)
    if attach is not None:
        default = f'<Default Extension="pptx" ContentType="{PPTX}"/></Types>'
        types = types.replace("</Types>", default)
    return _package({"[Content_Types].xml": types, **parts}, attached=attach)


_ODF = (
    'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
    'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
    'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
    'xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0"'
)


def _odf(media_type: str, body: str) -> bytes:
    manifest = (
        f'{_XML}<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:'
        'manifest:1.0"><manifest:file-entry manifest:full-path="/" '
        f'manifest:media-type="{media_type}"/><manifest:file-entry '
        'manifest:full-path="content.xml" manifest:media-type="text/xml"/></manifest:manifest>'
    )
    return _package(
        {
            "mimetype": media_type,
            "META-INF/manifest.xml": manifest,
            "content.xml": (
                f"{_XML}<office:document-content {_ODF}><office:body>{body}"
                "</office:body></office:document-content>"
            ),
        }
    )


def odt() -> bytes:
    return _odf(
        ODT,
        "<office:text>"
        "<text:p>Preamble of the open document.</text:p>"
        '<text:h text:outline-level="1">Orchards</text:h>'
        "<text:p>Apples grow here.</text:p>"
        '<text:h text:outline-level="2">Pears</text:h>'
        "<text:p>Pears grow too.</text:p>"
        "</office:text>",
    )


def odp() -> bytes:
    def page(n: int) -> str:
        return (
            f'<draw:page draw:name="page{n}"><draw:frame><draw:text-box>'
            f"<text:p>Words of page {n}</text:p></draw:text-box></draw:frame></draw:page>"
        )

    return _odf(ODP, f"<office:presentation>{page(1)}{page(2)}</office:presentation>")


def rtf() -> bytes:
    return (
        rb"{\rtf1\ansi{\fonttbl{\f0 Arial;}}\f0 A first invented paragraph.\par "
        rb"A second invented paragraph.\par}"
    )


def email() -> bytes:
    return (
        b"From: sender@example.org\r\nTo: reader@example.org\r\nSubject: Invented note\r\n"
        b"Date: Wed, 01 Jan 2020 00:00:00 +0000\r\nMIME-Version: 1.0\r\n"
        b'Content-Type: text/plain; charset="utf-8"\r\n\r\n'
        b"The invented meeting moves to the orchard.\r\n"
    )


MAIL_BODY = "The main body of the invented mail."


def mail_with(media_type: str, attached: bytes) -> bytes:
    """An e-mail with a text body and one attachment."""
    message = EmailMessage()
    message["From"] = "sender@example.org"
    message["To"] = "reader@example.org"
    message["Subject"] = "Invented attachment"
    message.set_content(MAIL_BODY)
    main, sub = media_type.split("/")
    message.add_attachment(attached, maintype=main, subtype=sub, filename="attached")
    message.set_boundary("invented-boundary")
    return message.as_bytes()


THREE_PAGES = ("Alpha page text", "Beta page text", "Gamma page text")


def inputs() -> dict[str, tuple[str, bytes]]:
    """Every synthetic input of M07-4 criterion 8, by name, with its media type."""
    return {
        "pdf": (PDF, pdf(THREE_PAGES)),
        "docx": (DOCX, docx()),
        "pptx": (PPTX, pptx()),
        "odt": (ODT, odt()),
        "odp": (ODP, odp()),
        "rtf": (RTF, rtf()),
        "eml": (EMAIL, email()),
    }
