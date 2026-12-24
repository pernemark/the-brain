"""robots.txt: parsing and matching by RFC 9309 (pure; criteria 2 to 4 of ``docs/work/M04-3.md``).

``parse(content)`` turns the bytes of one robots.txt into a ``RobotsFile`` (groups, ``Sitemap``
lines, ``unusable``); ``RobotsFile.rules_for(token)`` chooses the groups for the crawler's product
token and gives ``Rules``; ``Rules.allows(url)`` answers for a normalised URL. A file past the group
or rule bound is ``unusable``, which means complete disallow (D5: fail closed).

Matching is the longest-match rule of RFC 9309 section 2.2.2 over the URL's path and query, with
``*`` and a final ``$`` as the only operators. ``robots_match_calc`` matches all patterns at once,
with no regular expression and no backtracking: what one address costs depends on the characters of
the patterns with a ``*`` before their end, and on the length of the target. Those characters have a
bound, ``MAX_ROBOTS_WILDCARD_CHARS``: past it ``Rules.over_bound`` is true and ``site_rules`` closes
the origin as for a file that cannot be used (``docs/work/M12-77.md`` decision 4). It counts every
one but the ``*``, in the normal form (a letter outside ASCII is six or more), of the groups that
apply to the crawler, each pattern once for ``allow`` and once for ``disallow``.

Nothing here reads a robots line into an error text: the only error is ``InvalidValue`` with fixed
text, for a ``content`` that is not ``bytes`` or is over ``MAX_ROBOTS_BYTES``.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass

from brain.connectors.web import percent_policy, robots_match_calc
from brain.connectors.web.robots_match_calc import Patterns
from brain.connectors.web.url_policy import MAX_URL_LENGTH, WebUrl
from brain.core import connector_api

MAX_ROBOTS_BYTES = 512 * 1024
MAX_ROBOTS_GROUPS = 1000
MAX_ROBOTS_RULES = 20_000
MAX_ROBOTS_SITEMAPS = 100
MAX_ROBOTS_WILDCARD_CHARS = 32 * 1024
_WHITESPACE = " \t\n\r\x0b\x0c"
_TOKEN_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_-")
_DIGITS = frozenset("0123456789")
_MAX_DELAY_DIGITS = 9


def product_token(user_agent: str) -> str:
    """The leading run of ``A-Z a-z _ -`` of ``user_agent``, lower-cased."""
    end = 0
    while end < len(user_agent) and user_agent[end] in _TOKEN_CHARS:
        end += 1
    return user_agent[:end].lower()


@dataclass(frozen=True, slots=True)
class Rule:
    """One ``allow`` or ``disallow`` line, its pattern in the normal form of a ``WebUrl`` path."""

    allow: bool
    pattern: str


@dataclass(frozen=True, slots=True)
class Group:
    """The lower-cased agent tokens of one group (``*`` for all), its rules and its crawl delay."""

    agents: tuple[str, ...]
    rules: tuple[Rule, ...]
    delay: float | None


@dataclass(frozen=True)
class Rules:
    """The rules that apply to the crawler: allow and disallow patterns, and the crawl delay."""

    allow: tuple[str, ...] = ()
    disallow: tuple[str, ...] = ()
    delay: float | None = None
    deny_all: bool = False

    @functools.cached_property
    def over_bound(self) -> bool:
        """Whether the patterns are past ``MAX_ROBOTS_WILDCARD_CHARS``. Nothing is prepared for the
        answer, and a caller must not ask ``allows`` for many addresses then."""
        count = robots_match_calc.wildcard_characters
        return count(self.allow) + count(self.disallow) > MAX_ROBOTS_WILDCARD_CHARS

    @functools.cached_property
    def _prepared(self) -> tuple[Patterns, Patterns]:
        """Both sides, prepared at the first question."""
        return Patterns(self.allow), Patterns(self.disallow)

    def allows(self, url: WebUrl) -> bool:
        if type(url) is not WebUrl:
            raise connector_api.InvalidValue("url must be a WebUrl")
        if self.deny_all:
            return False
        if url.path == "/robots.txt":
            return True
        target = url.path if url.query is None else f"{url.path}?{url.query}"
        allow, disallow = self._prepared
        return allow.longest(target) >= disallow.longest(target)


@dataclass(frozen=True)
class RobotsFile:
    """A parsed robots.txt (exact, frozen)."""

    groups: tuple[Group, ...] = ()
    sitemaps: tuple[str, ...] = ()
    unusable: bool = False
    sitemaps_ignored: int = 0

    @classmethod
    def unusable_file(cls) -> RobotsFile:
        """A file that means complete disallow."""
        return cls(unusable=True)

    def rules_for(self, token: str) -> Rules:
        if type(token) is not str:
            raise connector_api.InvalidValue("token must be a string")
        if self.unusable:
            return Rules(deny_all=True)
        chosen = [g for g in self.groups if token != "" and token in g.agents]
        if not chosen:
            chosen = [g for g in self.groups if "*" in g.agents]
        rules = [rule for group in chosen for rule in group.rules]
        delays = [g.delay for g in chosen if g.delay is not None]
        return Rules(
            tuple(r.pattern for r in rules if r.allow),
            tuple(r.pattern for r in rules if not r.allow),
            max(delays) if delays else None,
        )


def _pattern(value: str) -> str | None:
    """The normal form of a rule value, or ``None`` when it is no rule."""
    if value == "" or value[0] not in "/*":
        return None
    anchored = value.endswith("$")
    body = percent_policy.normalise_component(
        value[:-1] if anchored else value, percent_policy.QUERY_ALLOWED
    )
    if len(body.replace("*", "")) > MAX_URL_LENGTH:
        return None
    return body + ("$" if anchored else "")


def _delay(value: str) -> float | None:
    whole, dot, fraction = value.partition(".")
    if whole == "" or not set(whole) <= _DIGITS or len(whole) > _MAX_DELAY_DIGITS:
        return None
    if dot and (not 1 <= len(fraction) <= 3 or not set(fraction) <= _DIGITS):
        return None
    return float(value)


def _agent(value: str) -> str:
    return "*" if value == "*" else product_token(value)


class _Builder:
    def __init__(self) -> None:
        self.groups: list[Group] = []
        self.rule_count = 0
        self.sitemaps: list[str] = []
        self.ignored = 0
        self._agents: list[str] | None = None
        self._rules: list[Rule] = []
        self._delay: float | None = None
        self._ruled = False

    def line(self, key: str, value: str) -> None:
        if key == "user-agent":
            if self._agents is None or self._ruled:
                self._close()
                self._agents = []
            self._agents.append(_agent(value))
        elif key in ("allow", "disallow") and self._agents is not None:
            self._ruled = True
            pattern = _pattern(value)
            if pattern is not None:
                self._rules.append(Rule(key == "allow", pattern))
                self.rule_count += 1
        elif key == "crawl-delay" and self._agents is not None:
            delay = _delay(value)
            if delay is not None:
                self._delay = delay if self._delay is None else max(self._delay, delay)
        elif key == "sitemap" and value != "":
            if len(self.sitemaps) < MAX_ROBOTS_SITEMAPS:
                self.sitemaps.append(value)
            else:
                self.ignored += 1

    def _close(self) -> None:
        if self._agents is not None:
            self.groups.append(Group(tuple(self._agents), tuple(self._rules), self._delay))
        self._agents, self._rules, self._delay, self._ruled = None, [], None, False

    def done(self) -> RobotsFile:
        self._close()
        if len(self.groups) > MAX_ROBOTS_GROUPS or self.rule_count > MAX_ROBOTS_RULES:
            return RobotsFile.unusable_file()
        return RobotsFile(tuple(self.groups), tuple(self.sitemaps), False, self.ignored)


def parse(content: bytes) -> RobotsFile:
    """The groups and ``Sitemap`` lines of ``content``; never raises for ``bytes`` in the bound."""
    if type(content) is not bytes or len(content) > MAX_ROBOTS_BYTES:
        raise connector_api.InvalidValue("content must be bytes of at most MAX_ROBOTS_BYTES")
    text = content.decode("utf-8", errors="replace").removeprefix("\ufeff")
    builder = _Builder()
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.partition("#")[0].strip(_WHITESPACE)
        key, colon, value = line.partition(":")
        if colon:
            builder.line(key.strip(_WHITESPACE).lower(), value.strip(_WHITESPACE))
        if len(builder.groups) > MAX_ROBOTS_GROUPS or builder.rule_count > MAX_ROBOTS_RULES:
            return RobotsFile.unusable_file()
    return builder.done()
