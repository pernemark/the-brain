"""The scope decision for a normalised URL (pure; criterion 9 of ``docs/work/M04-2.md``).

A URL matches a rule when all of these hold: the rule's ``scheme`` is absent or equals the URL's;
the rule's ``host`` is absent (an exclude rule only) or equals the URL's host, or ``subdomains``
is true and the URL's host ends with a dot and the rule's host; the URL's effective port (its port,
or the scheme's default) equals the rule's effective port (its port, or the default of the URL's
scheme when the rule has none); and the URL's path starts with the rule's ``path_prefix`` as a plain
string prefix (``/guide/`` matches ``/guide/x`` and ``/guide/``, not ``/guide`` or ``/guidelines``;
the query plays no part). Hosts compare in normal form only: no ``www.`` folding, no scheme upgrade.

``Scope.check`` returns ``None`` (in scope) when at least one include rule matches and no exclude
rule matches, ``"excluded"`` when an include and an exclude rule match (exclude wins), and
``"out_of_scope"`` otherwise. Whether a host is reachable is the fetch layer's decision, never this
module's: an IP literal is in scope only when a rule names exactly that literal.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.web import host_policy
from brain.connectors.web.url_policy import SCHEMES, WebUrl
from brain.core import connector_api

SCOPE_REASONS = ("out_of_scope", "excluded")


@dataclass(frozen=True)
class ScopeRule:
    """One include or exclude rule, already in normal form (see ``config_policy``)."""

    scheme: str | None = None
    host: str | None = None
    subdomains: bool = False
    port: int | None = None
    path_prefix: str = "/"

    def __post_init__(self) -> None:
        bad = connector_api.InvalidValue("not a scope rule in normal form")
        if self.scheme is not None and (type(self.scheme) is not str or self.scheme not in SCHEMES):
            raise bad
        if self.host is not None and (
            type(self.host) is not str or host_policy.normal_host(self.host) != self.host
        ):
            raise bad
        if type(self.subdomains) is not bool:
            raise bad
        if self.port is not None and (
            type(self.port) is not int or not 1 <= self.port <= host_policy.MAX_PORT
        ):
            raise bad
        if type(self.path_prefix) is not str or not self.path_prefix.startswith("/"):
            raise bad
        if self.subdomains and (
            self.host is None
            or host_policy.is_ip_literal(self.host)
            or host_policy.label_count(self.host) < 2
        ):
            raise bad

    def matches(self, url: WebUrl) -> bool:
        if self.scheme is not None and self.scheme != url.scheme:
            return False
        if self.host is not None and not self._host_matches(self.host, url.host):
            return False
        wanted = self.port if self.port is not None else host_policy.DEFAULT_PORTS[url.scheme]
        return wanted == url.effective_port and url.path.startswith(self.path_prefix)

    def _host_matches(self, rule_host: str, host: str) -> bool:
        return host == rule_host or (self.subdomains and host.endswith("." + rule_host))


@dataclass(frozen=True)
class Scope:
    include: tuple[ScopeRule, ...]
    exclude: tuple[ScopeRule, ...] = ()

    def __post_init__(self) -> None:
        for rules in (self.include, self.exclude):
            if type(rules) is not tuple or any(type(rule) is not ScopeRule for rule in rules):
                raise connector_api.InvalidValue("scope rules must be a tuple of ScopeRule")

    def check(self, url: WebUrl) -> str | None:
        """``None`` when the URL is in scope, else ``excluded`` or ``out_of_scope``."""
        if type(url) is not WebUrl:
            raise connector_api.InvalidValue("url must be a WebUrl")
        if not any(rule.matches(url) for rule in self.include):
            return "out_of_scope"
        if any(rule.matches(url) for rule in self.exclude):
            return "excluded"
        return None
