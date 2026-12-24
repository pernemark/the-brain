"""M12-55: an exclude rule covers every spelling of a path (criteria 2, 4 to 7 and 10, all pure)."""

import random
from collections import Counter
from collections.abc import Callable

import pytest

from brain.connectors.web import identity_policy, path_policy
from brain.connectors.web.config_policy import WebConfigError, parse_config, parse_rules
from brain.connectors.web.host_policy import DEFAULT_PORTS
from brain.connectors.web.scope_policy import Scope, ScopeRule
from brain.connectors.web.url_policy import WebUrl, normalise

SITE = "https://site.test"
DEEP = "%2525252561"  # four levels of encoding: an escape is left after three decodings


def url(path: str) -> WebUrl:
    result = normalise(SITE + path)
    assert isinstance(result, WebUrl), path[:80]
    return result


def check(path: str, *exclude: str, include: str = "/", host: bool = False) -> str | None:
    named: dict[str, object] = {"host": "site.test"} if host else {}
    rules = [named | {"path_prefix": prefix} for prefix in exclude]
    return parse_rules([{"host": "site.test", "path_prefix": include}], rules).check(url(path))


PRIVATE = [
    "/private/a",
    "//private/a",
    "/private//a",
    "/private%2Fa",
    "/private%5Ca",
    "/%2Fprivate/a",
    "/%5Cprivate/a",
    "/private%252Fa",
    "/private%25252Fa",
    "/%2570rivate/a",
    "/PRIVATE/a",
    "/private;v=1/a",
    "/private%3Bv=1/a",
    "/;/private/a",
    "/;x=1/private/a",
    "/;x/private/a",
    "/%3B/private/a",
    "/.;/private/a",
    "/.%3Bx/private/a",
    "/;%2Fx/private/a",
    "/private/;x",
    "/private%2F.",
    "/x/..%2Fprivate/a",
    "/x/..%5Cprivate/a",
    "/x/..;/private/a",
    "/x/..;y=1/private/a",
    "/x/%252e%252e/private/a",
    "/.%2Fprivate/a",
    # Unclear: a slash or a backslash behind a ";", at whatever level the two are decoded.
    "/%3B%5Cb/private/a",
    "/%3B%5Cb/a/b",
    "/;%5Cb/a/b",
    "/;%252Fb/a/b",
    "/%3B%252Fb/a/b",
    "/%253B%5Cb/a/b",
    "/b;c;d%2Fe/a",
    "/;b%2Fx;c/private/a",  # between two ";": the parameters begin at the first
    f"/{DEEP}/b",
]


@pytest.mark.parametrize("host", [False, True])
@pytest.mark.parametrize("path", PRIVATE)
def test_each_spelling_is_excluded(path: str, host: bool) -> None:
    assert check(path) is None
    assert check(path, "/private/", host=host) == "excluded"
    # A rule for another host does not reach it, clear or not.
    other = parse_rules([{"host": "site.test"}], [{"host": "a.test", "path_prefix": "/private/"}])
    assert other.check(url(path)) is None


@pytest.mark.parametrize(
    "path",
    [
        "/private",
        "/private;v=1",
        "/privateer/a",
        "/public/private/a",
        "/x?p=/private/",
        "/x;p=private/a",
        "/x;private/a",
        "/100%25/private/a",
        "/",
    ],
)
def test_another_path_stays_in_scope(path: str) -> None:
    assert check(path, "/private/") is None


@pytest.mark.parametrize(
    ("prefix", "path", "expected"),
    [
        ("/privé/", "/priv%C3%A9/a", "excluded"),
        ("/privé/", "//priv%C3%A9/a", "excluded"),
        ("/privé/", "/priv%C3%89/a", "excluded"),
        ("/privé/", "/prive%CC%81/a", "excluded"),
        ("/privé/", "/PRIVE%CC%81/a", "excluded"),
        ("/privé/", "/prive/a", None),
        # Without case is more than in lower case: the capital form of the sharp s is "SS".
        ("/straße/", "/STRASSE/a", "excluded"),
        # Folding takes this letter apart: capital iota with dialytika, then a tonos.
        ("/\u0390/", "/\u03aa%CC%81/a", "excluded"),
        # A Greek question mark is composed to ";", but it cuts nothing.
        ("/a/", "/a%CD%BEx/b", None),
        # Bytes that are not UTF-8 are equal to the same bytes only.
        ("/%E9/", "/%E9/a", "excluded"),
        ("/%E9/", "//%E9/a", "excluded"),
        ("/%E9/", "/%FF/a", None),
        ("/%E9/", "/%C9/a", None),
        ("/%E9/", "/%EF%BF%BD/a", None),
        # The last segment is compared as the beginning of one.
        ("/priv", "/PRIVATE/a", "excluded"),
        ("/priv", "//private", "excluded"),
        ("/priv", "/x/private", None),
        ("/private/x", "/private%2Fxy", "excluded"),
        ("/private/x", "/private%2Fy", None),
    ],
)
def test_letters_and_bytes(prefix: str, path: str, expected: str | None) -> None:
    assert check(path, prefix) == expected


