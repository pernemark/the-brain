"""Identity adapters and their fakes (M03-1 criteria 3 and 4, amendments M02-8 1 and 3).

A mapping failure never yields a principal set; authentication refuses every malformed,
unknown, expired or altered token with one message; tokens are compared in constant time.
Synthetic values only.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from brain.core.identity import (
    MAX_CREDENTIAL_LENGTH,
    AuthenticationFailed,
    AuthenticationUndecided,
    Caller,
    DirectoryIdentity,
    MappingUnavailable,
    authenticate,
    map_principals,
)
from brain.core.principals import InvalidPrincipal, Principal, parse_principal
from brain.testing.fake_identity import FakeAuthenticator, FakeMappingProvider

pytestmark = pytest.mark.anyio
P = parse_principal
ALICE = DirectoryIdentity("alice")
BOB = DirectoryIdentity("bob")


def provider() -> FakeMappingProvider:
    return FakeMappingProvider(
        members={"alice": ["eng", "ops"], "bob": ["ops"]},
        groups={
            # One directory group grants access in two source systems: one principal in each
            # system's own namespace (amendment M02-8 1).
            "eng": ["wiki:group/eng", "tracker:group/eng"],
            "ops": ["github:team/org-1/ops"],
        },
        direct={"bob": ["fs:gid/server-1/1000"]},
    )


# --- criterion 3: MappingProvider -----------------------------------------------------------------


async def test_the_fake_maps_from_its_table() -> None:
    mapped = await map_principals(provider(), ALICE)
    assert mapped == {P("wiki:group/eng"), P("tracker:group/eng"), P("github:team/org-1/ops")}
    assert await map_principals(provider(), BOB) == {
        P("github:team/org-1/ops"),
        P("fs:gid/server-1/1000"),
    }


async def test_one_group_maps_to_two_principals_in_two_namespaces() -> None:
    fake = FakeMappingProvider(
        members={"carol": ["eng"]}, groups={"eng": ["wiki:group/eng", "tracker:group/eng"]}
    )
    mapped = await map_principals(fake, DirectoryIdentity("carol"))
    assert {principal.namespace for principal in mapped} == {"wiki", "tracker"}
    assert len(mapped) == 2


async def test_an_unknown_identity_maps_to_the_empty_set() -> None:
    assert await map_principals(provider(), DirectoryIdentity("nobody")) == frozenset()


async def test_a_failing_provider_raises_and_never_yields_a_set() -> None:
    fake = provider()
    fake.fail()
    with pytest.raises(MappingUnavailable):
        await fake.principals_for(ALICE)
    with pytest.raises(MappingUnavailable):
        await map_principals(fake, ALICE)
    fake.recover()
    assert await map_principals(fake, ALICE)


async def test_a_provider_time_out_raises() -> None:
    fake = provider()
    fake.time_out()
    with pytest.raises(MappingUnavailable):
        await fake.principals_for(ALICE)
    with pytest.raises(MappingUnavailable):
        await map_principals(fake, ALICE)


async def test_a_stalled_provider_is_ended_by_the_callers_time_out() -> None:
    fake = provider()
    fake.stall()
    with pytest.raises(MappingUnavailable):
        await map_principals(fake, ALICE, timeout_seconds=0.02)


class Raising:
    def __init__(self, error: BaseException) -> None:
        self.error = error

    async def principals_for(self, identity: DirectoryIdentity) -> frozenset[Principal]:
        raise self.error


@pytest.mark.parametrize(
    "error",
    [RuntimeError("sentinel-77"), OSError("sentinel-77"), TimeoutError(), KeyError("alice")],
)
async def test_any_provider_exception_becomes_mapping_unavailable(error: Exception) -> None:
    with pytest.raises(MappingUnavailable) as info:
        await map_principals(Raising(error), ALICE)
    assert "sentinel" not in str(info.value)
    assert "alice" not in str(info.value)
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


class Answering:
    def __init__(self, answer: object) -> None:
        self.answer = answer

    async def principals_for(self, identity: DirectoryIdentity) -> Any:
        return self.answer


@pytest.mark.parametrize(
    "answer",
    [
        None,
        [P("fake:group/a")],  # not a frozenset
        {P("fake:group/a")},
        frozenset({"fake:group/a"}),  # strings, not principals
        frozenset({P("fake:group/a"), "fake:group/b"}),  # one bad entry discards all
        frozenset({P("public")}),  # a directory never grants public
        frozenset({P("fake:group/a"), P("service:name/indexer")}),  # nor a platform principal
        frozenset({P("user:id/alice")}),
    ],
)
async def test_a_malformed_answer_discards_the_whole_result(answer: object) -> None:
    with pytest.raises(MappingUnavailable):
        await map_principals(Answering(answer), ALICE)


async def test_an_altered_principal_in_an_answer_is_parsed_again() -> None:
    forged = P("fake:group/a")
    object.__setattr__(forged, "value", "public")
    with pytest.raises(MappingUnavailable):
        await map_principals(Answering(frozenset({forged})), ALICE)


def test_the_fake_refuses_invalid_principals_in_its_table() -> None:
    with pytest.raises(InvalidPrincipal):
        FakeMappingProvider(groups={"eng": ["wiki:group/eng "]})


@pytest.mark.parametrize("value", ["", "a b", "a,b", "\u200b", "x" * 257, None, 5])
def test_invalid_directory_identities_are_refused(value: Any) -> None:
    with pytest.raises(InvalidPrincipal):
        DirectoryIdentity(value)


# --- amendment M02-8 3: no normalising ------------------------------------------------------------


@pytest.mark.parametrize(
    ("evidence", "variant"),
    [
        ("wiki:group/eng", "wiki:group/ENG"),
        ("wiki:group/eng", "wiki:group/Eng"),
        ("wiki:group/eng", "wiki:group/\uff45\uff4e\uff47"),  # fullwidth
        ("wiki:group/eng", "wiki:group/\u0435ng"),  # Cyrillic e
        ("wiki:group/café", "wiki:group/CAFÉ"),
        ("wiki:group/ﬁle", "wiki:group/file"),  # a ligature and its expansion stay distinct
    ],
)
async def test_a_look_alike_mapping_never_matches_evidence(evidence: str, variant: str) -> None:
    fake = FakeMappingProvider(members={"dave": ["g"]}, groups={"g": [variant]})
    mapped = await map_principals(fake, DirectoryIdentity("dave"))
    assert mapped == {P(variant)}
    assert P(evidence) not in mapped
    assert not mapped & {P(evidence)}


async def test_identity_lookup_is_exact() -> None:
    fake = provider()
    for variant in ("Alice", "ALICE", "\uff41\uff4c\uff49\uff43\uff45", "alic\u0435"):
        assert await map_principals(fake, DirectoryIdentity(variant)) == frozenset()


# --- criterion 4: CallerAuthenticator -------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def issued(kind: Any = "user", who: str = "alice") -> tuple[FakeAuthenticator, Clock, str]:
    clock = Clock()
    auth = FakeAuthenticator(now=clock)
    return auth, clock, auth.issue(kind, who, timedelta(minutes=10))


async def test_a_valid_token_authenticates_its_caller() -> None:
    auth, clock, token = issued()
    caller = await auth.authenticate(token)
    assert caller == Caller("user", "alice", clock.now + timedelta(minutes=10))
    assert await authenticate(auth, token, now=clock) == caller


async def test_service_tokens_authenticate_services() -> None:
    auth, clock, token = issued("service", "indexer")
    caller = await authenticate(auth, token, now=clock)
    assert (caller.kind, caller.identity) == ("service", "indexer")


async def test_tokens_are_opaque_and_unique() -> None:
    auth, _, token = issued()
    other = auth.issue("user", "alice", timedelta(minutes=10))
    assert token != other
    assert "alice" not in token
    assert len(token) >= 40


async def test_an_expired_token_is_refused() -> None:
    auth, clock, token = issued()
    clock.now += timedelta(minutes=10)  # exactly at expiry: expired
    with pytest.raises(AuthenticationFailed):
        await auth.authenticate(token)
    with pytest.raises(AuthenticationFailed):
        await authenticate(auth, token, now=clock)
    clock.now -= timedelta(seconds=1)
    assert (await auth.authenticate(token)).identity == "alice"


ATTACKS: list[Callable[[str], object]] = [
    lambda token: "",  # empty
    lambda token: "x" * 43,  # unknown token of the right shape
    lambda token: token[:-1] + ("A" if token[-1] != "A" else "B"),  # one character changed
    lambda token: ("A" if token[0] != "A" else "B") + token[1:],
    lambda token: token[:-1],  # truncated
    lambda token: token + "x",  # extended
    lambda token: token + ":bob",  # a claimed identity appended
    lambda token: "bob:" + token,
    lambda token: f"{token} user=bob",
    lambda token: " " + token,  # whitespace is never trimmed
    lambda token: token + "\n",
    lambda token: token.upper(),  # case is never folded
    lambda token: "\uff21" + token[1:],  # a fullwidth character
    lambda token: "x" * 5000,
    lambda token: None,
    lambda token: token.encode(),
    lambda token: "\ud800",
]


@pytest.mark.parametrize("attack", ATTACKS)
async def test_attack_credentials_are_refused_with_one_message(
    attack: Callable[[str], object],
) -> None:
    auth, clock, token = issued()
    auth.issue("user", "bob", timedelta(minutes=10))
    credentials: Any = attack(token)
    with pytest.raises(AuthenticationFailed) as info:
        await auth.authenticate(credentials)
    assert str(info.value) == "authentication failed"
    with pytest.raises(AuthenticationFailed) as info:
        await authenticate(auth, credentials, now=clock)
    assert str(info.value) == "authentication failed"


async def test_a_token_never_authenticates_another_caller() -> None:
    auth, clock, alice = issued()
    bob = auth.issue("user", "bob", timedelta(minutes=10))
    assert (await authenticate(auth, alice, now=clock)).identity == "alice"
    assert (await authenticate(auth, bob, now=clock)).identity == "bob"
    # A service token with the same identity string is a service, never the user.
    svc = auth.issue("service", "alice", timedelta(minutes=10))
    assert (await authenticate(auth, svc, now=clock)).kind == "service"


async def test_tokens_are_compared_in_constant_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every stored digest is compared with ``hmac.compare_digest``, with no early exit."""
    auth, _, token = issued()
    for who in ("bob", "carol", "dave"):
        auth.issue("user", who, timedelta(minutes=10))
    calls: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    assert (await auth.authenticate(token)).identity == "alice"
    assert len(calls) == 4  # all four tokens, although alice's was issued first
    calls.clear()
    with pytest.raises(AuthenticationFailed):
        await auth.authenticate(token[:-1] + ("A" if token[-1] != "A" else "B"))
    assert len(calls) == 4
    assert all(len(a) == len(b) == 32 for a, b in calls)  # digests, never the raw token


