"""The MCP server works as ``brain_api`` (M12-37 criterion 4): its three tools and ``/readyz``, with
the read API's app inside it on a pool of a login user that is a member of that role alone. The
server refuses nothing, and the role needs no right that it has not. Real services, synthetic
data."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from brain.operations import database_roles
from tests.api.run_support import CountingAuthenticator
from tests.mcp.support import Mcp, mcp_over
from tests.operations.database_role_support import granted_database, role_set
from tests.operations.role_work import Place, api_world, denials

pytestmark = pytest.mark.anyio


async def _told(server: Mcp, token: str, tool: str, **arguments: Any) -> dict[str, Any]:
    told = await server.call(tool, arguments, [("Authorization", f"Bearer {token}")])
    assert not told.error, told.text
    found: dict[str, Any] = json.loads(told.text)
    return found


async def test_the_tools_of_the_mcp_server_work_as_brain_api(tmp_path: Path) -> None:
    with role_set() as roles, granted_database(roles) as url:
        with denials() as refused:
            async with api_world(Place(roles, url, tmp_path)) as made:
                fake = made.reads.fake
                async with mcp_over(made.app, fake, CountingAuthenticator(fake)) as server:
                    async with server.http() as http:
                        ready = await http.get("/readyz")
                    assert (ready.status_code, ready.json()["status"]) == (200, "ok"), ready.text
                    for kind, who in (("user", "alice"), ("service", made.robot)):
                        token = made.reads.token(kind, who)
                        found = await _told(server, token, "search", query="needle")
                        assert {each["asset"] for each in found["results"]} == made.found
                        around = await _told(
                            server, token, "related", asset=str(made.root), depth=2
                        )
                        assert len(around["edges"]) == 2
                        for asset, (status, content) in made.texts.items():
                            read = await _told(server, token, "read", asset=str(asset))
                            assert read["status"] == status
                            assert read["results"][0]["content"] == content
                    assert server.asked  # the calls went through the app inside, not past it
        assert refused == []
        assert database_roles.execute("check", roles.prefix, conninfo=url) == []
