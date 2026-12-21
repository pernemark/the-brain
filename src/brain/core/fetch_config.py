"""The operator's fetch settings that need more than a field type (``docs/work/M04-1.md`` 5, 11).

``brain.config.Settings`` holds them; this module checks one ``BRAIN_FETCH_ALLOW`` entry at
start-up. A rejected entry fails the service; the error names the setting, the entry's position
and the key, never a value (``hide_input_in_errors``).
"""

from __future__ import annotations

from ipaddress import ip_network
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

from brain.core import address_policy, fetch_policy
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
