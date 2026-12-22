"""The embeddings settings (M08-1, spec D7), declared here, inherited by ``brain.config.Settings``.

One operator-configured HTTP service. No default names a model, a vendor or a host. The credential
is the secret file named by ``embeddings_credential_ref``. Fields that may hold text of the
deployment are left out of ``repr``. ``Settings``' configuration applies (``hide_input_in_errors``:
a rejected value is never repeated in the error text).
"""

from __future__ import annotations

from typing import Annotated, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, BeforeValidator, Field, field_validator, model_validator

from brain.core import embeddings_endpoint
from brain.core.embeddings_errors import InvalidEmbeddingSpace
from brain.core.embeddings_space import EmbeddingSpace
from brain.core.fetch_config import Seconds, no_bool_number
from brain.core.secret_names_policy import is_secret_name


class EmbeddingsFields(BaseModel):
    """The embeddings service's settings and their checks."""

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
    def _embeddings_space(self) -> Self:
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
