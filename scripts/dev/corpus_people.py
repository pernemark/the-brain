"""Takes people out of recorded text (M11-2 decision 4). Pure: no I/O.

Every identity that any source names (a display name, a login, an e-mail address, a user key) is
told to :meth:`People.know`; identities that one record links are one person. Numbers are given in
the order of the sorted identities, so the same sources give the same made-up names. The table
lives in memory only: it is never written or printed.

Prose (``prose=True``) also loses single parts of a name (a first or a family name) and unknown
``@`` handles. Source code loses full names, logins and addresses only, and keeps its copyright
lines, which the licence asks for.
"""

from __future__ import annotations

import re
import unicodedata
from html.entities import codepoint2name

EMAIL = re.compile(r"(?:[\w+-]+ dot )*[\w.+-]+(?:@| at )(?:[\w-]+(?:\.| dot ))+[a-z]{2,}(?![\w-])")
MENTION = re.compile(r"(?<![\w@./-])@([A-Za-z][A-Za-z0-9-]{2,38})(?![\w-])(?![.(])")
WIKI_MENTION = re.compile(r"\[~[^\]]{1,80}\]")
HOME = re.compile(r"(/home/|/Users/|\\Users\\)([\w.-]+)")
SLACK = re.compile(r"(slack\.com/team/|<@)([UW][A-Z0-9]{8,})")
NUMBER = re.compile(r"0[xX][0-9a-fA-F_]+|0[bB][01_]+|[0-9][0-9_]*[lLfFdD]?")
# Addresses of a project and the home directories of services: nobody's.
PROJECT_ADDRESSES = frozenset({"asfmavenproject@fosstodon.org"})
SERVICE_ACCOUNTS = frozenset(
    {"runner", "repository", "jenkins", "travis", "ubuntu", "vagrant", "root", "build"}
)
COPYRIGHT = re.compile(r"copyright|\(c\)|©", re.IGNORECASE)
# Java and Javadoc words after "@", and names that are no person.
TAGS = frozenset(
    {
        "author",
        "param",
        "return",
        "returns",
        "throws",
        "exception",
        "see",
        "since",
        "version",
        "deprecated",
        "serial",
        "override",
        "link",
        "code",
        "value",
        "inheritdoc",
        "literal",
        "test",
        "named",
        "inject",
        "singleton",
        "component",
        "parameter",
        "mojo",
        "before",
        "after",
        "beforeeach",
        "aftereach",
        "beforeall",
        "afterall",
        "disabled",
        "nullable",
        "nonnull",
        "suppress",
        "suppresswarnings",
        "functionalinterface",
        "safevarargs",
        "documented",
        "retention",
        "target",
        "interface",
        "parameterizedtest",
        "noextend",
        "noimplement",
        "noinstantiate",
        "noreference",
        "nooverride",
        "execute",
        "requirement",
        "reproducesplexusbug",
        "threadsafe",
        "person",
        "valuesource",
        "methodsource",
        "csvsource",
        "tempdir",
        "extendwith",
        "timeout",
        "ignore",
        "apache",
        "github",
        "maven",
        "example",
        "media",
        "import",
        "keyframes",
        "font-face",
    }
)
# Words that are no name, although a name list holds them.
COMMON = frozenset(
    {
        "will",
        "may",
        "the",
        "and",
        "for",
        "not",
        "java",
        "maven",
        "apache",
        "git",
        "hub",
        "bot",
        "jira",
        "build",
        "core",
        "test",
        "commons",
        "resolver",
        "release",
        "project",
        "dev",
        "asf",
        "infra",
        "team",
        "foundation",
        "software",
        "automation",
        "service",
        "open",
        "source",
        "code",
        "new",
        "system",
        "user",
        "admin",
        "root",
        "info",
        "mail",
        "apache.org",
        "github",
        "dependabot",
        "jenkins",
        "travis",
        "user-guide",
        "api",
        "impl",
        "util",
        "spi",
        "tools",
        "demo",
        "main",
        "master",
        "trunk",
        "site",
        "docs",
        "support",
        "web",
        "data",
        "file",
        "name",
        "version",
        "unknown",
        "anonymous",
        "none",
        "null",
        "true",
        "false",
        "this",
        "that",
        "with",
        "from",
        "class",
        "object",
        "string",
        "method",
        "type",
        "list",
        "map",
        "set",
        "job",
        "run",
        "fix",
        "add",
        "use",
        "see",
    }
)


def fold(text: str) -> str:
    """``text`` without accents, with the Nordic letters spelled out."""
    for letter, plain in (
        ("ø", "oe"),
        ("Ø", "Oe"),
        ("æ", "ae"),
        ("Æ", "Ae"),
        ("å", "aa"),
        ("Å", "Aa"),
    ):
        text = text.replace(letter, plain)
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _spellings(name: str) -> set[str]:
    nfkd = unicodedata.normalize("NFKD", name)
    bare = "".join(c for c in nfkd if not unicodedata.combining(c)).replace("ø", "o")
    entities = "".join(
        f"&{codepoint2name[ord(c)]};" if ord(c) > 127 and ord(c) in codepoint2name else c
        for c in name
    )
    return {name, fold(name), bare, entities, unicodedata.normalize("NFD", name)}