async def test_the_fake_stores_no_raw_token() -> None:
    auth, _, token = issued()
    assert token not in repr(vars(auth))
    assert token.encode() not in b"".join(vars(auth)["_tokens"].keys())


def test_issue_refuses_a_non_positive_ttl_and_invalid_callers() -> None:
    auth = FakeAuthenticator()
    with pytest.raises(ValueError, match="ttl"):
        auth.issue("user", "alice", timedelta(0))
    with pytest.raises(InvalidPrincipal):
        auth.issue("admin", "alice", timedelta(minutes=1))  # type: ignore[arg-type]
    with pytest.raises(InvalidPrincipal):
        auth.issue("service", "Indexer", timedelta(minutes=1))


class Returning:
    def __init__(self, result: object) -> None:
        self.result = result

    async def authenticate(self, credentials: str) -> Any:
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    "result",
    [
        None,
        "alice",
        ("user", "alice", NOW + timedelta(minutes=1)),
        Caller("user", "alice", NOW),  # expires now: expired
        Caller("user", "alice", NOW - timedelta(seconds=1)),
        RuntimeError("sentinel-77"),
        TimeoutError(),
    ],
)
async def test_the_guard_refuses_whatever_an_adapter_does_wrong(result: object) -> None:
    with pytest.raises(AuthenticationFailed) as info:
        await authenticate(Returning(result), "token", now=lambda: NOW)
    assert str(info.value) == "authentication failed"
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


