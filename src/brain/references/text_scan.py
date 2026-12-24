"""Scan one string for references (pure, linear time, M09-3).

A candidate is ``(position, kind, value)``: ``kind`` is a reference kind and ``value`` its target,
or ``kind`` is ``None`` and ``value`` the reason it was refused. The text of a refused candidate is
never kept. Candidates are keyed by the position where the target text starts, so a link target
and the bare URL it holds are one candidate and a refusal is counted once. No link and no URL starts
inside the value of an XML namespace declaration (M09-17). Numeric character references in links
and URLs are decoded before the target is cut (M12-67). A link begins only where the text itself
has its beginning, never at a decoded character (M12-74).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import NamedTuple

from brain.references.html_link_calc import (
    Shifts,
    Span,
    decode_references,
    decoded_position,
    original_position,
    unquoted_values,
)
from brain.references.link_policy import classify_link
from brain.references.token_calc import (
    CODE_SPAN,
    GITHUB_ISSUE,
    ISSUE_KEY,
    github_target,
    path_target,
    wiki_target,
)
from brain.references.url_calc import URL_START, cut_run, normalize_url, run_end, trim_url
from brain.references.xml_namespace_calc import Spans, namespace_spans, value_end

Candidate = tuple[int, str | None, str]
Found = dict[tuple[int, int], Candidate]
_TARGET_STOP = re.compile(r"""[\s<>"`\[\]]""")
_REF_DEF = re.compile(r"^ {0,3}\[[^\]\n]{1,999}\]:[ \t]*(?=<?[^\s<>])", re.MULTILINE)
_HREF = re.compile(r"""\bhref[ \t\r\n]*=[ \t\r\n]*(?=["'])""", re.IGNORECASE)
_AUTOLINK = re.compile(r"<(?=[A-Za-z][A-Za-z0-9+.-]{1,31}:[^<>\s])")
_BAD_ATTRIBUTE = re.compile(r"[\s<>]")
_SPACE = re.compile(r"\s")


class _Beginnings(NamedTuple):
    links: list[int]  # where the target of a link, a definition or an autolink starts
    quoted: list[Span]
    unquoted: list[Span]


def _put(found: Found, at: int, kind: str | None, value: str, group: int = 0) -> None:
    """Group 0 is links and URLs (one candidate per start); each token kind has its own."""
    found.setdefault((at, group), (at, kind, value))


def _put_link(found: Found, at: int, raw: str) -> None:
    outcome = classify_link(raw)
    if outcome is not None:
        _put(found, at, outcome[0], outcome[1])


def _target_at(text: str, start: int) -> tuple[int, str]:
    """The link target starting at ``start`` (after an optional ``<``): its start and text."""
    if text.startswith("<", start):
        start += 1
    stop = _TARGET_STOP.search(text, start)
    end = len(text) if stop is None else stop.start()
    return start, trim_url(text[start : cut_run(text, start, end)])


def _link_starts(text: str) -> Iterator[int]:
    """Where the target of a Markdown link, a reference definition or an autolink starts."""
    size = len(text)
    at = text.find("](")
    while at >= 0:
        start = at + 2
        while start < size and text[start] in " \t":
            start += 1
        yield start
        at = text.find("](", at + 2)
    for pattern in (_REF_DEF, _AUTOLINK):
        for match in pattern.finditer(text):
            yield match.end()


def _quoted_values(text: str) -> Iterator[Span]:
    for match in _HREF.finditer(text):
        begin = match.end() + 1
        end = text.find(text[begin - 1], begin)
        if end >= 0:
            yield begin, end


def _beginnings(text: str) -> _Beginnings:
    return _Beginnings(
        list(_link_starts(text)), list(_quoted_values(text)), list(unquoted_values(text))
    )


def _decoded(text: str, at: _Beginnings) -> tuple[str, Shifts]:
    """``text`` with the numeric character references of its links and URLs decoded."""
    if "&#" not in text:
        return text, ([], [])
    spans = [*at.quoted, *at.unquoted]
    for start in at.links:
        stop = _TARGET_STOP.search(text, start + text.startswith("<", start))
        spans.append((start, len(text) if stop is None else stop.start()))
    start_of_url = 0
    while match := URL_START.search(text, start_of_url):
        start_of_url = run_end(text, match.start())
        spans.append((match.start(), start_of_url))
    return decode_references(text, spans, "&")


