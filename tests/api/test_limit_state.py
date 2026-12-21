"""No state leaks between callers through the limiter or the metrics (M12-10 criterion 9).

Three callers send 50 shuffled requests at once, each with canary tokens, identities and
``X-Brain-Sources`` values. Each gets exactly its planned answer, and no canary is anywhere in the
limiter, the metrics or the app's state (the test's own fakes aside). Real PostgreSQL; synthetic
data only.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any

import pytest

from brain.api.run_reads import RunSnapshot
from brain.config import Settings
from brain.testing.fake_identity import FakeMappingProvider
from tests.api.limit_support import READ, RUN, deep_strings, limited
from tests.api.run_support import (
    INVALID_SOURCES_BODY,
    TEAM_A,
    UNAUTHORIZED_BODY,
    AConn,
    ids,
    new_service,
    new_source,
)

pytestmark = pytest.mark.anyio

SERVICE = "svc-leak-canary-a"
USER = "user-leak-canary-b"
BAD_TOKEN = "LEAK-CANARY-C-token"
BAD_SOURCES = "LEAK-CANARY-sources"
CLIENTS = {"a": "198.51.100.10", "b": "198.51.100.20", "c": "203.0.113.30"}


async def answer(run: RunSnapshot) -> dict[str, Any]:
    return {"kind": run.context.subject.kind, "sources": len(run.context.scope.sources)}


async def test_callers_get_their_own_answers_and_leave_no_trace(db_url: str, aconn: AConn) -> None:
    mine = await new_source(aconn)
    await new_source(aconn)
    await new_service(aconn, SERVICE, [mine])
    settings = Settings(api_auth_failure_burst=1000, api_auth_failure_per_second=100)
    harness = limited(db_url, settings)
    harness.read = answer
    mapping = FakeMappingProvider(members={USER: ["team-a"]}, groups={"team-a": [TEAM_A]})
    harness.configure(mapping_provider=mapping)
    service = harness.service_token(SERVICE)
    user = harness.user_token(USER)
    plan: list[tuple[str, str, str | None, list[tuple[str, str]], tuple[int, Any]]] = []
    for _ in range(9):
        plan.append(("a", READ, service, [], (200, {"kind": "service", "sources": 1})))
        plan.append(
            ("a", RUN, service, [("X-Brain-Sources", ids(mine))], (200, {"kind": "service"}))
        )
        plan.append(("a", READ, service, [("X-Brain-Sources", BAD_SOURCES)], (400, None)))
        plan.append(("b", RUN, user, [], (200, {"kind": "user"})))
        plan.append(("c", READ, BAD_TOKEN, [("X-Brain-Sources", BAD_SOURCES)], (401, None)))
    plan = plan[:45] + [("b", READ, user, [], (200, {"kind": "user", "sources": 2}))] * 5
    random.Random(910).shuffle(plan)
    assert len(plan) == 50

    async def send(entry: tuple[str, str, str | None, list[tuple[str, str]], Any]) -> Any:
        who, path, token, headers, _ = entry
        return await harness.get(path, token, headers=headers, client=(CLIENTS[who], 40000))

    responses = await asyncio.gather(*(send(entry) for entry in plan))
    for (who, path, _token, _headers, (status, body)), response in zip(
        plan, responses, strict=True
    ):
        assert response.status_code == status, (who, path)
        if status == 400:
            assert response.content == INVALID_SOURCES_BODY
        elif status == 401:
            assert response.content == UNAUTHORIZED_BODY
        else:
            assert response.json() == body
    assert harness.connections.open == 0

    config = harness.config
    fakes = {id(config.authenticator), id(config.mapping_provider), id(config.connections)}
    state = {
        key: value
        for key, value in vars(harness.app.state)["_state"].items()
        if key != "run_identity"
    }
    kept = [
        *deep_strings(harness.limiter),
        *deep_strings(harness.metrics),
        *deep_strings(state),
        *deep_strings({k: v for k, v in vars(config).items() if id(v) not in fakes}),
    ]
    canaries = (SERVICE, USER, BAD_TOKEN, BAD_SOURCES, service, user, str(mine), "CANARY", "canary")
    for canary in canaries:
        assert not [text for text in kept if canary in text], canary
    # The walk reaches a canary where one is kept: the fake authenticator holds identities.
    assert any(SERVICE in text for text in deep_strings(config.authenticator))
    assert len(harness.limiter) == 3  # one entry per client key, nothing else
