"""The served app ignores uvicorn's proxy headers (M12-10, Security review B1 on PR #176).

The app is loaded the way ``python -m brain.api`` serves it: ``uvicorn.Config`` with
``brain.api.__main__.server_options``, then ``load()``, which adds uvicorn's own middleware. With
``FORWARDED_ALLOW_IPS=*`` in the environment, a client that varies ``X-Forwarded-For`` on every
guess still meets the failure bucket of its own peer address. Synthetic data only.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import uvicorn

from brain.api import __main__ as entry
from brain.config import Settings
from tests.api.limit_support import RUN, TOO_MANY_BODY, limited
from tests.api.run_support import UNAUTHORIZED_BODY

pytestmark = pytest.mark.anyio

PEERS = [("127.0.0.1", 40000), ("198.51.100.7", 40000), ("2001:db8::7", 40000)]


def served(app: Any, settings: Settings) -> Any:
    config = uvicorn.Config(app, **entry.server_options(settings))
    config.load()
    return config.loaded_app


def test_the_entry_point_turns_uvicorns_proxy_headers_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    options = entry.server_options(Settings())
    assert options["proxy_headers"] is False
    assert options["forwarded_allow_ips"] == ""
    config = uvicorn.Config("brain.api.app:create_app", **options)
    assert config.proxy_headers is False


@pytest.mark.parametrize("peer", PEERS, ids=[p[0] for p in PEERS])
async def test_a_varying_forwarded_header_does_not_pick_the_key(
    db_url: str, monkeypatch: pytest.MonkeyPatch, peer: tuple[str, int]
) -> None:
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    settings = Settings()
    harness = limited(db_url, settings)
    app = served(harness.app, settings)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False, client=peer)
    statuses: list[int] = []
    bodies: set[bytes] = set()
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        for guess in range(30):
            response = await http.get(
                RUN,
                headers={
                    "Authorization": f"Bearer wrong-guess-{guess}",
                    "X-Forwarded-For": f"203.0.113.{guess + 1}",
                },
            )
            statuses.append(response.status_code)
            bodies.add(response.content)
    burst = settings.api_auth_failure_burst
    assert statuses == [401] * burst + [429] * (30 - burst)
    assert bodies == {UNAUTHORIZED_BODY, TOO_MANY_BODY}
    assert harness.authenticator.calls == burst
    assert len(harness.limiter) == 1
