"""M11-5 criteria 1 and 2: the set file and its loading. Synthetic data only."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from brain.evaluation.embedding_set import (
    MAX_DOCUMENT_CHARS,
    MAX_DOCUMENTS,
    MAX_SET_BYTES,
    InvalidEmbeddingSet,
    load_embedding_set,
)
from brain.evaluation.tasks import InvalidTask
from tests.evaluation.embedding_support import SET_TOML, write_set
from tests.evaluation.support import task_text, write

SYNTHETIC = Path(__file__).resolve().parents[2] / "evaluation" / "embeddings" / "synthetic-nordic"


def test_the_synthetic_set_loads() -> None:
    loaded = load_embedding_set(SYNTHETIC)
    assert loaded.origin == "synthetic"
    assert loaded.corpus == "synthetic-nordic"


def test_a_good_set_loads_with_its_query_languages(tmp_path: Path) -> None:
    loaded = load_embedding_set(write_set(tmp_path / "s"))
    assert [d.language for d in loaded.documents] == ["en", "sv"]
    assert dict(loaded.query_languages) == {("t1", 0): "en"}
    with pytest.raises(TypeError):
        loaded.query_languages[("t1", 1)] = "sv"  # type: ignore[index]


def refuse(tmp_path: Path, set_toml: str) -> InvalidEmbeddingSet:
    with pytest.raises(InvalidEmbeddingSet) as info:
        load_embedding_set(write_set(tmp_path / "s", set_toml))
    return info.value


EDITS = {
    "a missing format": ("format = 1\n", ""),
    "a missing corpus": ('corpus = "synthetic-test"\n', ""),
    "a missing origin": ('origin = "synthetic"\n', ""),
    "an unknown key": ("format = 1\n", "format = 1\ntoken = 1\n"),
    "format true": ("format = 1\n", "format = true\n"),
    "format 2": ("format = 1\n", "format = 2\n"),
    "format a float": ("format = 1\n", "format = 1.0\n"),
    "a bad corpus": ('corpus = "synthetic-test"', 'corpus = "Bad Corpus"'),
    "a bad origin": ('origin = "synthetic"', 'origin = "private"'),
    "a file link": ("https://a.example.org/one", "file:///etc/passwd"),
    "a duplicate link": ("https://a.example.org/two", "https://a.example.org/one"),
    "the language no": ('language = "sv"', 'language = "no"'),
    "the language en-GB": ('language = "sv"', 'language = "en-GB"'),
    "an empty text": ('text = "beta"', 'text = ""'),
    "a blank text": ('text = "beta"', 'text = "   "'),
    "a numeric text": ('text = "beta"', "text = 5"),
    "a NUL": ('text = "beta"', 'text = "be\\u0000ta"'),
    "a control character": ('text = "beta"', 'text = "be\\u0001ta"'),
    "a lone surrogate": ('text = "beta"', 'text = "be\\ud800ta"'),
    "a document key": ('language = "sv"', 'language = "sv"\nextra = 1'),
    "a datetime text": ('text = "beta"', "text = 2020-01-01"),
    "a language list that is no list": ('t1 = ["en"]', 't1 = "en"'),
    "an empty language list": ('t1 = ["en"]', "t1 = []"),
    "an unknown query language": ('t1 = ["en"]', 't1 = ["xx"]'),
    "a bad task id": ('t1 = ["en"]', '"T 1" = ["en"]'),
}


@pytest.mark.parametrize(("old", "new"), EDITS.values(), ids=EDITS.keys())
def test_each_rule_of_the_set_file_refuses(tmp_path: Path, old: str, new: str) -> None:
    assert old in SET_TOML
    refuse(tmp_path, SET_TOML.replace(old, new))


def documents(count: int, text: str = "x") -> str:
    return "".join(
        f'[[documents]]\nlink = "https://a.example.org/d{i}"\nlanguage = "en"\ntext = "{text}"\n'
        for i in range(count)
    )


def with_documents(body: str) -> str:
    head = SET_TOML.split("[[documents]]")[0]
    return head + body + '[query_languages]\nt1 = ["en"]\n'


def test_a_set_with_no_document_is_refused(tmp_path: Path) -> None:
    refuse(tmp_path, with_documents(""))


def test_document_count_bounds(tmp_path: Path) -> None:
    both = '[[documents]]\nlink = "https://a.example.org/one"\nlanguage = "en"\ntext = "x"\n'
    write_set(
        tmp_path / "ok", with_documents(both + documents(MAX_DOCUMENTS - 1).replace("d0", "dz"))
    )
    assert len(load_embedding_set(tmp_path / "ok").documents) == MAX_DOCUMENTS
    refuse(tmp_path, with_documents(both + documents(MAX_DOCUMENTS)))


def test_document_text_bounds(tmp_path: Path) -> None:
    one = '[[documents]]\nlink = "https://a.example.org/one"\nlanguage = "en"\ntext = "{}"\n'
    write_set(tmp_path / "ok", with_documents(one.format("x" * MAX_DOCUMENT_CHARS)))
    assert len(load_embedding_set(tmp_path / "ok").documents[0].text) == MAX_DOCUMENT_CHARS
    refuse(tmp_path, with_documents(one.format("x" * (MAX_DOCUMENT_CHARS + 1))))


def test_set_file_size_bound(tmp_path: Path) -> None:
    base = SET_TOML.encode("utf-8") + b"#"
    padded = base + b"x" * (MAX_SET_BYTES - len(base))
    assert len(padded) == MAX_SET_BYTES
    directory = write_set(tmp_path / "ok")
    (directory / "set.toml").write_bytes(padded)
    assert load_embedding_set(directory).corpus == "synthetic-test"
    (directory / "set.toml").write_bytes(padded + b"x")
    with pytest.raises(InvalidEmbeddingSet):
        load_embedding_set(directory)


def test_a_newline_and_a_tab_are_allowed_in_a_text(tmp_path: Path) -> None:
    text = SET_TOML.replace('text = "beta"', 'text = "be\\nta\\tx"')
    assert load_embedding_set(write_set(tmp_path / "s", text)).documents[1].text == "be\nta\tx"


def test_a_malformed_file_refuses_with_no_value(tmp_path: Path) -> None:
    error = refuse(tmp_path, 'format = 1\ncorpus = "CANARY-9"\n= broken CANARY-9 [[\n')
    assert "CANARY" not in str(error)
    assert error.__cause__ is None
    assert error.__suppress_context__


def test_a_file_that_is_not_utf8_refuses(tmp_path: Path) -> None:
    directory = write_set(tmp_path / "s")
    (directory / "set.toml").write_bytes(b"format = 1\n\xff\xfe\n")
    with pytest.raises(InvalidEmbeddingSet):
        load_embedding_set(directory)


def test_a_linked_set_file_is_refused(tmp_path: Path) -> None:
    directory = write_set(tmp_path / "s")
    target = tmp_path / "real.toml"
    target.write_text(SET_TOML, encoding="utf-8")
    (directory / "set.toml").unlink()
    (directory / "set.toml").symlink_to(target)
    with pytest.raises(InvalidEmbeddingSet):
        load_embedding_set(directory)


def test_a_missing_set_file_or_directory_is_refused(tmp_path: Path) -> None:
    with pytest.raises(InvalidEmbeddingSet):
        load_embedding_set(tmp_path / "nowhere")
    (tmp_path / "empty").mkdir()
    with pytest.raises(InvalidEmbeddingSet):
        load_embedding_set(tmp_path / "empty")


def test_the_tasks_of_another_corpus_are_refused(tmp_path: Path) -> None:
    other = {"t1": task_text("t1", corpus="synthetic-other")}
    with pytest.raises(InvalidEmbeddingSet):
        load_embedding_set(write_set(tmp_path / "s", tasks=other))


def test_a_bad_task_file_raises_the_task_error(tmp_path: Path) -> None:
    with pytest.raises(InvalidTask):
        load_embedding_set(write_set(tmp_path / "s", tasks={"t1": "format = 1\n"}))


def test_query_languages_must_match_the_tasks(tmp_path: Path) -> None:
    for entries in ("", 't1 = ["en"]\nt2 = ["en"]\n', 't1 = ["en", "en"]\n'):
        text = SET_TOML.replace('t1 = ["en"]\n', entries)
        with pytest.raises(InvalidEmbeddingSet):
            load_embedding_set(write_set(tmp_path / f"s{len(entries)}", text))


def test_a_task_with_forbidden_entries_is_refused(tmp_path: Path) -> None:
    tasks = {"t1": task_text("t1", forbidden=("secret",))}
    with pytest.raises(InvalidEmbeddingSet):
        load_embedding_set(write_set(tmp_path / "s", tasks=tasks))


def test_a_query_with_filters_is_refused(tmp_path: Path) -> None:
    text = task_text("t1").replace(
        'text = "query 0"\n', 'text = "query 0"\nfilters = { kind = "x" }\n'
    )
    with pytest.raises(InvalidEmbeddingSet):
        load_embedding_set(write_set(tmp_path / "s", tasks={"t1": text}))


def test_an_essential_link_that_is_no_document_is_refused(tmp_path: Path) -> None:
    tasks = {"t1": task_text("t1", essential=(("missing", "web"),))}
    with pytest.raises(InvalidEmbeddingSet):
        load_embedding_set(write_set(tmp_path / "s", tasks=tasks))


def test_the_digest_follows_set_and_tasks(tmp_path: Path) -> None:
    directory = write_set(tmp_path / "s")
    loaded = load_embedding_set(directory)
    seed = f"set {hashlib.sha256(SET_TOML.encode()).hexdigest()}\ntasks {loaded.tasks.digest}\n"
    assert loaded.digest == hashlib.sha256(seed.encode()).hexdigest()
    (directory / "set.toml").write_text(SET_TOML.replace('"alpha"', '"alphb"'), encoding="utf-8")
    assert load_embedding_set(directory).digest != loaded.digest
    write_set(directory)
    write(directory / "tasks", "t1", task_text("t1").replace("query 0", "query 1"))
    assert load_embedding_set(directory).digest != loaded.digest
