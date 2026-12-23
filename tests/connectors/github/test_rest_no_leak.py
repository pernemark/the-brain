"""M05-2 criterion 10: the canary never leaves through a log, an error or a ``repr``."""

from __future__ import annotations

import io
import logging
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

import pytest

import brain.connectors.github as github
from brain.connectors.github import ApiError, NotModified, TokenCredentials
from brain.core.log import JsonFormatter
from brain.testing.fake_fetch import Exchange

from .rest_support import API, CANARY, JSON, CountingProvider, Reads, Rig, answer, body, ok, rig

pytestmark = pytest.mark.anyio
REPO = f"{API}/repositories/1001"
TEAMS = f"{REPO}/teams?per_page=100"
Run = Callable[[Rig], Awaitable[object]]


@pytest.fixture
def captured() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.setLevel(logging.DEBUG)
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield stream
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


def get_repo(etag: object = None) -> Run:
    async def run(built: Rig) -> object:
        return await built.client.get_object(("repositories", 1001), etag=etag)

    return run


def get_teams(built: Rig) -> Awaitable[object]:
    return built.client.get_listing(("repositories", 1001, "teams"))


def canary_token_rig(exchanges: list[Exchange]) -> Rig:
    return rig(exchanges, reads=Reads(token=CANARY))


SEGMENT_URL = f"{API}/repositories/{CANARY}"
QUERY_URL = f"{REPO}/collaborators?affiliation={CANARY}&per_page=100"
LINKED = f"{TEAMS}&page={CANARY}"
ETAG = f'"{CANARY}"'
BAD_JSON = body({"login": CANARY})[:-1] + b",}"

# (name, exchanges, run, a rig builder): each run either succeeds or fails, as relevant.
SCENARIOS: list[tuple[str, list[Exchange], Run, Callable[[list[Exchange]], Rig]]] = [
    ("token ok", [ok(REPO)], get_repo(), canary_token_rig),
    ("token 401", [answer(REPO, 401, times=2)], get_repo(), canary_token_rig),
    ("token 404", [answer(REPO, 404)], get_repo(), canary_token_rig),
    (
        "segment ok",
        [ok(SEGMENT_URL)],
        lambda b: b.client.get_object(("repositories", CANARY)),
        rig,
    ),
    (
        "segment 404",
        [answer(SEGMENT_URL, 404)],
        lambda b: b.client.get_object(("repositories", CANARY)),
        rig,
    ),
    (
        "segment refused",
        [],
        lambda b: b.client.get_object(("repositories", CANARY + "/..")),
        rig,
    ),
    (
        "query ok",
        [ok(QUERY_URL, [])],
        lambda b: b.client.get_listing(
            ("repositories", 1001, "collaborators"), (("affiliation", CANARY),)
        ),
        rig,
    ),
    (
        "query 503",
        [answer(QUERY_URL, 503, times=3)],
        lambda b: b.client.get_listing(
            ("repositories", 1001, "collaborators"), (("affiliation", CANARY),)
        ),
        rig,
    ),
    (
        "query refused",
        [],
        lambda b: b.client.get_object(("repositories",), (("affiliation", CANARY + "&x"),)),
        rig,
    ),
    (
        "link followed then 404",
        [ok(TEAMS, [{"id": 1}], (("Link", f'<{LINKED}>; rel="next"'),)), answer(LINKED, 404)],
        get_teams,
        rig,
    ),
    (
        "link followed ok",
        [ok(TEAMS, [{"id": 1}], (("Link", f'<{LINKED}>; rel="next"'),)), ok(LINKED, [])],
        get_teams,
        rig,
    ),
    (
        "link refused",
        [ok(TEAMS, [], (("Link", f'<https://{CANARY.lower()}.test/x>; rel="next"'),))],
        get_teams,
        rig,
    ),
    (
        "link unreadable",
        [ok(TEAMS, [], (("Link", f"<{CANARY}"),))],
        get_teams,
        rig,
    ),
    (
        "etag 304",
        [Exchange("GET", REPO, 304, (("ETag", ETAG),), b"", require=(("If-None-Match", ETAG),))],
        get_repo(ETAG),
        rig,
    ),
    ("etag returned", [ok(REPO, {"id": 1}, (("ETag", ETAG),))], get_repo(), rig),
    ("etag 304 unsent", [answer(REPO, 304, (("ETag", ETAG),))], get_repo(ETAG + " "), rig),
    ("header ok", [ok(REPO, {"id": 1}, (("X-Synthetic", CANARY),))], get_repo(), rig),
    (
        "header 500",
        [answer(REPO, 500, (("X-Synthetic", CANARY),), times=3)],
        get_repo(),
        rig,
    ),
    (
        "header rate",
        [answer(REPO, 429, (("Retry-After", "99999"), ("X-Synthetic", CANARY)))],
        get_repo(),
        rig,
    ),
    ("4xx body", [answer(REPO, 403, JSON, body({"message": CANARY}))], get_repo(), rig),
    ("4xx body 422", [answer(REPO, 422, JSON, body({"message": CANARY}))], get_repo(), rig),
    (
        "5xx body",
        [answer(REPO, 502, (("Content-Type", "text/html"),), CANARY.encode(), times=3)],
        get_repo(),
        rig,
    ),
    ("200 bad json", [Exchange("GET", REPO, 200, JSON, BAD_JSON)], get_repo(), rig),
    (
        "200 bad type",
        [Exchange("GET", REPO, 200, (("Content-Type", "text/plain"),), CANARY.encode())],
        get_repo(),
        rig,
    ),
    (
        "200 bad entry",
        [ok(TEAMS, [{"id": 1}, CANARY])],
        get_teams,
        rig,
    ),
]


