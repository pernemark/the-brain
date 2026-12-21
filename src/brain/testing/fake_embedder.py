"""A deterministic fake embedder (spec D7, ``docs/work/M08-1.md`` 10, D-e). Synthetic, no I/O.

Feature hashing: tokens are hashed into the vector, so texts that share words are closer than
texts that share none, in any script. It claims nothing about meaning or language. The vector
is a pure function of the text and the dimension: no clock, no random number, no ``hash()``.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import unicodedata
from collections import deque
from collections.abc import Callable

from brain.core.embeddings_errors import EmbeddingsFailed
from brain.core.embeddings_space import EmbeddingSpace

_TOKEN = re.compile(r"\w+")


def _bucket(data: bytes, dimension: int) -> tuple[int, float]:
    digest = hashlib.sha256(data).digest()
    return int.from_bytes(digest[:8], "big") % dimension, 1.0 if digest[8] & 1 else -1.0


def lexical_vector(text: str, dimension: int) -> tuple[float, ...]:
    """The unnormalised feature-hashing vector of ``text``."""
    folded = unicodedata.normalize("NFC", text).casefold()
    values = [0.0] * dimension
    for token in _TOKEN.findall(folded):
        index, sign = _bucket(token.encode("utf-8", "surrogatepass"), dimension)
        values[index] += sign
    if not any(values):  # no tokens, or tokens that cancel: use the whole text instead
        index, sign = _bucket(folded.encode("utf-8", "surrogatepass"), dimension)
        values[index] = sign
    return tuple(values)


class FakeEmbedder:
    """An :class:`brain.core.embeddings.Embedder` that never leaves the process."""

    def __init__(
        self, dimension: int = 64, *, max_batch: int = 32, max_text_chars: int = 8192
    ) -> None:
        self.space = EmbeddingSpace("fake-hash", "1", dimension, "", "")
        self.max_batch = max_batch
        self.max_text_chars = max_text_chars
        self.calls: list[tuple[int, str]] = []
        self._script: deque[Callable[[], object]] = deque()

    def fail_next(self, reason: str) -> None:
        """The next call raises ``EmbeddingsFailed(reason)``."""

        def raise_failure() -> object:
            raise EmbeddingsFailed(reason)

        self._script.append(raise_failure)

    def stall_next(self) -> None:
        """The next call waits on an event nobody sets."""
        self._script.append(lambda: asyncio.Event().wait())

    def answer_next(self, value: object) -> None:
        """The next call returns ``value`` as it is."""
        self._script.append(lambda: value)

    async def embed_batch(
        self, texts: tuple[str, ...], purpose: str
    ) -> tuple[tuple[float, ...], ...]:
        self.calls.append((len(texts), purpose))
        if self._script:
            scripted = self._script.popleft()()
            if asyncio.iscoroutine(scripted):
                await scripted
            return scripted  # type: ignore[return-value]
        return tuple(lexical_vector(text, self.space.dimension) for text in texts)

    async def aclose(self) -> None:
        return None