async def test_the_guard_parses_an_altered_caller_again() -> None:
    caller = Caller("user", "alice", NOW + timedelta(minutes=1))
    object.__setattr__(caller, "identity", "alice bob")
    with pytest.raises(AuthenticationFailed):
        await authenticate(Returning(caller), "token", now=lambda: NOW)


async def test_the_guard_ends_a_stalled_authenticator() -> None:
    class Stalled:
        async def authenticate(self, credentials: str) -> Caller:
            await asyncio.Event().wait()
            raise AssertionError

    with pytest.raises(AuthenticationFailed):
        await authenticate(Stalled(), "token", timeout_seconds=0.02)


@pytest.mark.parametrize(
    "expires_at",
    [datetime(2026, 1, 1), "2026-01-01T00:00:00Z", None],
)
def test_a_caller_needs_an_aware_expiry(expires_at: Any) -> None:
    with pytest.raises(InvalidPrincipal):
        Caller("user", "alice", expires_at)


def test_reprs_hide_identities() -> None:
    assert "sentinel" not in repr(DirectoryIdentity("sentinel-9"))
    assert "sentinel" not in repr(Caller("user", "sentinel-9", NOW))


# --- amendment M02-9 5: late answers and oversized credentials are refused -----------------------

VALID_CALLER = Caller("user", "alice", datetime(2999, 1, 1, tzinfo=UTC))
VALID_PRINCIPALS = frozenset({P("fake:group/a")})