class People:
    def __init__(self) -> None:
        self._parent: dict[tuple[str, str], tuple[str, str]] = {}
        self._numbers: dict[tuple[str, str], int] | None = None
        self._accounts: dict[str, int] = {}  # chat account id -> number, as first seen
        self._patterns: dict[bool, tuple[re.Pattern[str] | None, dict[str, tuple[str, str]]]] = {}

    # --- what is known --------------------------------------------------------------------------

    def _root(self, key: tuple[str, str]) -> tuple[str, str]:
        self._parent.setdefault(key, key)
        while self._parent[key] != key:
            self._parent[key] = self._parent[self._parent[key]]
            key = self._parent[key]
        return key

    def know(self, *, name: str = "", login: str = "", email: str = "", key: str = "") -> None:
        """One record of one person; every part is optional."""
        found: list[tuple[str, str]] = []
        name = " ".join(name.replace('"', "").split()).strip(" .,;:<>()[]")
        if "@" in name:
            email, name = email or name, ""
        if name and name.casefold() not in COMMON:
            if " " in name:
                found.append(("name", name))
            elif len(name) >= 3:
                found.append(("login", name))
        login = login.strip(" .,;:@")
        if len(login) >= 3 and login.casefold() not in COMMON and "[bot]" not in login:
            found.append(("login", login))
        if EMAIL.fullmatch(email.strip().lower()):
            found.append(("email", email.strip().lower()))
        if len(key) >= 8:
            found.append(("key", key))
        for one in found:
            self._parent[self._root(one)] = self._root(found[0])
        if found:
            self._numbers, self._patterns = None, {}

    def _number(self, identity: tuple[str, str]) -> int:
        if self._numbers is None:
            roots = sorted({self._root(k) for k in list(self._parent)}, key=self._members_key)
            self._numbers = {root: n for n, root in enumerate(roots, start=1)}
        return self._numbers[self._root(identity)]

    def _members_key(self, root: tuple[str, str]) -> tuple[str, str]:
        return min(k for k in list(self._parent) if self._root(k) == root)

    def made_up(self, identity: tuple[str, str], kind: str) -> str:
        number = f"{self._number(identity):04d}"
        if kind == "email":
            return f"person-{number}@example.org"
        if kind == "name":
            return f"Person {number}"
        if kind == "key":
            return f"synthetic-key-{number}"
        return f"person-{number}"

    # --- replacing ------------------------------------------------------------------------------

    def _words(self, prose: bool) -> tuple[re.Pattern[str] | None, dict[str, tuple[str, str]]]:
        if prose in self._patterns:
            return self._patterns[prose]
        words: dict[str, tuple[str, str]] = {}  # spelling -> identity
        numbers: set[str] = set()  # logins that read as a number: only after "@", never in code
        parts: dict[str, tuple[str, str]] = {}
        for kind, value in sorted(self._parent):
            if kind == "name":
                for spelling in _spellings(value):
                    words.setdefault(spelling.casefold(), (kind, value))
                for part in re.split(r"[ \-]+", value):
                    part = part.strip(".,()")
                    if len(part) >= 3 and part[0].isupper() and part.casefold() not in COMMON:
                        for spelling in _spellings(part):
                            parts.setdefault(spelling, (kind, value))
            elif kind == "login" and NUMBER.fullmatch(value):
                if prose:
                    words.setdefault(value.casefold(), (kind, value))
                    numbers.add(value.casefold())
            elif kind in ("login", "key") and (prose or len(value) >= 5):
                for spelling in _spellings(value):
                    words.setdefault(spelling.casefold(), (kind, value))
        choices = [("(?<=@)" if w in numbers else "") + f"(?i:{re.escape(w)})" for w in words]
        if prose:  # a single part counts only as it is written: capital first
            for part, identity in parts.items():
                if part.casefold() not in words:
                    words[part] = identity
                    choices.append(re.escape(part))
        choices.sort(key=lambda c: (-len(c.removeprefix("(?<=@)")), c))
        pattern = None
        if choices:
            pattern = re.compile(r"(?<![^\W_])(?:" + "|".join(choices) + r")(?![^\W_])")
        self._patterns[prose] = (pattern, words)
        return pattern, words

    def scrub(self, text: str, *, prose: bool, mentions: bool = True) -> str:
        """``mentions``: whether an unknown ``@`` handle is taken for a person. It is in what
        people write to each other, not in the files of a repository, where it is a tag."""
        if prose:
            return self._line(text, prose, mentions)
        return "".join(
            line if COPYRIGHT.search(line) else self._line(line, prose, mentions)
            for line in text.splitlines(keepends=True)
        )

    def _line(self, text: str, prose: bool, mentions: bool) -> str:
        def address(match: re.Match[str]) -> str:
            value = match[0].lower().replace(" at ", "@").replace(" dot ", ".")
            if value.endswith("@example.org") or value in PROJECT_ADDRESSES:
                return match[0]
            known = ("email", value)
            return self.made_up(known, "email") if known in self._parent else "person@example.org"

        def word(match: re.Match[str]) -> str:
            found = words.get(match[0].casefold()) or words.get(match[0])
            assert found is not None, "a spelling without its identity"
            return self.made_up(found, found[0])

        text = EMAIL.sub(address, text)

        def account(match: re.Match[str]) -> str:
            number = self._accounts.setdefault(match[2], len(self._accounts) + 1)
            return f"{match[1]}synthetic-user-{number:04d}"

        text = SLACK.sub(account, text)
        text = HOME.sub(lambda m: m[0] if m[2] in SERVICE_ACCOUNTS else m[1] + "user", text)
        if prose:
            text = WIKI_MENTION.sub("[~person]", text)
        pattern, words = self._words(prose)
        if pattern is not None:
            text = pattern.sub(word, text)
        if prose and mentions:
            text = MENTION.sub(
                lambda m: (
                    m[0]
                    if m[1].casefold() in TAGS or m[1].startswith(("person-", "synthetic-user-"))
                    else "@person"
                ),
                text,
            )
        return text