@pytest.mark.parametrize(
    "path", ["/docs/..%2Fprivate/a", "/docs/x/..;/a", "/DOCS/a", "//docs/a", "/docs%2Fa"]
)
def test_an_include_rule_does_not_widen(path: str) -> None:
    """Criterion 5."""
    assert check(path, include="/docs/") == "out_of_scope"
    assert check(path) is None


def test_an_include_rule_loses_the_unclear_paths_alone() -> None:
    for unclear in (f"/docs/{DEEP}", "/docs/%3B%5Cb", "/docs/;%2Fx", "/docs/x/%252e%252e/a"):
        assert check(unclear, include="/docs/") == "out_of_scope"
    for clear in ("/docs/a%2Fb", "/docs//a", "/docs/a;v=1/b", "/docs/A", "/docs/%2561"):
        assert check(clear, include="/docs/") is None


def test_a_seed_that_is_unclear_or_covered_is_refused() -> None:
    """Decision 9: with the include rules derived from the seeds, and with an exclude rule."""
    for config in (
        {"seeds": [{"url": f"{SITE}/docs/x/..%2Fa"}]},
        {"seeds": [{"url": f"{SITE}/docs/"}], "exclude": [{"path_prefix": "/Docs/"}]},
    ):
        with pytest.raises(WebConfigError) as caught:
            parse_config(config)
        assert str(caught.value) == "web setting 'seeds' entry 1 is invalid"


FORMS: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = [
    ("//", ("//a",), ("/a", "/a//b", "/")),
    ("/a//b/", ("/a//b/x",), ("/a/b/x",)),
    ("/private//", ("/private//a",), ("/private/a",)),
    ("/;x/", ("/;x/a",), ("/a", "/;y/a")),
    ("/.;x/", ("/.;x/a",), ("/a", "/;x/a")),
    ("/a/;", ("/a/;x",), ("/a/b",)),
    (f"/{DEEP}/", (f"/{DEEP}/x",), ("/a", "/a/x")),
    ("/x/..%2Fy/", ("/x/..%2Fy/z",), ("/y/z", "/x/y/z")),
    (
        "/docs;v=1/",
        ("/docs;v=1/a", "/DOCS;V=1/a", "/;y//docs;v=1/a", "/docs%3Bv=1/a"),
        ("/docs/a", "/docs;v=2/a", "/docs;v=11/a", "/docs;v=1"),
    ),
    ("/docs;/", ("/docs;/a", "//docs;/a"), ("/docs/a", "/docs;v/a")),
    ("/docs;v=1/private/", ("/docs;v=1/private;z/a",), ("/docs/private/a", "/docs;v=1/a")),
    ("/docs;v", ("/docs;v=1/a", "//docs;V=2"), ("/docs", "//docs/a", "//docs;w", "//docsx;v")),
    ("/a%2Fb/", ("/a%2Fb/x", "/a/b/x"), ("/a/c/x", "/a")),
    ("/a%5Cb/", ("/a%5Cb/x", "/a/b/x"), ("/ab/x",)),
    ("/a%2F.", ("/a%2F.", "/a/x"), ("/b",)),
    ("/", ("/", "/a", "//", "/;x", "/%FF"), ()),
]


@pytest.mark.parametrize(("prefix", "covered", "not_covered"), FORMS)
def test_a_rule_that_names_a_form_means_that_form(
    prefix: str, covered: tuple[str, ...], not_covered: tuple[str, ...]
) -> None:
    """Criterion 6: and each of them covers what is unclear."""
    for path in (*covered, "/x/..%2Fy", f"/{DEEP}", "/;%2Fz"):
        assert check(path, prefix) == "excluded", path
    for path in not_covered:
        assert check(path, prefix) is None, path


def test_the_address_does_not_change() -> None:
    """Criterion 7, without the wire (``test_exclude_spellings_crawl``)."""
    address = url("/a//b;v=1/C%2Fd")
    assert parse_rules([{"host": "site.test"}], [{"path_prefix": "/z/"}]).check(address) is None
    assert address.text == f"{SITE}/a//b;v=1/C%2Fd"
    assert identity_policy.external_id(address) == address.text


def test_the_work_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """Criterion 10: three decodings at most, and one reading per address and per rule."""
    counts: Counter[str] = Counter()

    def counted(name: str) -> None:
        real: Callable[[object], object] = getattr(path_policy, name)

        def wrapper(value: object) -> object:
            counts[name] += 1
            return real(value)

        monkeypatch.setattr(path_policy, name, wrapper)

    rules = [{"path_prefix": f"/r{number}/"} for number in range(200)]
    scope = parse_rules([{"host": "site.test"}], rules)
    long = "/%" + "25" * 1000
    deep = url(long + "/x")
    counted("read_path")
    counted("_decode")
    assert scope.check(url("/a")) is None  # each rule is read now, for the first time
    assert counts == {"read_path": 201}
    counts.clear()
    assert scope.check(deep) == "excluded"
    assert counts == {"read_path": 1, "_decode": 3}
    counts.clear()
    for path in ("/a%2Fb", "/a%252Fb"):
        assert Scope(scope.include, scope.exclude).check(url(path)) is None
    assert counts == {"read_path": 2, "_decode": 3}


