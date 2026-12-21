"""The model space a vector belongs to (``docs/work/M08-1.md`` 1, D-b).

The operator declares the model name, a version, the dimension and the optional query and
document prefixes. Together they are the :class:`EmbeddingSpace`; its ``key`` is stored with
every vector so a vector can be traced to the model that made it (spec D6).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from brain.core import embeddings_policy as policy
from brain.core.embeddings_errors import InvalidEmbeddingSpace


@dataclass(frozen=True, slots=True, repr=False)
class EmbeddingSpace:
    model: str
    version: str
    dimension: int
    query_prefix: str = ""
    document_prefix: str = ""

    def __post_init__(self) -> None:
        if not (
            policy.model_ok(self.model)
            and policy.version_ok(self.version)
            and policy.dimension_ok(self.dimension)
            and policy.prefix_ok(self.query_prefix)
            and policy.prefix_ok(self.document_prefix)
        ):
            raise InvalidEmbeddingSpace("the embedding model space is not valid")

    @property
    def key(self) -> str:
        """``emb1-`` and 32 hex digits of the SHA-256 of the canonical JSON of the five fields."""
        canonical = json.dumps(
            {
                "model": self.model,
                "version": self.version,
                "dimension": self.dimension,
                "query_prefix": self.query_prefix,
                "document_prefix": self.document_prefix,
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return "emb1-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]

    def prefix_for(self, purpose: str) -> str:
        return self.query_prefix if purpose == "query" else self.document_prefix

    def __repr__(self) -> str:  # the prefixes are never shown
        return f"<EmbeddingSpace {self.key}>"
