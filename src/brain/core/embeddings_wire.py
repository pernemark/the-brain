"""The one HTTP interface of the embeddings service: request and response shapes (D-a).

The widely implemented ``POST <endpoint>/v1/embeddings`` JSON shape. This module does no I/O and
is the only one holding the path and the key names, so changing the interface touches nothing
else (``docs/work/M08-1.md`` 5, 7). Nothing it raises carries any part of its input.
"""

from __future__ import annotations

import json
import math

from brain.core.embeddings_errors import EmbeddingsFailed

PATH = "/v1/embeddings"
CONTENT_TYPE = "application/json"
MAX_REQUEST_BYTES_PADDING = 4096
_INVALID = "invalid_response"


def request_url(endpoint: str) -> str:
    return endpoint + PATH


def build_body(model: str, prefix: str, texts: tuple[str, ...]) -> bytes:
    payload = {
        "model": model,
        "input": [prefix + text for text in texts],
        "encoding_format": "float",
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def max_request_bytes(max_batch: int, max_text_chars: int) -> int:
    return max_batch * (max_text_chars + 64) * 4 + MAX_REQUEST_BYTES_PADDING


def max_response_bytes(max_batch: int, dimension: int) -> int:
    return max_batch * dimension * 32 + 65536


def media_type_ok(header: str | None) -> bool:
    """True when the ``Content-Type`` essence is ``application/json``."""
    if header is None:
        return False
    return header.split(";", 1)[0].strip(" \t").lower() == CONTENT_TYPE


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _no_constant(_name: str) -> object:
    raise ValueError("not a JSON number")


def _loads(body: bytes) -> object:
    parsed: object = None
    valid = False
    try:
        parsed = json.loads(
            body.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=_no_constant
        )
        valid = True
    except (ValueError, RecursionError, OverflowError):
        pass  # raised below, outside this block: the parser's error is not even the context
    if not valid:
        raise EmbeddingsFailed(_INVALID)
    return parsed


def _number(item: object) -> float | None:
    if type(item) is not int and type(item) is not float:
        return None
    try:
        number = float(item)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _vector(value: object, dimension: int) -> tuple[float, ...]:
    if type(value) is not list or len(value) != dimension:
        raise EmbeddingsFailed(_INVALID)
    numbers = [_number(item) for item in value]
    if any(number is None for number in numbers):
        raise EmbeddingsFailed(_INVALID)
    return tuple(number for number in numbers if number is not None)


def parse_response(body: bytes, count: int, dimension: int) -> tuple[tuple[float, ...], ...]:
    """The vectors of a response, ordered by ``index``; ``EmbeddingsFailed("invalid_response")``
    for anything else. Other keys, a ``model`` among them, are ignored."""
    document = _loads(body)
    if type(document) is not dict:
        raise EmbeddingsFailed(_INVALID)
    data = document.get("data")
    if type(data) is not list or len(data) != count:
        raise EmbeddingsFailed(_INVALID)
    vectors: dict[int, tuple[float, ...]] = {}
    for entry in data:
        if type(entry) is not dict:
            raise EmbeddingsFailed(_INVALID)
        index = entry.get("index")
        if type(index) is not int or not 0 <= index < count or index in vectors:
            raise EmbeddingsFailed(_INVALID)
        vectors[index] = _vector(entry.get("embedding"), dimension)
    return tuple(vectors[index] for index in range(count))


def parse_request(body: bytes) -> tuple[str, tuple[str, ...]]:
    """For the local stand-in: the model and the input texts of a request body."""
    document = _loads(body)
    if type(document) is not dict:
        raise EmbeddingsFailed(_INVALID)
    model, inputs = document.get("model"), document.get("input")
    if type(model) is not str or type(inputs) is not list:
        raise EmbeddingsFailed(_INVALID)
    if not all(type(text) is str for text in inputs):
        raise EmbeddingsFailed(_INVALID)
    return model, tuple(inputs)


def build_response(vectors: list[tuple[float, ...]], order: list[int] | None = None) -> bytes:
    """For the local stand-in: a response body, with ``data`` in ``order`` if given."""
    positions = order if order is not None else list(range(len(vectors)))
    data = [{"index": i, "embedding": list(vectors[i]), "object": "embedding"} for i in positions]
    document = {"object": "list", "data": data, "model": "stand-in"}
    return json.dumps(document, separators=(",", ":")).encode("utf-8")
