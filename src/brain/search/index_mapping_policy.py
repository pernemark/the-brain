"""The mapping of the document index and its name (``docs/work/M08-3.md`` 3, 4). Pure: no I/O.

The five permission fields carry no ``null_value`` and no ``copy_to``, and no field copies into
them (``docs/work/M08-2.md`` rule 5). ``_source`` keeps every field, the vector included: a partial
update is rebuilt from it. A change to the mapping bumps :data:`MAPPING_VERSION`.
"""

from __future__ import annotations

import re
from typing import Any, Final

from brain.core.embeddings import EmbeddingSpace
from brain.permissions import index_terms_policy as terms

MAPPING_VERSION: Final = 1
KEYWORD_TAG: Final = "kw"
_EXACT: Final = "brain_exact"
_GENERATION: Final = "-g[0-9]{14}[0-9a-f]{6}"


def index_name(alias: str, space: EmbeddingSpace | None) -> str:
    """The physical index: ``<alias>-m<version>-<space key or kw>``."""
    tag = KEYWORD_TAG if space is None else space.key
    return f"{alias}-m{MAPPING_VERSION}-{tag}"


def is_current_index(alias: str, space_key: str | None, name: str) -> bool:
    """Whether ``name`` is a generation of the index of ``alias`` with this mapping version and
    space (``docs/work/M08-9.md`` 1): ``<alias>-m<version>-<space key or kw>-g<stamp><token>``."""
    tag = KEYWORD_TAG if space_key is None else space_key
    base = re.escape(f"{alias}-m{MAPPING_VERSION}-{tag}")
    return re.fullmatch(base + _GENERATION, name) is not None


def index_meta(space: EmbeddingSpace | None) -> dict[str, Any]:
    return {
        "mapping_version": MAPPING_VERSION,
        "space_key": None if space is None else space.key,
        "terms_version": terms.TERMS_VERSION,
    }


def _text() -> dict[str, Any]:
    return {
        "type": "text",
        "analyzer": "standard",
        "fields": {"exact": {"type": "text", "analyzer": _EXACT}},
    }


def mappings(space: EmbeddingSpace | None) -> dict[str, Any]:
    keyword = {"type": "keyword"}
    properties: dict[str, Any] = {
        "asset_id": keyword,
        "revision_id": keyword,
        "extraction_id": keyword,
        "chunk": {"type": "integer"},
        "anchors": keyword,
        "title": _text(),
        "path": _text(),
        "headings": _text(),
        "body": _text(),
        terms.FIELD_TERMS: keyword,
        terms.FIELD_SOURCE: keyword,
        terms.FIELD_EVIDENCE: keyword,
        terms.FIELD_VERSION: {"type": "integer"},
        terms.FIELD_FRESH_UNTIL: {"type": "long"},
    }
    if space is not None:
        properties["vector"] = {
            "type": "knn_vector",
            "dimension": space.dimension,
            "method": {"name": "hnsw", "engine": "lucene", "space_type": "cosinesimil"},
        }
        properties["space_key"] = keyword
        properties["embed_model"] = keyword
        properties["embed_version"] = keyword
    return {"dynamic": "strict", "_meta": index_meta(space), "properties": properties}


def index_body(space: EmbeddingSpace | None, replicas: int) -> dict[str, Any]:
    """The body of the create-index request."""
    index: dict[str, Any] = {"number_of_shards": 1, "number_of_replicas": replicas}
    if space is not None:
        index["knn"] = True
    analyzer = {"type": "custom", "tokenizer": "whitespace", "filter": ["lowercase"]}
    return {
        "settings": {"index": index, "analysis": {"analyzer": {_EXACT: analyzer}}},
        "mappings": mappings(space),
    }