# Criterion 4. Fixed seeds; every path is made of these pieces.
PIECES = ["a", "a", "b", "A", "/", "/", ".", "..", ";", "%2F", "%5C", "%2E", "%3B", "%25"]
PIECES += ["%252F", "%255C", "%252E", "%253B", "%61", "%2561", "2F", "/a/"]


def random_path(rng: random.Random, most: int = 9) -> str:
    return "/" + "".join(rng.choice(PIECES) for _ in range(rng.randint(0, most)))


def test_never_less_than_before() -> None:
    rng = random.Random(1255)
    hosts = [None, None, "site.test", "a.test"]
    seen: Counter[str] = Counter()

    def rule(host: str | None, prefix: str) -> ScopeRule:
        scheme = rng.choice([None, None, "http", "https"])
        port = rng.choice([None, None, 443, 8443])
        return ScopeRule(scheme, host, False, port, url(prefix).path)

    def covered_before(one: ScopeRule, address: WebUrl, unnamed_port: int) -> bool:
        """The meaning up to M12-55: the path begins with the prefix as plain text."""
        return (
            one.scheme in (None, address.scheme)
            and one.host in (None, address.host)
            and (one.port or unnamed_port) == address.effective_port
            and address.path.startswith(one.path_prefix)
        )

    for _ in range(20_000):
        address = normalise(rng.choice(["http", "https"]) + "://site.test" + random_path(rng))
        assert isinstance(address, WebUrl)
        include = rule("site.test", rng.choice(["/", "/a", "/a/", random_path(rng, 3)]))
        exclude = rule(rng.choice(hosts), random_path(rng, 4))
        default = DEFAULT_PORTS[address.scheme]
        shut = covered_before(exclude, address, address.effective_port)
        let_in = covered_before(include, address, default)
        now = Scope((include,), (exclude,)).check(address)
        everything = Scope((ScopeRule(port=address.effective_port),), (exclude,)).check(address)
        assert everything == "excluded" or not shut
        assert now is not None or (let_in and not shut)
        alone = Scope((include,)).check(address)
        assert (alone is None) == let_in or (alone == "out_of_scope" and include.path_prefix != "/")
        seen["in scope"] += now is None
        seen["covered before"] += shut
        seen["covered now only"] += everything == "excluded" and not shut
        seen["excluded"] += now == "excluded"
        seen["no longer included"] += let_in and alone is not None
        seen["shut, and no longer included"] += shut and let_in and now == "out_of_scope"
    assert len(seen) == 6
    assert min(seen.values()) > 4, seen


def decoded(path: str) -> str:
    """One decoding, as a server does it; written apart from the code under test."""
    out = path.split("%")
    done = out[0]
    for part in out[1:]:
        pair = part[:2]
        is_escape = len(pair) == 2 and all(c in "0123456789abcdefABCDEF" for c in pair)
        done += chr(int(pair, 16)) + part[2:] if is_escape else "%" + part
    return done


def merged(path: str) -> str:
    while "//" in path:
        path = path.replace("//", "/")
    return path


STEPS: list[Callable[[str], str]] = [
    decoded,
    lambda path: path.replace("\\", "/"),
    lambda path: "/".join(segment.split(";", 1)[0] for segment in path.split("/")),
    merged,
    path_policy.remove_dot_segments,
]


def reached(path: str, steps: int) -> set[str]:
    """Every path a server comes to by up to ``steps`` steps, in any order, repeats included."""
    found = {path}
    newest = {path}
    for _ in range(steps):
        newest = {step(one) for one in newest for step in STEPS} - found
        found |= newest
    return found


def test_whatever_a_server_can_take_for_the_excluded_area_is_excluded() -> None:
    rng = random.Random(566)
    scope = parse_rules([{"host": "site.test"}], [{"path_prefix": "/a/"}])
    kinds: Counter[str] = Counter()
    for _ in range(12_000):
        path = url(random_path(rng)).path
        # Letter case is not a step here: the table has it.
        reaches = any(one.startswith("/a/") for one in reached(path, 5))
        excluded = scope.check(url(path)) == "excluded"
        assert excluded or not reaches, path
        kinds["reached, not plainly"] += reaches and not path.startswith("/a/")
        kinds["in scope"] += not excluded
        kinds["unclear"] += path_policy.read_path(path).unclear
    assert min(kinds.values()) > 1_000, kinds
    assert len(kinds) == 3
