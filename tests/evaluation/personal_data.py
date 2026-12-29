"""What must not be in the public corpus (M11-2, criterion 2): addresses of people, account ids,
avatars and strings that look like credentials. ``findings`` names them; the copyright lines of
source files are exempt from the address rule only."""

from __future__ import annotations

import re

_COPYRIGHT = re.compile(r"copyright|\(c\)|©", re.IGNORECASE)
_PROJECT = "ASFMavenProject@fosstodon.org"  # a project's own handle, not a person's
_EMAIL = re.compile(r"[\w.+-]+(?:@| at )(?:[\w-]+(?:\.| dot ))+[a-z]{2,}(?![\w-])")
_PATTERNS = {
    "account id": re.compile(r"\b\d{6}:[0-9a-f]{8}-[0-9a-f-]{27}\b"),
    "user key": re.compile(r'ri:(?:userkey|username|account-id)=\\?"(?!synthetic-key-|person-)'),
    "chat account id": re.compile(r"(?:slack\.com/team/|<@)[UW][A-Z0-9]{8,}"),
    "avatar": re.compile(r"(?i)gravatar\.com|/avatar|avatarurl|useravatar|profilepicture"),
    "credential": re.compile(
        r"AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
        r"|xox[abprs]-[A-Za-z0-9-]{10,}|ATATT[A-Za-z0-9_=-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY"
        r"|Bearer [A-Za-z0-9._~+/-]{20,}|eyJ[A-Za-z0-9_-]{20,}\.eyJ"
        r"|(?i:password|passwd|secret|api_?key|token)\s*[=:]\s*['\"][^'\"\s]{8,}['\"]"
        r"|://[^/\s\"'<>:@]+:[^/\s\"'<>@]+@"
    ),
}


def findings(text: str) -> list[str]:
    """One text for each thing found: its kind and the line, cut short."""
    found = []
    for line in text.splitlines():
        for match in _EMAIL.finditer(line):
            if (
                not match[0].endswith("@example.org")
                and match[0] != _PROJECT
                and not _COPYRIGHT.search(line)
            ):
                found.append(f"address: {match[0]}")
        found += [f"{kind}: {line[:80]}" for kind, p in _PATTERNS.items() if p.search(line)]
    return found
