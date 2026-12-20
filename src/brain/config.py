"""Settings and secret files.

Non-secret settings come from ``BRAIN_*`` environment variables. Secrets are read only from files
in ``BRAIN_SECRETS_DIR`` (AGENTS.md, "Secrets and data"); an environment variable never supplies a
secret, and no secret value is ever stored on :class:`Settings`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class MissingSecret(Exception):
    """A secret file is absent or unusable. The message names the file, never a value."""


class Settings(BaseSettings):
    """Non-secret service settings. Reads the environment only, never a ``.env`` file."""

    model_config = SettingsConfigDict(env_prefix="BRAIN_", extra="ignore", frozen=True)

    http_host: str = Field(default="127.0.0.1", min_length=1)
    http_port: int = Field(default=8000, ge=1, le=65535)
    log_level: LogLevel = "INFO"
    secrets_dir: Path = Path("/run/secrets")

    # PostgreSQL (ADR 0001). The password is the secret file `database_password`, never a setting.
    database_host: str = Field(default="127.0.0.1", min_length=1)
    database_port: int = Field(default=5432, ge=1, le=65535)
    database_name: str = Field(default="brain", min_length=1)
    database_user: str = Field(default="brain", min_length=1)
    database_connect_timeout: float = Field(default=3.0, gt=0, le=60)
    database_pool_min: int = Field(default=1, ge=0, le=100)
    database_pool_max: int = Field(default=10, ge=1, le=100)
    migrations_dir: Path = Path("migrations")

    @model_validator(mode="after")
    def _pool_bounds(self) -> Settings:
        if self.database_pool_min > self.database_pool_max:
            raise ValueError("database_pool_min must not exceed database_pool_max")
        return self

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