class SwallowsCancellation:
    """Catches the guard's cancellation and answers anyway, after the deadline."""

    def __init__(self) -> None:
        self.swallowed = False

    async def _late(self, answer: Any) -> Any:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            self.swallowed = True
        return answer

    async def principals_for(self, identity: DirectoryIdentity) -> frozenset[Principal]:
        return await self._late(VALID_PRINCIPALS)  # type: ignore[no-any-return]

    async def authenticate(self, credentials: str) -> Caller:
        return await self._late(VALID_CALLER)  # type: ignore[no-any-return]


async def test_a_late_mapping_is_refused_even_if_the_cancellation_is_swallowed() -> None:
    adapter = SwallowsCancellation()
    with pytest.raises(MappingUnavailable) as info:
        await map_principals(adapter, ALICE, timeout_seconds=0.01)
    assert adapter.swallowed
    assert str(info.value) == "the mapping provider is unavailable"
    assert info.value.__suppress_context__


async def test_a_late_caller_is_refused_even_if_the_cancellation_is_swallowed() -> None:
    adapter = SwallowsCancellation()
    with pytest.raises(AuthenticationFailed) as info:
        await authenticate(adapter, "token", timeout_seconds=0.01)
    assert adapter.swallowed
    assert str(info.value) == "authentication failed"
    assert info.value.__suppress_context__


@pytest.mark.parametrize(
    "late",
    [
        VALID_CALLER,
        AuthenticationFailed("authentication failed"),
        AuthenticationUndecided("authentication failed"),
        RuntimeError("sentinel-77"),
        None,
    ],
    ids=["a caller", "a refusal", "undecided", "an error", "nothing"],
)
async def test_every_late_answer_is_the_same_undecided_refusal(late: object) -> None:
    """The difference would tell whether the credentials are right (M12-103 decision 2)."""

    class Late:
        async def authenticate(self, credentials: str) -> Any:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.Event().wait()
            return await Returning(late).authenticate(credentials)

    with pytest.raises(AuthenticationFailed) as info:
        await authenticate(Late(), "token", timeout_seconds=0.01)
    assert type(info.value) is AuthenticationUndecided
    assert (str(info.value), chain(info.value)) == ("authentication failed", [info.value])


class _Closer(AuthenticationUndecided):
    """Not the exact class."""