def _moved(shifts: Shifts, span: Span) -> Span:
    return decoded_position(shifts, span[0]), decoded_position(shifts, span[1])


def _scan_links(text: str, shifts: Shifts, at: _Beginnings, found: Found) -> None:
    """Links of the decoded ``text``; ``at`` holds their beginnings in the original one."""
    for start in at.links:
        begin, raw = _target_at(text, decoded_position(shifts, start))
        _put_link(found, begin, raw)
    for span in at.quoted:
        begin, end = _moved(shifts, span)
        value = text[begin:end]
        _put_link(found, begin, "" if _BAD_ATTRIBUTE.search(value) else value)
    for span in at.unquoted:
        begin, end = _moved(shifts, span)
        if (space := _SPACE.search(text, begin, end)) is not None:  # decoding made it
            end = space.start()
        # "{" is a template's, also when decoded. An absolute URL is left to the bare URL scan,
        # which found it before unquoted values were read: as a link it would keep a last "."
        # or ")" and so lose the target found then.
        if not text.startswith("{", begin) and not URL_START.match(text, begin):
            _put_link(found, begin, text[begin:end])


def _scan_bare_urls(text: str, found: Found, spans: Spans) -> None:
    pos = 0
    run_stop = -1
    while (match := URL_START.search(text, pos)) is not None:
        start = match.start()
        if (skip := value_end(spans, start)) is not None:
            pos = skip  # a URL after the closing quote is still found
            continue
        if start >= run_stop:
            run_stop = run_end(text, start)
        end = cut_run(text, start, run_stop)
        pos = max(end, start + 1)
        if (start, 0) in found:
            continue
        target, reason = normalize_url(trim_url(text[start:end]))
        _put(found, start, "url" if target is not None else None, target or reason or "invalid")


def _links_and_urls(text: str, spans: Spans) -> Found:
    """Candidates of the links and bare URLs of ``text``, keyed by their position in it. ``spans``
    are the namespace values of ``text``, taken before it is decoded."""
    at = _beginnings(text)
    decoded, shifts = _decoded(text, at)
    starts, ends = spans
    spans = (
        [decoded_position(shifts, at) for at in starts],
        [decoded_position(shifts, at) for at in ends],
    )
    found: Found = {}
    _scan_links(decoded, shifts, at, found)
    for key in [key for key in found if value_end(spans, key[0]) is not None]:
        del found[key]  # only links so far: each candidate of a link pattern, refused ones too
    _scan_bare_urls(decoded, found, spans)
    moved: Found = {}
    for (position, group), (_, kind, value) in found.items():
        position = original_position(shifts, position)
        moved[position, group] = (position, kind, value)
    return moved


def _scan_wiki(text: str, found: Found) -> None:
    at = text.find("[[")
    while at >= 0:
        close = text.find("]]", at + 2)
        if close < 0:
            return
        target = wiki_target(text[at + 2 : close])
        _put(found, at, "wiki_link" if target else None, target or "invalid", 1)
        at = text.find("[[", close + 2)


def _scan_tokens(text: str, project_keys: frozenset[str], found: Found) -> None:
    for span in CODE_SPAN.finditer(text):
        target = path_target(span.group(1))
        if target is not None:
            _put(found, span.start(1), "path", target, 2)
    if project_keys:
        for issue in ISSUE_KEY.finditer(text):
            if issue.group(1) in project_keys:
                _put(
                    found, issue.start(), "issue_key", f"issue:{issue.group(1)}-{issue.group(2)}", 3
                )
    for hub in GITHUB_ISSUE.finditer(text):
        target = github_target(hub.group(1), hub.group(2), hub.group(3))
        if target is not None:
            _put(found, hub.start(), "github_issue", target, 4)


def scan_text(text: str, project_keys: frozenset[str]) -> list[Candidate]:
    """Every candidate in ``text``, in order of position."""
    found = _links_and_urls(text, namespace_spans(text))
    _scan_wiki(text, found)
    _scan_tokens(text, project_keys, found)
    return [found[key] for key in sorted(found)]
