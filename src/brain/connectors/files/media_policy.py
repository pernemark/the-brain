"""Media type of a file from its name (pure; ``docs/work/M04-6.md`` criterion 15).

A fixed table keyed by the ASCII-lower-cased extension of the raw name: no content sniffing (D11:
content is untrusted bytes, never parsed here) and no ``mimetypes``, whose answer depends on the
host. The extension is what follows the last ``.`` when that dot is not the first character.
"""

from __future__ import annotations

DEFAULT = "application/octet-stream"
_OFFICE = "application/vnd.openxmlformats-officedocument"
_OPEN = "application/vnd.oasis.opendocument"
TABLE = {
    "txt": "text/plain",
    "md": "text/markdown",
    "html": "text/html",
    "htm": "text/html",
    "csv": "text/csv",
    "json": "application/json",
    "xml": "application/xml",
    "pdf": "application/pdf",
    "rtf": "application/rtf",
    "doc": "application/msword",
    "docx": f"{_OFFICE}.wordprocessingml.document",
    "xls": "application/vnd.ms-excel",
    "xlsx": f"{_OFFICE}.spreadsheetml.sheet",
    "ppt": "application/vnd.ms-powerpoint",
    "pptx": f"{_OFFICE}.presentationml.presentation",
    "odt": f"{_OPEN}.text",
    "ods": f"{_OPEN}.spreadsheet",
    "odp": f"{_OPEN}.presentation",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "tif": "image/tiff",
    "tiff": "image/tiff",
}
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def media_type(name: str) -> str:
    """The media type for the raw file name ``name``."""
    dot = name.rfind(".")
    if dot <= 0:
        return DEFAULT
    return TABLE.get(name[dot + 1 :].translate(_ASCII_LOWER), DEFAULT)
