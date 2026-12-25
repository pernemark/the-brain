"""The crawl frontier: what the crawler admits, in which order, and why not (pure; criterion 10).

In memory, one per crawl pass; the connector drives it: it offers the seeds at depth 0 and every
link of a page fetched at depth ``d`` at ``d + 1``, pops the next URL to fetch, and reports a
redirect. ``offer`` admits a URL (returns ``None``) or returns the first failing reason of this
list, and admits nothing then:

1. ``out_of_scope`` or ``excluded`` (``scope_policy``);
1a. the admission callback ``admit``, when the frontier has one (robots.txt and the origin
   budget, M04-3): it returns ``None`` or one of ``ADMIT_REASONS``, else it is a programming error;
2. ``trap_segments``: the path has more than ``MAX_PATH_SEGMENTS`` segments (a trailing ``/`` adds
   none);
3. ``trap_repeat``: one non-empty path segment occurs more than ``MAX_SEGMENT_REPEATS`` times;
4. ``too_deep``: ``depth`` is more than ``max_depth``;
5. ``seen``: the URL's text was admitted before, or is a redirect alias, in this pass;
6. ``query_variants``: it would make more than ``max_query_variants`` admitted URLs that share
   scheme, host, port and path (the URL without a query counts as one of them);
7. ``page_limit``: ``max_pages`` URLs and aliases have been admitted.

``admit_known`` puts a known page through 1 to 3 and 6 without queueing it (M12-53).

``pop`` returns admitted URLs first in, first out (breadth-first, deterministic). ``redirected``
turns an admitted URL into an alias (not an item) and offers the final URL at the same depth. The
memory is bounded by ``max_pages`` whatever a page links to: admitted URLs and aliases together are
at most ``max_pages``, plus one counter per distinct (scheme, host, port, path) admitted. A crawl
cut short by a trap rule or a budget is visible: ``complete`` is false once an offer was refused for
``trap_segments``, ``trap_repeat``, ``too_deep``, ``query_variants``, ``page_limit``,
``robots_unreachable`` or ``origin_limit`` (not ``robots_disallowed``: the site asked for it), and
``refused`` counts every refusal by reason.
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable, Iterator, Mapping
from types import MappingProxyType

from brain.connectors.web.config_policy import CrawlConfig
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api

MAX_PATH_SEGMENTS = 64
MAX_SEGMENT_REPEATS = 3
FRONTIER_REASONS = (
    "out_of_scope",
    "excluded",
    "trap_segments",
    "trap_repeat",
    "too_deep",
    "seen",
    "query_variants",
    "page_limit",
    "redirect_out_of_scope",
    "duplicate_content",
    "robots_disallowed",
    "robots_unreachable",
    "origin_limit",
)
ADMIT_REASONS = ("robots_disallowed", "robots_unreachable", "origin_limit")
_INCOMPLETE = frozenset(
    {
        "trap_segments",
        "trap_repeat",
        "too_deep",
        "query_variants",
        "page_limit",
        "robots_unreachable",
        "origin_limit",
    }
)


def _segments(path: str) -> list[str]:
    parts = path.split("/")[1:]
    if parts and parts[-1] == "":
        parts.pop()
    return parts


def _trap(url: WebUrl) -> str | None:
    """The trap rule that refuses the path, if one does."""
    segments = _segments(url.path)
    if len(segments) > MAX_PATH_SEGMENTS:
        return "trap_segments"
    if any(n > MAX_SEGMENT_REPEATS for n in Counter(s for s in segments if s).values()):
        return "trap_repeat"
    return None


class Frontier:
    """Admission, order and bookkeeping of one crawl pass."""

    def __init__(
        self, config: CrawlConfig, *, admit: Callable[[WebUrl], str | None] | None = None
    ) -> None:
        if type(config) is not CrawlConfig:
            raise connector_api.InvalidValue("config must be a CrawlConfig")
        self._config = config
        self._admit = admit
        self._queue: deque[tuple[WebUrl, int]] = deque()
        self._waiting: set[str] = set()
        self._admitted: dict[str, int] = {}
        self._aliases: dict[str, int] = {}
        self._variants: Counter[tuple[str, str, int, str]] = Counter()
        self._refused: Counter[str] = Counter()

    @property
    def refused(self) -> Mapping[str, int]:
        """A read-only mapping of reason to the number of refused offers."""
        return MappingProxyType(dict(self._refused))

    @property
    def complete(self) -> bool:
        return not any(reason in _INCOMPLETE for reason in self._refused)

    def _check(self, url: WebUrl, depth: int) -> str | None:
        reason = self._config.scope.check(url) or self._admission(url) or _trap(url)
        if reason is not None:
            return reason
        if depth > self._config.max_depth:
            return "too_deep"
        if url.text in self._admitted or url.text in self._aliases:
            return "seen"
        if self._variants_full(url):
            return "query_variants"
        if len(self._admitted) + len(self._aliases) >= self._config.max_pages:
            return "page_limit"
        return None

    def _admission(self, url: WebUrl) -> str | None:
        reason = None if self._admit is None else self._admit(url)
        if reason is not None and reason not in ADMIT_REASONS:
            raise connector_api.InvalidValue("admit returned an unknown reason")
        return reason

    def _variants_full(self, url: WebUrl) -> bool:
        return self._variants[self._variant_key(url)] + 1 > self._config.max_query_variants

    def admit_known(self, url: WebUrl) -> str | None:
        """Whether a known page may be asked for without being queued (``None``), or the reason
        the rules refuse it (M12-53 decision 2): the scope, a trap rule or ``admit``. ``max_depth``
        and ``max_pages`` limit what a pass looks for, so they refuse nothing here. An admitted
        page counts as one of the query variants; a refusal is not counted in ``refused``."""
        reason = self._config.scope.check(url) or _trap(url) or self._admission(url)
        if reason is None and self._variants_full(url):
            return "query_variants"
        if reason is None:
            self._variants[self._variant_key(url)] += 1
        return reason

    @staticmethod
    def _variant_key(url: WebUrl) -> tuple[str, str, int, str]:
        return (url.scheme, url.host, url.effective_port, url.path)

    def offer(self, url: WebUrl, depth: int) -> str | None:
        """Admit ``url`` found at ``depth`` (``None``), or the reason it was not admitted."""
        if type(url) is not WebUrl:
            raise connector_api.InvalidValue("url must be a WebUrl")
        if type(depth) is not int or depth < 0:
            raise connector_api.InvalidValue("depth must be an int of at least 0")
        reason = self._check(url, depth)
        if reason is not None:
            self._refused[reason] += 1
            return reason
        self._admitted[url.text] = depth
        self._variants[self._variant_key(url)] += 1
        self._queue.append((url, depth))
        self._waiting.add(url.text)
        return None

    def pop(self) -> tuple[WebUrl, int] | None:
        """The next admitted URL and its depth (first in, first out), or ``None`` when empty."""
        if not self._queue:
            return None
        popped = self._queue.popleft()
        self._waiting.discard(popped[0].text)
        return popped

    def waiting(self) -> Iterator[str]:
        """The texts of the URLs still to be popped, in that order."""
        return (url.text for url, _ in self._queue)

    def waits(self, url: WebUrl) -> bool:
        """Whether ``url`` is still to be popped."""
        return url.text in self._waiting

    def redirected(self, requested: WebUrl, final: WebUrl) -> str | None:
        """Record that ``requested`` led to ``final``: ``requested`` becomes an alias (not an item)
        and ``final`` is offered at ``requested``'s depth. Returns what ``offer`` returns."""
        if type(requested) is not WebUrl or type(final) is not WebUrl:
            raise connector_api.InvalidValue("requested and final must be WebUrl")
        key = requested.text
        if key in self._admitted:
            depth = self._admitted[key]
        elif key in self._aliases:
            depth = self._aliases[key]
        else:
            raise connector_api.InvalidValue("requested was never admitted")
        if final.text == key:
            return None
        if key in self._admitted:
            del self._admitted[key]
            self._aliases[key] = depth
        return self.offer(final, depth)
