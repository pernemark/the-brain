"""The operator's fetch settings that need more than a field type (``docs/work/M04-1.md`` 5, 11).

``brain.config.Settings`` holds them; this module checks one ``BRAIN_FETCH_ALLOW`` entry at
start-up. A rejected entry fails the service; the error names the setting, the entry's position
and the key, never a value (``hide_input_in_errors``).
"""

from __future__ import annotations

from ipaddress import ip_network
from pathlib import Path
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

from brain import __version__
from brain.core import address_policy, fetch_header_policy, fetch_policy
from brain.core.connector_errors import FetchRefused


def no_bool_number(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("a number is expected, not a boolean")
    return value


Port = Annotated[int, BeforeValidator(no_bool_number), Field(ge=1, le=65535)]


Seconds = Annotated[float, BeforeValidator(no_bool_number)]


class FetchAllow(BaseModel):
    """One ``BRAIN_FETCH_ALLOW`` entry (``docs/work/M04-1.md`` 5): the sources it is for, one host
    (criterion 3 form, no wildcard), the ports and the networks it opens for that host, and
    whether a credential may go over plain ``http`` to it. Errors name the key, never a value."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True, strict=True)

    sources: list[UUID] = Field(min_length=1)
    host: str
    ports: list[Port] = Field(min_length=1)
    networks: list[str] = Field(min_length=1)
    plain_http_credentials: bool = False

    @field_validator("sources", mode="before")
    @classmethod
    def _sources(cls, value: object) -> object:
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError("sources must be a list of source UUIDs")
        try:
            return [UUID(item) for item in value]
        except ValueError:
            raise ValueError("a source is not a UUID") from None

    @field_validator("ports", mode="before")
    @classmethod
    def _ports(cls, value: object) -> object:
        return no_bool_items(value)

    @field_validator("host")
    @classmethod
    def _host(cls, value: str) -> str:
        try:
            host = fetch_policy.normal_host(value)
        except FetchRefused:
            host = None
        if host is None:
            raise ValueError("host must be a DNS name or an IP literal")
        return host

    @field_validator("networks")
    @classmethod
    def _networks(cls, value: list[str]) -> list[str]:
        for item in value:
            try:
                network = ip_network(item, strict=True)
            except ValueError:
                network = None
            if network is None:
                raise ValueError("a network is not a CIDR network")
            if address_policy.network_has_forbidden(network):
                raise ValueError("a network holds a forbidden address")
        return value


def no_bool_items(value: object) -> object:
    if isinstance(value, list) and any(isinstance(item, bool) for item in value):
        raise ValueError("a port is a number, not a boolean")
    return value


class FetchFields(BaseModel):
    """The fetch layer's settings (M04-1, ``brain.core.fetch_settings``), declared here and
    inherited by ``brain.config.Settings`` (whose configuration applies): the operator allow-list
    for internal hosts, the ports reachable without it, time-outs, the redirect limit, extra
    trusted CA certificates (PEM, never a secret) and the User-Agent."""

    fetch_allow: list[FetchAllow] = Field(default_factory=list)
    fetch_ports: list[Port] = Field(default_factory=lambda: [80, 443], min_length=1)
    fetch_connect_timeout_seconds: Seconds = Field(default=10.0, gt=0, le=60)
    fetch_read_timeout_seconds: Seconds = Field(default=30.0, gt=0, le=300)
    fetch_total_timeout_seconds: Seconds = Field(default=120.0, gt=0, le=900)
    fetch_dns_timeout_seconds: Seconds = Field(default=5.0, gt=0, le=30)
    fetch_max_redirects: Annotated[int, BeforeValidator(no_bool_number)] = Field(
        default=5, ge=0, le=10
    )
    fetch_ca_file: Path | None = None
    fetch_user_agent: str = Field(default=f"brain/{__version__}", min_length=1, max_length=200)

    @field_validator("fetch_user_agent")
    @classmethod
    def _user_agent(cls, value: str) -> str:
        if not fetch_header_policy.value_ok(value):
            raise ValueError("fetch_user_agent must be visible ASCII, spaces or tabs")
        return value

    @field_validator("fetch_ports", mode="before")
    @classmethod
    def _ports_no_bool(cls, value: object) -> object:
        return no_bool_items(value)