def chain_texts(error: BaseException) -> Iterator[str]:
    seen: set[int] = set()
    pending: list[BaseException | None] = [error]
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield str(current)
        yield repr(current)
        yield repr(current.args)
        yield repr(vars(current)) if hasattr(current, "__dict__") else ""
        pending.extend([current.__cause__, current.__context__])


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s[0] for s in SCENARIOS])
async def test_canary_never_leaks(
    scenario: tuple[str, list[Exchange], Run, Callable[[list[Exchange]], Rig]],
    captured: io.StringIO,
) -> None:
    _, exchanges, run, build = scenario
    built = build(exchanges)
    texts: list[str] = [repr(built.client), str(built.client), repr(built.source)]
    result: object = None
    try:
        result = await run(built)
    except Exception as error:  # every failure is inspected below
        texts.extend(chain_texts(error))
    texts.append(repr(result))
    texts.append(str(result))
    provider = TokenCredentials(built.source, API)
    try:
        texts.append(repr(await provider.credential()))
    except Exception as error:
        texts.extend(chain_texts(error))
    texts.append(repr(provider))
    texts.append(captured.getvalue())
    for text in texts:
        assert CANARY not in text
        assert CANARY.lower() not in text


async def test_repr_of_values_and_doubles(captured: io.StringIO) -> None:
    provider = CountingProvider(token=CANARY)
    built = rig([ok(REPO, {"id": 1}, (("ETag", ETAG),))], provider=provider)
    found = await built.client.get_object(("repositories", 1001))
    credential = await provider.credential()
    for value in (found, NotModified(), built.client, credential, provider):
        assert CANARY not in repr(value)
        assert CANARY not in str(value)
    assert CANARY not in captured.getvalue()


def test_no_module_reveals_a_secret() -> None:
    """No module reveals a secret but ``app_jwt.py``, which reads the App key once (M05-5)."""
    package = Path(github.__file__).resolve().parent
    assert (package / "rest_client.py").is_file()
    assert (package / "app_jwt.py").is_file()
    for path in package.glob("*.py"):
        expected = 1 if path.name == "app_jwt.py" else 0
        assert path.read_text(encoding="utf-8").count(".reveal(") == expected, path.name


async def test_final_url_on_a_look_alike_host_is_refused(captured: io.StringIO) -> None:
    look_alike = "https://api.github.com.attacker.test/repositories/1001"
    moved = answer(REPO, 307, (("Location", look_alike),))
    built = canary_token_rig([moved, ok(look_alike, {"login": CANARY})])
    with pytest.raises(ApiError) as raised:
        await built.client.get_object(("repositories", 1001))
    assert raised.value.reason == "redirect"
    first, second = built.transport.sent
    assert first.header("Authorization") is not None
    assert second.url == look_alike
    assert second.header("Authorization") is None
    texts = [*chain_texts(raised.value), repr(built.client), captured.getvalue()]
    for text in texts:
        assert CANARY not in text
        assert CANARY.lower() not in text
