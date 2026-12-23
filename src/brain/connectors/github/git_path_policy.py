"""Git paths as ids, item paths, titles, links and revisions (``docs/work/M05-4.md`` decisions 2
and 3). Pure: no I/O.

- Escape ``E(bytes) -> str``: every byte of ``[A-Za-z0-9._~-]`` stays itself and ``/`` stays the
  separator; every other byte becomes ``%`` and two upper-case hex digits (``%`` itself
  included, so ``E`` is injective and ``U(E(p)) == p``); a segment made only of dots has every
  dot escaped as ``%2E``. The output is ASCII. A form is canonical when ``E(U(s)) == s``: lower
  case hex, an escaped unreserved byte and a bare ``%`` are not.
- A path is usable when it is not empty and has no NUL and no empty, ``.`` or ``..`` segment.
- File item: ``repo/<id>/file/<E(path)>``; when that is over ``MAX_KEY_BYTES`` or the path is not
  usable, ``repo/<id>/file-sha256/<SHA-256 hex of the raw path>`` (always skipped). Commit item:
  ``repo/<id>/commit/<sha>``. Tree marker: ``repo/<id>/tree``.
- Item paths: ``<login>/<name>/<E(path)>`` (a digest item: ``<login>/<name>/file-sha256/<hex>``),
  ``<login>/<name>/commit/<sha>`` and ``<login>/<name>/tree``.
- Titles: the last path segment, or the first line of a commit message, decoded as UTF-8 with
  ``errors="replace"``, NUL dropped, cut at a character boundary to ``MAX_TITLE_BYTES``; empty,
  ``E(last segment)`` or ``commit <first 12 hex>``.
- Links: ``<origin>/<login>/<name>/blob/<commit>/<E(path)>`` and
  ``<origin>/<login>/<name>/commit/<sha>``. A file link over the core's URL bound
  (:data:`MAX_LINK_CHARS`, ``connector_fields.MAX_URL_LENGTH``) is replaced by the link of the
  commit it was read at (still pinned to that commit).
- Revisions: ``git:<object id>``; a file's object id is its blob id (Git's ``blob <length>\\0``
  header; SHA-1 for a 40-digit repository, SHA-256 for a 64-digit one).
"""

from __future__ import annotations

import hashlib
import re

from brain.core.connector_api import MAX_KEY_BYTES, MAX_TITLE_BYTES

GIT = "git:"
PATH_UNUSABLE = "path_unusable"
PATH_TOO_LONG = "path_too_long"
MAX_LINK_CHARS = 2048
_UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-")
_HEX = "0123456789ABCDEF"
_HEX_INPUT = frozenset("0123456789ABCDEFabcdef")
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def sha_ok(value: object) -> bool:
    """A full object id: exactly ``str`` of 40 or 64 lower-case hex digits."""
    return type(value) is str and _SHA.fullmatch(value) is not None


def _escape_segment(part: bytes) -> str:
    if part and part.strip(b".") == b"":
        return "%2E" * len(part)
    return "".join(
        chr(byte) if byte in _UNRESERVED else "%" + _HEX[byte >> 4] + _HEX[byte & 15]
        for byte in part
    )


def escape(path: bytes) -> str:
    """``E(path)`` (module docstring)."""
    return "/".join(_escape_segment(part) for part in path.split(b"/"))


def unescape(text: object) -> bytes | None:
    """``U(text)``: the bytes ``text`` escapes, or None when it is not of the escaped alphabet
    (any other character, a bare ``%`` or a ``%`` without two hex digits). Not canonical-checked."""
    if type(text) is not str:
        return None
    found = bytearray()
    index = 0
    while index < len(text):
        char = text[index]
        if char == "%":
            pair = text[index + 1 : index + 3]
            if len(pair) != 2 or not all(digit in _HEX_INPUT for digit in pair):
                return None
            found.append(int(pair, 16))
            index += 3
            continue
        if char != "/" and (not char.isascii() or ord(char) not in _UNRESERVED):
            return None
        found.append(ord(char))
        index += 1
    return bytes(found)


