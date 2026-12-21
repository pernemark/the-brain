"""Errors of the embeddings port (``docs/work/M08-1.md`` 2). Every message is fixed text.

No message, ``repr`` or attribute here ever holds an input text, a prefix, a credential, the
endpoint, a response body, a reason phrase, a header or any exception's text.
"""

from __future__ import annotations

FAILURE_REASONS = (
    "unavailable",
    "timeout",
    "rate_limited",
    "unauthorised",
    "rejected",
    "invalid_response",
    "adapter_error",
)

_FAILURE_TEXT = {
    "unavailable": "the embeddings service is unavailable",
    "timeout": "the embeddings service did not answer in time",
    "rate_limited": "the embeddings service is rate limiting requests",
    "unauthorised": "the embeddings service refused the credential",
    "rejected": "the embeddings service rejected the request",
    "invalid_response": "the embeddings service returned an invalid response",
    "adapter_error": "the embeddings adapter failed",
}


class EmbeddingsError(Exception):
    """Base of every error of the embeddings port."""


class InvalidEmbeddingSpace(EmbeddingsError):
    """A model space is not valid. One fixed message for every reason."""


class EmbeddingInputError(EmbeddingsError):
    """The caller's input is refused, before any request. One fixed message for every reason."""


class EmbeddingsConfigError(EmbeddingsError):
    """The adapter could not be built from the settings. Fixed text, never a name or a value."""


class EmbeddingsFailed(EmbeddingsError):
    """An embedding call failed; ``reason`` is one of :data:`FAILURE_REASONS`."""

    def __init__(self, reason: str) -> None:
        # An adapter may carry any `reason`; the guard checks it against FAILURE_REASONS. The
        # message is the fixed text of a known reason and the adapter-error text otherwise.
        super().__init__(_FAILURE_TEXT.get(reason, _FAILURE_TEXT["adapter_error"]))
        self.reason = reason
