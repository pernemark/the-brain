"""The one decoding rule of the text adapters (M07-3 decision 5; pure: no I/O).

The text depends on the bytes only, never on a media type parameter: the record of an extraction is
keyed on the blob and the essence, so two revisions of one blob under different ``charset``
parameters must share one correct record.

- A UTF-8 byte order mark is removed and the rest decoded as strict UTF-8. A UTF-16 mark means
  strict UTF-16 in that byte order.
- Without a mark: strict UTF-8; if that fails, Windows-1252, whose five undefined bytes become
  U+FFFD.
- A text that holds U+0000, or bytes a strict decoder refuses, are not text.
"""

from __future__ import annotations

_UTF8_MARK = b"\xef\xbb\xbf"
_UTF16_MARKS = ((b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"))


def _strict(content: bytes, encoding: str) -> str | None:
    try:
        return content.decode(encoding)
    except UnicodeDecodeError:
        return None


def _decoded(content: bytes) -> str | None:
    if content.startswith(_UTF8_MARK):
        return _strict(content[len(_UTF8_MARK) :], "utf-8")
    for mark, encoding in _UTF16_MARKS:
        if content.startswith(mark):
            return _strict(content[len(mark) :], encoding)
    text = _strict(content, "utf-8")
    return content.decode("cp1252", errors="replace") if text is None else text


def decode_text(content: bytes) -> str | None:
    """The text of ``content``, or ``None`` if it is not text (the adapter's ``corrupt``)."""
    text = _decoded(content)
    return None if text is None or "\x00" in text else text
