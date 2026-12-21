"""Wiki links, paths in code spans and issue references (pure, linear time, M09-3 criteria 4-6)."""

from __future__ import annotations

import re
import unicodedata

from brain.core.text_policy import MAX_KEY_BYTES
from brain.references.reference import CONTROL_CHARS

_CODE_SPAN = re.compile(r"`([^`\n]*)`")
_PATH = re.compile(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+")
_EXTENSION = re.compile(r"[A-Za-z0-9]{1,10}")
MAX_PATH = 512
ISSUE_KEY = re.compile(r"(?<![A-Za-z0-9_])([A-Z][A-Z0-9_]{1,9})-([1-9][0-9]{0,8})(?![A-Za-z0-9_])")
GITHUB_ISSUE = re.compile(
    r"(?<![A-Za-z0-9_.\-/])([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9._-]{1,100})"
    r"#([1-9][0-9]{0,8})(?![A-Za-z0-9_])"
)
CODE_SPAN = _CODE_SPAN
MAX_WIKI_TITLE = 1024


def wiki_target(content: str) -> str | None:
    """``wiki:`` and the title of ``[[content]]``, or ``None`` if the link is not valid."""
    if len(content) > MAX_WIKI_TITLE or "[" in content or "]" in content or "\n" in content:
        return None
    title = " ".join(unicodedata.normalize("NFC", content.partition("|")[0]).split())
    if title == "" or CONTROL_CHARS.search(title):
        return None
    target = "wiki:" + title
    try:
        return target if len(target.encode("utf-8")) <= MAX_KEY_BYTES else None
    except UnicodeEncodeError:
        return None


def path_target(content: str) -> str | None:
    """``path:`` and the path when a code span holds only a relative path, else ``None``."""
    if len(content) > MAX_PATH or not _PATH.fullmatch(content):
        return None
    segments = content.split("/")
    if any(segment in (".", "..") for segment in segments):
        return None
    _, dot, extension = segments[-1].rpartition(".")
    if not dot or not _EXTENSION.fullmatch(extension):
        return None
    return "path:" + content


def github_target(owner: str, repo: str, number: str) -> str | None:
    """``github:`` target in lower case, or ``None`` for a repository named ``.`` or ``..``."""
    if repo in (".", ".."):
        return None
    return f"github:{owner}/{repo}#{number}".lower()
