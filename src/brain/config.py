"""Settings and secret files.

Non-secret settings come from ``BRAIN_*`` environment variables. Secrets are read only from files
in ``BRAIN_SECRETS_DIR`` (AGENTS.md, "Secrets and data"); an environment variable never supplies a
secret, and no secret value is ever stored on :class:`Settings`.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BeforeValidator, Field, SecretStr, field_validator, model_validator
from pydantic.functional_validators import PlainValidator
from pydantic_settings import BaseSettings, SettingsConfigDict

from brain.core.embeddings_config import EmbeddingsFields
from brain.core.embeddings_endpoint import endpoint_ok
from brain.core.fetch_config import FetchFields, Seconds, no_bool_number
from brain.core.git_mirror_config import GitMirrorFields
from brain.core.local_roots_config import LocalRootFields
from brain.core.search_config import SearchFields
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


class Settings(
    BaseSettings, FetchFields, EmbeddingsFields, LocalRootFields, SearchFields, GitMirrorFields
):
    """Non-secret service settings. Reads the environment only, never a ``.env`` file.

    The fetch layer's ``fetch_*`` fields are declared in :class:`FetchFields`, the embeddings
    service's ``embeddings_*`` fields in :class:`EmbeddingsFields`, the operator's ``local_roots``
    (``BRAIN_LOCAL_ROOTS``) in :class:`LocalRootFields`, and the Git mirror store's ``git_*`` fields
    in :class:`GitMirrorFields`."""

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
    # Where the console stores the credentials the operator enters and the worker reads them
    # (M13-2, `brain.core.source_secrets`): absolute, apart from `secrets_dir`, never created by
    # the platform. Unset: no entered credential can be stored or read.
    source_secrets_dir: Path | None = Field(default=None, repr=False)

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
    # Searches that hold a pooled connection at once in one process (M10-13): see `searches_max`.
    api_searches_max: Count | None = Field(default=None, ge=1)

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

    # The sync engine (M02-5). The scheduler checks for due sources every `scheduler_tick_seconds`;
    # a change batch is processed in one transaction and holds at most `sync_batch_size` changes;
    # an item over `max_item_bytes` is not stored (`skipped`, reason `max_item_bytes`).
    # `worker_concurrency` is the number of handlers of every kind that run at once; the worker has
    # one more, for syncs only (M12-51). Each needs two pool connections, so the worker starts only
    # if `worker_concurrency + 1` is at most `database_pool_max // 2` (so a pool of 4 or more).
    scheduler_tick_seconds: float = Field(default=15.0, ge=1, le=3600)
    sync_batch_size: int = Field(default=1000, ge=1, le=100_000)
    max_item_bytes: int = Field(default=DEFAULT_MAX_ITEM_BYTES, ge=1, le=MAX_MAX_ITEM_BYTES)
    worker_concurrency: int = Field(default=1, ge=1, le=50)

    # Queue maintenance (M12-9, `brain.core.maintenance`): whole seconds, no bool. Finished jobs
    # are deleted after their retention window (one day to 3650); a running run whose job lost its
    # lease is swept after the grace; the loop ticks every `maintenance_interval_seconds`.
    job_retention_succeeded_seconds: Count = Field(default=604_800, ge=86_400, le=315_360_000)
    job_retention_dead_seconds: Count = Field(default=2_592_000, ge=86_400, le=315_360_000)
    sync_run_stale_grace_seconds: Count = Field(default=300, ge=0, le=86_400)
    maintenance_interval_seconds: Seconds = Field(default=300.0, ge=10, le=86_400)
    # The purge's window (M12-6, one day to 3650). Unset: no policy, so nothing is ever purged.
    purge_retention_seconds: Count | None = Field(default=None, ge=86_400, le=315_360_000)

    # The Apache Tika server of the extraction fallback (M07-4, `BRAIN_TIKA_ENDPOINT`): a base URL
    # without credentials, query or fragment. Unset: there is no Tika adapter.
    tika_endpoint: str | None = Field(default=None, repr=False)

    # Code search (M08-5): the base URL of the Zoekt web server (internal network only: it has no
    # authentication) and the spool directory of its indexer, which only the worker has. Unset: no
    # code is indexed, and a code search has no result.
    zoekt_url: str | None = Field(default=None, repr=False)
    zoekt_spool_dir: Path | None = None

    @field_validator("zoekt_url")
    @classmethod
    def _zoekt_url(cls, value: str | None) -> str | None:
        if value is not None and not endpoint_ok(value):
            raise ValueError("zoekt_url must be an http or https base URL without credentials")
        return value

    @field_validator("zoekt_spool_dir")
    @classmethod
    def _zoekt_spool_dir(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("zoekt_spool_dir must be an absolute path")
        return value

    @field_validator("tika_endpoint")
    @classmethod
    def _tika_endpoint(cls, value: str | None) -> str | None:
        if value is not None and not endpoint_ok(value):
            raise ValueError("tika_endpoint must be an http or https base URL without credentials")
        return value

    @field_validator("source_secrets_dir")
    @classmethod
    def _source_secrets_absolute(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("source_secrets_dir must be an absolute path")
        return value

    @model_validator(mode="after")
    def _source_secrets_apart(self) -> Settings:
        """On the normalised paths; ``brain.core.source_secret_dir`` checks the resolved ones."""
        if self.source_secrets_dir is not None:
            own, other = _normalised(self.source_secrets_dir), _normalised(self.secrets_dir)
            if own.is_relative_to(other) or other.is_relative_to(own):
                raise ValueError("source_secrets_dir and secrets_dir must be apart")
        return self

    @model_validator(mode="after")
    def _cross_field_bounds(self) -> Settings:
        if self.database_pool_min > self.database_pool_max:
            raise ValueError("database_pool_min must not exceed database_pool_max")
        if self.operator_http_port == self.http_port:
            raise ValueError("operator_http_port must differ from http_port")
        if (self.api_searches_max or 1) > max(1, self.database_pool_max - 1):
            raise ValueError("api_searches_max must leave one pool connection free")
        return self

    @property
    def searches_max(self) -> int:
        """``api_searches_max``, or half of the pool (at least 1)."""
        return self.api_searches_max or max(1, self.database_pool_max // 2)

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


def _normalised(path: Path) -> Path:
    # Without `..`, and with one leading slash: POSIX lets `//x` differ from `/x`, Linux does not.
    return Path("/" + os.path.abspath(path).lstrip("/"))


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