def usable(path: bytes) -> bool:
    """Not empty, no NUL, and no empty, ``.`` or ``..`` segment."""
    if not path or b"\x00" in path:
        return False
    return all(part not in (b"", b".", b"..") for part in path.split(b"/"))


def canonical_path(text: object) -> bytes | None:
    """The usable path ``text`` escapes canonically, or None."""
    path = unescape(text)
    if path is None or escape(path) != text or not usable(path):
        return None
    return path


def file_id(repository_id: int, path: bytes) -> str:
    return f"repo/{repository_id}/file/{escape(path)}"


def digest_id(repository_id: int, path: bytes) -> str:
    return f"repo/{repository_id}/file-sha256/{hashlib.sha256(path).hexdigest()}"


def commit_id(repository_id: int, sha: str) -> str:
    return f"repo/{repository_id}/commit/{sha}"


def tree_id(repository_id: int) -> str:
    return f"repo/{repository_id}/tree"


def file_item(repository_id: int, path: bytes) -> tuple[str, str | None]:
    """The external id of the file item of ``path`` and its skip reason (None when the
    ``file`` id is usable and fits ``MAX_KEY_BYTES``)."""
    if not usable(path):
        return digest_id(repository_id, path), PATH_UNUSABLE
    found = file_id(repository_id, path)
    if len(found.encode("ascii")) > MAX_KEY_BYTES:
        return digest_id(repository_id, path), PATH_TOO_LONG
    return found, None


def file_path(full: str, path: bytes) -> str:
    """The item path of a file whose ``file`` id is usable."""
    return f"{full}/{escape(path)}"


def digest_path(full: str, path: bytes) -> str:
    return f"{full}/file-sha256/{hashlib.sha256(path).hexdigest()}"


def commit_path(full: str, sha: str) -> str:
    return f"{full}/commit/{sha}"


def tree_path(full: str) -> str:
    return f"{full}/tree"


def _cleaned(data: bytes) -> str:
    """``data`` decoded as UTF-8 with replacement, NUL dropped, cut to ``MAX_TITLE_BYTES`` at a
    character boundary."""
    text = data.decode("utf-8", "replace").replace("\x00", "")
    encoded = text.encode("utf-8")
    if len(encoded) <= MAX_TITLE_BYTES:
        return text
    return encoded[:MAX_TITLE_BYTES].decode("utf-8", "ignore")


def file_title(path: bytes) -> str:
    last = path.rsplit(b"/", 1)[-1]
    return _cleaned(last) or escape(last)


def commit_title(message: bytes, sha: str) -> str:
    return _cleaned(message.split(b"\n", 1)[0]) or f"commit {sha[:12]}"


def tree_title(label: str) -> str:
    return f"{label} files"


def commit_link(origin: str, full: str, sha: str) -> str:
    return f"{origin}/{full}/commit/{sha}"


def file_link(origin: str, full: str, commit: str, path: bytes) -> str:
    """The file's link at ``commit``; the commit's link when that is over the URL bound."""
    found = f"{origin}/{full}/blob/{commit}/{escape(path)}"
    return found if len(found) <= MAX_LINK_CHARS else commit_link(origin, full, commit)


def revision(sha: str) -> str:
    return GIT + sha


def revision_sha(value: object) -> str | None:
    """The object id of exactly ``git:<40 or 64 lower hex>``, or None."""
    if type(value) is not str or not value.startswith(GIT):
        return None
    sha = value[len(GIT) :]
    return sha if sha_ok(sha) else None


def blob_id(content: bytes, digits: int) -> str:
    """Git's blob id of ``content``: SHA-1 when ``digits`` is 40, SHA-256 when it is 64."""
    header = b"blob " + str(len(content)).encode("ascii") + b"\x00"
    if digits == 40:
        return hashlib.sha1(header + content, usedforsecurity=False).hexdigest()
    if digits == 64:
        return hashlib.sha256(header + content).hexdigest()
    raise ValueError("an object id has 40 or 64 digits")
