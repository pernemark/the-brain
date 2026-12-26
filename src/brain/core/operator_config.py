"""The settings of the operator app (M12-1, ``brain.operations``), declared here, inherited by
``brain.config.Settings``: its own listener, the service identities that are operators (their names
are checked when the app is built), and the bound, the window and the cache of a scrape.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field

from brain.core.fetch_config import no_bool_number

Count = Annotated[int, BeforeValidator(no_bool_number)]


class OperatorFields(BaseModel):
    """The ``BRAIN_OPERATOR_*`` settings. That the ports differ is checked by ``Settings``, which
    knows them all."""

    operator_http_host: str = Field(default="127.0.0.1", min_length=1)
    operator_http_port: Count = Field(default=8081, ge=1, le=65535)
    # The operator MCP server's own port, on the same host (M13-36). Unset: there is none.
    operator_mcp_http_port: Count | None = Field(default=None, ge=1, le=65535)
    operator_identities: list[str] = Field(default_factory=list, max_length=32)
    operator_timeout_seconds: Count = Field(default=10, ge=1, le=120)
    operator_run_window_seconds: Count = Field(default=86_400, ge=3_600, le=2_592_000)
    operator_metrics_cache_seconds: Count = Field(default=15, ge=0, le=300)
