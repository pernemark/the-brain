"""Builders for the embedding evaluation tests. Synthetic data only; links use example.org."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from brain.core.embeddings import EmbeddingSpace
from brain.evaluation.embedding_set import EmbeddingSet, load_embedding_set
from tests.evaluation.support import link, task_text, write

Vector = tuple[float, ...]


class VectorEmbedder:
    """An embedder written for tests: it answers with chosen vectors and records its calls."""

    def __init__(
        self,
        answer: Callable[[str, str], Vector],
        *,
        dimension: int = 2,
        max_batch: int = 1024,
        max_text_chars: int = 200,
    ) -> None:
        self.space = EmbeddingSpace("test-model", "1", dimension)
        self.max_batch = max_batch
        self.max_text_chars = max_text_chars
        self.calls: list[tuple[int, str]] = []
        self.answer = answer
        self.raises: Callable[[tuple[str, ...], str], BaseException | None] = lambda t, p: None
        self.wrong: Callable[[str], bool] = lambda purpose: False

    async def embed_batch(self, texts: tuple[str, ...], purpose: str) -> tuple[Vector, ...]:
        self.calls.append((len(texts), purpose))
        failure = self.raises(texts, purpose)
        if failure is not None:
            raise failure
        if self.wrong(purpose):
            return tuple((1.0,) * (self.space.dimension + 1) for _ in texts)
        return tuple(self.answer(text, purpose) for text in texts)

    async def aclose(self) -> None:
        return None


def by_text(table: Mapping[str, Vector]) -> Callable[[str, str], Vector]:
    return lambda text, purpose: table[text]


SET_TOML = """\
# SYNTHETIC test set.
format = 1
corpus = "synthetic-test"
origin = "synthetic"

[[documents]]
link = "https://a.example.org/one"
language = "en"
text = "alpha"

[[documents]]
link = "https://a.example.org/two"
language = "sv"
text = "beta"

[query_languages]
t1 = ["en"]
"""


def write_set(
    directory: Path,
    set_toml: str = SET_TOML,
    tasks: Mapping[str, str] | None = None,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "set.toml").write_text(set_toml, encoding="utf-8")
    folder = directory / "tasks"
    folder.mkdir(exist_ok=True)
    for task_id, text in (tasks or {"t1": task_text("t1")}).items():
        write(folder, task_id, text)
    return directory


def build_set(
    directory: Path,
    documents: Sequence[tuple[str, str, str]],
    tasks: Mapping[str, tuple[Sequence[str], Sequence[str], int]],
) -> EmbeddingSet:
    """``documents``: (name, language, text). ``tasks``: id -> (query languages, essential names,
    number of queries is the length of the languages)."""
    parts = ['format = 1\ncorpus = "synthetic-test"\norigin = "synthetic"\n']
    for name, language, text in documents:
        parts.append(
            f'[[documents]]\nlink = "{link(name)}"\nlanguage = "{language}"\ntext = "{text}"\n'
        )
    parts.append("[query_languages]")
    task_files: dict[str, str] = {}
    for task_id, (languages, essential, _unused) in tasks.items():
        quoted = ", ".join(f'"{language}"' for language in languages)
        parts.append(f"{task_id} = [{quoted}]")
        task_files[task_id] = task_text(
            task_id, queries=len(languages), essential=tuple((name, "web") for name in essential)
        )
    write_set(directory, "\n".join(parts) + "\n", task_files)
    return load_embedding_set(directory)