class _Pretends(Exception):
    """Says that it is the class, and is not."""

    @property  # type: ignore[misc]
    def __class__(self) -> Any:
        return AuthenticationUndecided


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (AuthenticationUndecided("authentication failed"), AuthenticationUndecided),
        (AuthenticationUndecided("sentinel-77"), AuthenticationUndecided),
        (_Closer("sentinel-77"), AuthenticationFailed),
        (_Pretends("sentinel-77"), AuthenticationFailed),
        (AuthenticationFailed("sentinel-77"), AuthenticationFailed),
        (TimeoutError("sentinel-77"), AuthenticationFailed),
        (ExceptionGroup("sentinel-77", [AuthenticationUndecided("a")]), AuthenticationFailed),
    ],
    ids=["itself", "another text", "a subclass", "a liar", "a refusal", "a time-out", "a group"],
)
async def test_only_the_exact_undecided_class_is_let_through_and_made_anew(
    raised: Exception, expected: type[Exception]
) -> None:
    with pytest.raises(AuthenticationFailed) as info:
        await authenticate(Returning(raised), "token")
    assert type(info.value) is expected
    assert info.value is not raised
    assert (str(info.value), chain(info.value)) == ("authentication failed", [info.value])


class Prompt:
    """Answers after a short wait, well inside the deadline."""

    def __init__(self) -> None:
        self.calls: list[object] = []

    async def principals_for(self, identity: DirectoryIdentity) -> frozenset[Principal]:
        await asyncio.sleep(0.01)
        return VALID_PRINCIPALS

    async def authenticate(self, credentials: str) -> Caller:
        self.calls.append(credentials)
        await asyncio.sleep(0.01)
        return VALID_CALLER


async def test_an_answer_inside_the_deadline_is_accepted() -> None:
    assert await map_principals(Prompt(), ALICE, timeout_seconds=1.0) == VALID_PRINCIPALS
    assert await authenticate(Prompt(), "token", timeout_seconds=1.0) == VALID_CALLER


class StrSubclass(str):
    pass


@pytest.mark.parametrize(
    "credentials",
    [
        "x" * (MAX_CREDENTIAL_LENGTH + 1),
        "x" * (MAX_CREDENTIAL_LENGTH * 4),
        b"token",
        bytearray(b"token"),
        StrSubclass("token"),
        None,
        1234,
    ],
)
async def test_bad_credentials_are_refused_before_the_adapter_is_called(credentials: Any) -> None:
    adapter = Prompt()
    with pytest.raises(AuthenticationFailed) as info:
        await authenticate(adapter, credentials)
    assert adapter.calls == []
    assert str(info.value) == "authentication failed"


async def test_credentials_of_exactly_the_maximum_length_reach_the_adapter() -> None:
    adapter = Prompt()
    credentials = "x" * MAX_CREDENTIAL_LENGTH
    assert await authenticate(adapter, credentials) == VALID_CALLER
    assert adapter.calls == [credentials]


# --- security review N5: an adapter's error is neither the cause nor the context ---------------

LEAK = "LEAK-CANARY-credential-7d"


def chain(error: BaseException | None) -> list[BaseException]:
    found: list[BaseException] = []
    while error is not None and error not in found:
        found.append(error)
        error = error.__cause__ or error.__context__
    return found


class LeakingAdapter:
    async def principals_for(self, identity: DirectoryIdentity) -> frozenset[Principal]:
        raise RuntimeError(f"directory said no to {LEAK}")

    async def authenticate(self, credentials: str) -> Caller:
        raise ValueError(f"bad token {credentials}")


async def test_a_mapping_error_is_not_reachable_from_the_guards_error() -> None:
    with pytest.raises(MappingUnavailable) as info:
        await map_principals(LeakingAdapter(), ALICE)
    assert chain(info.value) == [info.value]
    assert info.value.__context__ is None
    assert all(LEAK not in str(e) and LEAK not in repr(e) for e in chain(info.value))


async def test_an_authentication_error_is_not_reachable_from_the_guards_error() -> None:
    with pytest.raises(AuthenticationFailed) as info:
        await authenticate(LeakingAdapter(), LEAK)
    assert chain(info.value) == [info.value]
    assert info.value.__context__ is None
    assert info.value.__suppress_context__
    assert all(LEAK not in str(e) and LEAK not in repr(e) for e in chain(info.value))


async def test_a_late_answer_leaves_no_context_either() -> None:
    with pytest.raises(AuthenticationFailed) as info:
        await authenticate(SwallowsCancellation(), "token", timeout_seconds=0.01)
    assert info.value.__context__ is None
