"""Splitting a URL reference and resolving it against a base (pure; RFC 3986 sections 3, 5.2.2).

Hand-written and linear in the input: the input is cut at its first ``#`` (the fragment is
dropped, it is never part of identity), at the first ``?`` and, behind ``//``, at the first ``/``.
There is no regular expression and no ``urllib`` (decision 2 of ``docs/work/M04-2.md``).

Resolution is the strict form of section 5.2.2: a reference that names a scheme is absolute even
when the scheme equals the base's (so ``http:x`` has no host and is refused later). This module
does not normalise: the caller normalises the result, so escapes are normalised before dot
segments are removed.
"""

from __future__ import annotations

from dataclasses import dataclass

_ALPHA = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_SCHEME_REST = _ALPHA | frozenset("0123456789+-.")


@dataclass(frozen=True)
class Reference:
    """The raw parts of a reference. ``scheme`` is lower-case; ``query`` is ``None`` when the
    reference has no ``?`` (an empty query after ``?`` is ``""``)."""

    scheme: str | None
    authority: str | None
    path: str
    query: str | None


def _scheme_ok(text: str) -> bool:
    return text != "" and text[0] in _ALPHA and set(text) <= _SCHEME_REST


def split_reference(text: str) -> Reference | None:
    """The parts of a reference, or ``None`` when its first segment holds a ``:`` that does not
    follow a valid scheme (``1a:b``, ``:x``): it is neither a URL nor a relative reference."""
    rest = text.partition("#")[0]
    scheme: str | None = None
    colon = rest.find(":")
    if colon >= 0 and "/" not in rest[:colon] and "?" not in rest[:colon]:
        if not _scheme_ok(rest[:colon]):
            return None
        scheme = rest[:colon].lower()
        rest = rest[colon + 1 :]
    before, question, after = rest.partition("?")
    query = after if question else None
    authority: str | None = None
    path = before
    if before.startswith("//"):
        end = before.find("/", 2)
        authority = before[2:] if end < 0 else before[2:end]
        path = "" if end < 0 else before[end:]
    return Reference(scheme, authority, path, query)


def merge_paths(base_path: str, reference_path: str) -> str:
    """RFC 3986 section 5.2.3 for a base with an authority and a non-empty path."""
    return base_path[: base_path.rfind("/") + 1] + reference_path


def resolve(
    reference: Reference,
    base_scheme: str,
    base_authority: str,
    base_path: str,
    base_query: str | None,
) -> Reference:
    """Section 5.2.2, strict. The result always has a scheme and an authority when the reference
    is not absolute; an absolute reference is returned as it is."""
    if reference.scheme is not None:
        return reference
    if reference.authority is not None:
        return Reference(base_scheme, reference.authority, reference.path, reference.query)
    if reference.path == "":
        query = reference.query if reference.query is not None else base_query
        return Reference(base_scheme, base_authority, base_path, query)
    if reference.path.startswith("/"):
        path = reference.path
    else:
        path = merge_paths(base_path, reference.path)
    return Reference(base_scheme, base_authority, path, reference.query)
