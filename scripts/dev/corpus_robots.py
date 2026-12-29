"""Reads ``robots.txt`` as RFC 9309 says (M11-2 decision 6). Pure: no I/O.

The standard library's parser takes ``*`` and ``$`` literally and the first rule that matches. Here
they are the wildcard and the end of the address, the longest rule that matches decides, and of two
of the same length the one that allows.
"""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit


def _groups(text: str) -> list[tuple[set[str], list[tuple[bool, str]]]]:
    groups: list[tuple[set[str], list[tuple[bool, str]]]] = []
    naming = False
    for line in text.splitlines():
        key, colon, value = line.split("#")[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if not colon:
            continue
        if key == "user-agent":
            if not naming:
                groups.append((set(), []))
            groups[-1][0].add(value.lower())
            naming = True
        elif key in ("allow", "disallow") and groups:
            naming = False
            if value:
                groups[-1][1].append((key == "allow", unquote(value)))
    return groups


def _matches(rule: str, path: str) -> bool:
    end = rule.endswith("$")
    pattern = ".*".join(re.escape(part) for part in rule.removesuffix("$").split("*"))
    return re.match(pattern + (r"\Z" if end else ""), path) is not None


def allowed(text: str, agent: str, url: str) -> bool:
    """Whether the ``robots.txt`` of ``text`` lets ``agent`` ask for ``url``."""
    groups = _groups(text)
    named = [rules for agents, rules in groups if agent.lower() in agents]
    chosen = named or [rules for agents, rules in groups if "*" in agents]
    parts = urlsplit(url)
    path = unquote(parts.path or "/") + (f"?{unquote(parts.query)}" if parts.query else "")
    found = [
        (len(rule), allow) for rules in chosen for allow, rule in rules if _matches(rule, path)
    ]
    return max(found)[1] if found else True
