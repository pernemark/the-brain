"""Settings and secret files.

Non-secret settings come from ``BRAIN_*`` environment variables. Secrets are read only from files
in ``BRAIN_SECRETS_DIR`` (AGENTS.md, "Secrets and data"); an environment variable never supplies a
secret, and no secret value is ever stored on :class:`Settings`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BeforeValidator, Field, SecretStr, field_validator, model_validator
from pydantic.functional_validators import PlainValidator
from pydantic_settings import BaseSettings, SettingsConfigDict

from brain import __version__
from brain.core import embeddings_endpoint, fetch_header_policy
from brain.core.embeddings_errors import InvalidEmbeddingSpace
from brain.core.embeddings_space import EmbeddingSpace
from brain.core.fetch_config import FetchAllow, Port, Seconds, no_bool_items, no_bool_number
from brain.core.secret_names_policy import is_secret_name
from brain.core.trusted_proxy_policy import Network, trusted_network

_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
_IPV4 = re.compile(r"[0-9]+(\.[0-9]+){3}")
_REGION = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
# A connector type is a principal-style name (`brain.core.connector_registry`).
_CONNECTOR_TYPE = re.compile(r"[a-z][a-z0-9-]{0,31}")
# Permission freshness window (spec D5): one day by default, at most 366 days, so the window
# arithmetic in `brain.permissions` can never overflow.
DEFAULT_PERMISSION_FRESHNESS_SECONDS = 86_400
MAX_PERMISSION_FRESHNESS_SECONDS = 366 * 86_400
DEFAULT_PERMISSION_CACHE_SECONDS = 60
MAX_PERMISSION_CACHE_SECONDS = 3_600

# The size an item may have before the engine does not store it: 50 MiB by default, at most 4 GiB.
DEFAULT_MAX_ITEM_BYTES = 50 * 1024 * 1024
MAX_MAX_ITEM_BYTES = 4 * 1024 * 1024 * 1024

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
Count = Annotated[int, BeforeValidator(no_bool_number)]


def _no_bool(value: object) -> object:
    # A JSON `true` would otherwise read as 1 second: refuse it rather than guess.
    if isinstance(value, bool):
        raise ValueError("a permission window is a whole number of seconds")
    return value


FreshnessSeconds = Annotated[
    int, BeforeValidator(_no_bool), Field(ge=0, le=MAX_PERMISSION_FRESHNESS_SECONDS)
]


class MissingSecret(Exception):
    """A secret file is absent or unusable. The message names the file, never a value."""


class Settings(BaseSettings):
    """Non-secret service settings. Reads the environment only, never a ``.env`` file."""

    # `hide_input_in_errors`: a rejected value (an endpoint with a password in it, say) is never
    # repeated in the validation error text.
    # `env_nested_delimiter`: `BRAIN_PERMISSION_FRESHNESS__<type>` sets one connector type's window.
    model_config = SettingsConfigDict(
        env_prefix="BRAIN_",
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,
        env_nested_delimiter="__",
    )

    http_host: str = Field(default="127.0.0.1", min_length=1)
    http_port: int = Field(default=8000, ge=1, le=65535)
    log_level: LogLevel = "INFO"
    secrets_dir: Path = Path("/run/secrets")

    # The API (M12-10, `brain.api.rate_limiter`): per-process limits checked before authentication,
    # the proxies whose X-Forwarded-For is read, and the bound on how long a run holds its snapshot.
    api_rate_limit_per_second: Seconds = Field(default=20.0, gt=0, le=10_000)
    api_rate_limit_burst: Count = Field(default=40, ge=1, le=100_000)
    api_auth_failure_per_second: Seconds = Field(default=0.2, gt=0, le=100)
    api_auth_failure_burst: Count = Field(default=10, ge=1, le=10_000)
    api_rate_limit_clients: Count = Field(default=10_000, ge=100, le=1_000_000)
    api_trusted_proxies: list[Annotated[Network, PlainValidator(trusted_network)]] = Field(
        default_factory=list, max_length=64
    )
    api_run_timeout_seconds: Seconds = Field(default=10.0, ge=1, le=300)

    # The operator app (M12-1, `brain.operations`): its own listener, the service identities that
    # are operators (names checked when the app is built), the scrape's bound, window and cache.
    operator_http_host: str = Field(default="127.0.0.1", min_length=1)
    operator_http_port: Count = Field(default=8081, ge=1, le=65535)
    operator_identities: list[str] = Field(default_factory=list, max_length=32)
    operator_timeout_seconds: Count = Field(default=10, ge=1, le=120)
    operator_run_window_seconds: Count = Field(default=86_400, ge=3_600, le=2_592_000)
    operator_metrics_cache_seconds: Count = Field(default=15, ge=0, le=300)

    # PostgreSQL (ADR 0001). The password is the secret file `database_password`, never a setting.
    database_host: str = Field(default="127.0.0.1", min_length=1)
    database_port: int = Field(default=5432, ge=1, le=65535)
    database_name: str = Field(default="brain", min_length=1)
    database_user: str = Field(default="brain", min_length=1)
    database_connect_timeout: float = Field(default=3.0, gt=0, le=60)
    database_pool_min: int = Field(default=1, ge=0, le=100)
    database_pool_max: int = Field(default=10, ge=1, le=100)
    migrations_dir: Path = Path("migrations")

    # Content store (ADR 0001, S3 API). The credentials are the secret files
    # `content_store_access_key` and `content_store_secret_key`, never settings.
    content_store_endpoint: str = "http://127.0.0.1:8333"
    content_store_bucket: str = "brain-content"
    content_store_region: str = "us-east-1"

    # Permission freshness (spec D5, M03-2): evidence older than its connector type's window is
    # stale, so the item is invisible. `permission_freshness` holds the per-type overrides
    # (`BRAIN_PERMISSION_FRESHNESS__<type>`); every other type gets the default. 0 means always
    # stale. An invalid or negative value fails here, at start-up.
    permission_freshness_seconds: FreshnessSeconds = DEFAULT_PERMISSION_FRESHNESS_SECONDS
    permission_freshness: dict[str, FreshnessSeconds] = Field(default_factory=dict)
    # How long `brain.permissions.decision_cache` keeps a decision, at most (0 disables it).
    permission_cache_seconds: Annotated[int, BeforeValidator(_no_bool)] = Field(
        default=DEFAULT_PERMISSION_CACHE_SECONDS, ge=0, le=MAX_PERMISSION_CACHE_SECONDS
    )

    # The sync engine (M02-5). The scheduler checks for due sources every
    # `scheduler_tick_seconds`; a change batch is processed in one transaction and may hold at
    # most `sync_batch_size` changes; an item over `max_item_bytes` is not stored (recorded
    # `skipped`, reason `max_item_bytes`). `worker_concurrency` is the number of sync and reconcile
    # handlers that run at once: each needs two pool connections, so it is at most
    # `database_pool_max // 2` (the worker refuses to start otherwise).
    scheduler_tick_seconds: float = Field(default=15.0, ge=1, le=3600)
    sync_batch_size: int = Field(default=1000, ge=1, le=100_000)
    max_item_bytes: int = Field(default=DEFAULT_MAX_ITEM_BYTES, ge=1, le=MAX_MAX_ITEM_BYTES)
    worker_concurrency: int = Field(default=1, ge=1, le=50)

    # The fetch layer (M04-1, `brain.core.fetch_settings`): the operator allow-list for internal
    # hosts, the ports reachable without it, time-outs, the redirect limit, extra trusted CA
    # certificates (PEM, never a secret) and the User-Agent.
    fetch_allow: list[FetchAllow] = Field(default_factory=list)
    fetch_ports: Annotated[list[Port], BeforeValidator(no_bool_items)] = Field(
        default_factory=lambda: [80, 443], min_length=1
    )
    fetch_connect_timeout_seconds: Seconds = Field(default=10.0, gt=0, le=60)
    fetch_read_timeout_seconds: Seconds = Field(default=30.0, gt=0, le=300)
    fetch_total_timeout_seconds: Seconds = Field(default=120.0, gt=0, le=900)
    fetch_dns_timeout_seconds: Seconds = Field(default=5.0, gt=0, le=30)
    fetch_max_redirects: Annotated[int, BeforeValidator(no_bool_number)] = Field(
        default=5, ge=0, le=10
    )
    fetch_ca_file: Path | None = None
    fetch_user_agent: str = Field(default=f"brain/{__version__}", min_length=1, max_length=200)

    # Embeddings (M08-1, spec D7): one operator-configured HTTP service. No default names a model,
    # a vendor or a host. The credential is the secret file named by `embeddings_credential_ref`.
    # Fields that may hold text of the deployment are left out of `repr`.
    embeddings_endpoint: str | None = Field(default=None, repr=False)
    embeddings_model: str | None = None
    embeddings_model_version: str | None = None
    embeddings_dimension: Annotated[int | None, BeforeValidator(no_bool_number)] = None
    embeddings_query_prefix: str = Field(default="", repr=False)
    embeddings_document_prefix: str = Field(default="", repr=False)
    embeddings_batch_size: Annotated[int, BeforeValidator(no_bool_number)] = Field(
        default=32, ge=1, le=256
    )
    embeddings_max_text_chars: Annotated[int, BeforeValidator(no_bool_number)] = Field(
        default=8192, ge=1, le=100_000
    )
    embeddings_timeout_seconds: Seconds = Field(default=30.0, gt=0, le=300)
    embeddings_max_attempts: Annotated[int, BeforeValidator(no_bool_number)] = Field(
        default=3, ge=1, le=5
    )
    embeddings_credential_ref: str | None = Field(default=None, repr=False)

    @field_validator("embeddings_endpoint")
    @classmethod
    def _embeddings_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not embeddings_endpoint.endpoint_ok(value):
            raise ValueError("embeddings_endpoint is not a valid http or https base URL")
        return value.rstrip("/") if urlsplit(value).path == "/" else value

    @field_validator("embeddings_credential_ref")
    @classmethod
    def _embeddings_credential_ref(cls, value: str | None) -> str | None:
        if value is not None and not is_secret_name(value):
            raise ValueError("embeddings_credential_ref is not a valid secret name")
        return value

    @model_validator(mode="after")
    def _embeddings_space(self) -> Settings:
        named = (self.embeddings_model, self.embeddings_model_version, self.embeddings_dimension)
        if any(item is None for item in named):
            if self.embeddings_endpoint is not None:
                raise ValueError("an embeddings endpoint needs a model, a version and a dimension")
            return self
        try:
            EmbeddingSpace(
                self.embeddings_model or "",
                self.embeddings_model_version or "",
                self.embeddings_dimension or 0,
                self.embeddings_query_prefix,
                self.embeddings_document_prefix,
            )
        except InvalidEmbeddingSpace:
            raise ValueError("the embeddings model settings are not valid") from None
        return self

    @field_validator("fetch_user_agent")
    @classmethod
    def _user_agent(cls, value: str) -> str:
        if not fetch_header_policy.value_ok(value):
            raise ValueError("fetch_user_agent must be visible ASCII, spaces or tabs")
        return value

    @model_validator(mode="after")
    def _cross_field_bounds(self) -> Settings:
        if self.database_pool_min > self.database_pool_max:
            raise ValueError("database_pool_min must not exceed database_pool_max")
        if self.operator_http_port == self.http_port:
            raise ValueError("operator_http_port must differ from http_port")
        return self

    @field_validator("content_store_endpoint")
    @classmethod
    def _endpoint(cls, value: str) -> str:
        try:
            parts = urlsplit(value)
            port = parts.port
        except ValueError:
            raise ValueError("content_store_endpoint is not a valid URL") from None
        del port
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("content_store_endpoint must be an http or https URL with a host")
        if parts.username is not None or parts.password is not None:
            raise ValueError("content_store_endpoint must not contain credentials")
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError("content_store_endpoint must be a base URL without path or query")
        return value.rstrip("/")

    @field_validator("content_store_bucket")
    @classmethod
    def _bucket(cls, value: str) -> str:
        if _BUCKET.fullmatch(value) is None or ".." in value or _IPV4.fullmatch(value):
            raise ValueError("content_store_bucket is not a valid bucket name")
        return value

    @field_validator("content_store_region")
    @classmethod
    def _region(cls, value: str) -> str:
        if _REGION.fullmatch(value) is None:
            raise ValueError("content_store_region is not a valid region name")
        return value

    @field_validator("permission_freshness")
    @classmethod
    def _freshness_types(cls, value: dict[str, int]) -> dict[str, int]:
        # Environment names are read case-insensitively, so keys arrive in lower case.
        if any(_CONNECTOR_TYPE.fullmatch(key) is None for key in value):
            raise ValueError("a permission freshness override names an invalid connector type")
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value


def _validate_secret_name(name: str) -> None:
    if not name or name == "." or ".." in name or "\x00" in name or "/" in name or "\\" in name:
        raise ValueError("invalid secret name")


def read_secret(name: str, settings: Settings | None = None) -> SecretStr:
    """Return the secret stored in ``<secrets_dir>/<name>``.

    One trailing newline is removed. Raises ``ValueError`` for a name containing ``/``, ``\\``,
    ``..`` or NUL, and :class:`MissingSecret` (naming the file only) when the file is missing,
    unreadable, not UTF-8 or empty.
    """
    _validate_secret_name(name)
    secrets_dir = (settings or Settings()).secrets_dir
    path = secrets_dir / name
    try:
        raw = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        # `from None`: decode errors would otherwise carry the offending bytes.
        raise MissingSecret(f"secret file missing or unreadable: {path}") from None
    value = raw.removesuffix("\n")
    if not value:
        raise MissingSecret(f"secret file is empty: {path}")
    return SecretStr(value)
