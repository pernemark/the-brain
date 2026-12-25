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

**A source at its bound** (``room``; M12-68) leaves new pages out, and one that is left out is not
the item of its content: a known page that is read later is. So the index asks two questions of its
owner, by the text of a URL: ``holds``, whether the page has its place already, and ``admit``,
whether it may be the item, which takes a place for a new one. ``seen`` says whether a digest was
observed at all, by a page left out too: it decides whose links are followed.

The index holds the text of a URL, not the ``WebUrl``, which has the path a second time: a run over
100,000 known pages holds them all (M12-53).
"""

from __future__ import annotations

from collections.abc import Callable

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

    def __init__(
        self,
        holds: Callable[[str], bool] = lambda text: True,
        admit: Callable[[str], bool] = lambda text: True,
    ) -> None:
        self._holds = holds
        self._admit = admit
        self._groups: dict[str, dict[str, None]] = {}
        self._digest_of: dict[str, str] = {}

    def observe(self, url: WebUrl, digest: str) -> bool:
        """Record that ``url`` has body ``digest``; true only for the first URL of a digest that
        is not left out."""
        if type(url) is not WebUrl:
            raise connector_api.InvalidValue("url must be a WebUrl")
        if not connector_api.text_ok(digest, connector_api.MAX_KEY_BYTES) or digest == "":
            raise connector_api.InvalidValue("digest must be non-empty text")
        seen = self._digest_of.get(url.text)
        if seen is not None and seen != digest:
            raise connector_api.InvalidValue("url was observed with another digest")
        group = self._groups.setdefault(digest, {})
        first = not group
        if first and not self._admit(url.text):
            return False
        group[url.text] = None
        self._digest_of[url.text] = digest
        return first

    def seen(self, digest: str) -> bool:
        """Whether a page with this digest was observed, one that was left out too."""
        return digest in self._groups

    def observe_again(
        self, url: WebUrl, digest: str | None
    ) -> tuple[bool, tuple[WebUrl, str] | None]:
        """``url`` was read (perhaps not for the first time, M12-53) and holds ``digest`` now, or
        nothing that can be read (``None``). Returns whether it is the first URL of ``digest``, and
        the URL, with its digest, that became the item of what ``url`` held before, if one did: the
        first that the source holds, else the first new one that may be."""
        old = self._digest_of.get(url.text)
        heir = None if old is None or old == digest else self._forget(url, old)
        first = digest is not None and (
            self.observe(url, digest) or next(iter(self._groups[digest]), None) == url.text
        )
        return first, heir

    def _forget(self, url: WebUrl, digest: str) -> tuple[WebUrl, str] | None:
        group = self._groups[digest]
        was_first = next(iter(group)) == url.text
        del group[url.text], self._digest_of[url.text]
        if not was_first:
            return None
        for text in sorted(group, key=lambda one: not self._holds(one)):  # else in their order
            if self._admit(text):
                self._groups[digest] = {text: None} | group
                return _url(text), digest
            del group[text], self._digest_of[text]
        return None

    def group(self, url: WebUrl) -> tuple[WebUrl, ...]:
        """Every observed URL with the same digest as ``url``, the representative first."""
        digest = self._digest_of.get(url.text) if type(url) is WebUrl else None
        if digest is None:
            raise connector_api.InvalidValue("url was not observed")
        return tuple(sorted(map(_url, self._groups[digest]), key=_rank))

    def representative(self, url: WebUrl) -> WebUrl:
        """The one URL of ``url``'s digest group that becomes the item."""
        return self.group(url)[0]
