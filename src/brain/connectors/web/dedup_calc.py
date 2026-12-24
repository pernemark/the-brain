"""Identical page content within one crawl pass (pure; criterion 11 of ``docs/work/M04-2.md``).

``observe(url, digest)`` is called for each fetched page with ``identity_policy.revision_of`` of
its body. It returns ``True`` the first time a digest is seen (the connector then extracts and
offers the page's links) and ``False`` for every later URL with the same digest: equal content
gives equal absolute links, and not following them stops soft-404 and relative-path traps
(decision 8).

``representative(url)`` is the one URL of the digest group that becomes the item, chosen
independently of the order the URLs were observed in (D8: the same site gives the same items in any
crawl order): ``https`` before ``http``, then the shorter text, then the smaller text in code-point
order. Every other URL of the group is not an item: the connector lists it as skipped with the
reason ``duplicate_content`` or leaves it out of its changes. ``group(url)`` lists the whole group,
the representative first.

The index holds the text of a URL, not the ``WebUrl``, which has the path a second time: a run over
100,000 known pages holds them all (M12-53).
"""

from __future__ import annotations

from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api


def _rank(url: WebUrl) -> tuple[bool, int, str]:
    text = url.text
    return (url.scheme != "https", len(text), text)


def _url(text: str) -> WebUrl:
    """The URL of a text in normal form."""
    url = normalise(text)
    assert type(url) is WebUrl
    return url


class ContentIndex:
    """The digests observed in one pass and the URLs that carry each."""

    def __init__(self) -> None:
        self._groups: dict[str, dict[str, None]] = {}
        self._digest_of: dict[str, str] = {}

    def observe(self, url: WebUrl, digest: str) -> bool:
        """Record that ``url`` has body ``digest``; true only for the first URL of a digest."""
        if type(url) is not WebUrl:
            raise connector_api.InvalidValue("url must be a WebUrl")
        if not connector_api.text_ok(digest, connector_api.MAX_KEY_BYTES) or digest == "":
            raise connector_api.InvalidValue("digest must be non-empty text")
        seen = self._digest_of.get(url.text)
        if seen is not None and seen != digest:
            raise connector_api.InvalidValue("url was observed with another digest")
        first = digest not in self._groups
        self._groups.setdefault(digest, {})[url.text] = None
        self._digest_of[url.text] = digest
        return first

    def observe_again(
        self, url: WebUrl, digest: str | None
    ) -> tuple[bool, tuple[WebUrl, str] | None]:
        """``url`` was read (perhaps not for the first time, M12-53) and holds ``digest`` now, or
        nothing that can be read (``None``). Returns whether it is the first URL of ``digest``, and
        the URL, with its digest, that became the first of what ``url`` held before, if one did."""
        old = self._digest_of.get(url.text)
        heir = None if old is None or old == digest else self._forget(url, old)
        first = digest is not None and (
            self.observe(url, digest) or next(iter(self._groups[digest])) == url.text
        )
        return first, heir

    def _forget(self, url: WebUrl, digest: str) -> tuple[WebUrl, str] | None:
        group = self._groups[digest]
        was_first = next(iter(group)) == url.text
        del group[url.text], self._digest_of[url.text]
        if not group:
            del self._groups[digest]
            return None
        return (_url(next(iter(group))), digest) if was_first else None

    def group(self, url: WebUrl) -> tuple[WebUrl, ...]:
        """Every observed URL with the same digest as ``url``, the representative first."""
        digest = self._digest_of.get(url.text) if type(url) is WebUrl else None
        if digest is None:
            raise connector_api.InvalidValue("url was not observed")
        return tuple(sorted(map(_url, self._groups[digest]), key=_rank))

    def representative(self, url: WebUrl) -> WebUrl:
        """The one URL of ``url``'s digest group that becomes the item."""
        return self.group(url)[0]
