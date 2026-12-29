"""The configuration file and the corpus manifest of ``python -m brain.evaluation`` (M11-6).

Both are small TOML files with a closed schema. Refusals are :class:`InvalidConfig` with fixed text:
never a value of a file, and never a token.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from brain.core.exact_types import is_exactly
from brain.evaluation.http_retriever import takes_address
from brain.evaluation.run_record import RecordedRun
from brain.evaluation.tasks import ORIGINS, TaskSet

__all__ = ["Config", "InvalidConfig", "Manifest", "check_corpus", "load_config", "load_manifest"]

MAX_CONFIG_BYTES: Final = 1_048_576
MAX_TOKEN_BYTES: Final = 4096
_ADDRESS: Final = re.compile(r"https?://[A-Za-z0-9.\[\]:-]+(?:/[A-Za-z0-9._~/-]*)?")
_PROFILE: Final = re.compile(r"[a-z][a-z0-9-]{0,31}")
_TOKEN: Final = re.compile(r"[A-Za-z0-9._~+/-]+=*")


class InvalidConfig(ValueError):
    """A configuration, token or manifest that is not accepted. Fixed text, no value."""


@dataclass(frozen=True)
class Config:
    address: str
    manifest: Path
    tokens: dict[str, str] = field(repr=False)  # caller profile -> bearer token


@dataclass(frozen=True)
class Manifest:
    corpus: str
    origin: str
    links: frozenset[str]


def _bytes(path: Path, limit: int, what: str) -> bytes:
    data: bytes | None = None
    try:
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        data = None
    if data is None or len(data) > limit:
        raise InvalidConfig(f"{what} cannot be read or is too large")
    return data


def _table(path: Path, keys: set[str], what: str) -> dict[str, object]:
    data = _bytes(path, MAX_CONFIG_BYTES, what)
    parsed: dict[str, object] | None
    try:
        parsed = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        parsed = None
    if parsed is None or set(parsed) != keys or not is_exactly(parsed["format"], int):
        raise InvalidConfig(f"{what} is not in the form the format defines")
    if parsed["format"] != 1:
        raise InvalidConfig(f"{what} is of an unknown format")
    return parsed


def _token(path: Path) -> str:
    data = _bytes(path, MAX_TOKEN_BYTES, "a token file")
    token = data.decode("ascii", errors="replace").strip()
    if _TOKEN.fullmatch(token) is None:
        raise InvalidConfig("a token file does not hold one bearer token")
    return token


def load_config(path: Path) -> Config:
    """``address``, ``manifest`` and ``[tokens]`` (profile = token file); relative paths are
    relative to the configuration file's directory."""
    top = _table(path, {"format", "address", "manifest", "tokens"}, "the configuration")
    address, manifest, tokens = top["address"], top["manifest"], top["tokens"]
    if (
        not isinstance(address, str)
        or _ADDRESS.fullmatch(address) is None
        or not takes_address(address)
    ):
        raise InvalidConfig("the address must be an http or https URL without credentials")
    if not isinstance(manifest, str) or not isinstance(tokens, dict) or not tokens:
        raise InvalidConfig("the configuration is not in the form the format defines")
    read: dict[str, str] = {}
    for profile, name in tokens.items():
        if _PROFILE.fullmatch(profile) is None or not isinstance(name, str):
            raise InvalidConfig("a token entry is not in the form the format defines")
        read[profile] = _token(path.parent / name)
    return Config(address.rstrip("/"), path.parent / manifest, read)


def load_manifest(path: Path) -> Manifest:
    """``corpus``, ``origin`` and ``links``: every link a result of the corpus can cite."""
    top = _table(path, {"format", "corpus", "origin", "links"}, "the manifest")
    corpus, origin, links = top["corpus"], top["origin"], top["links"]
    if (
        not isinstance(corpus, str)
        or not isinstance(origin, str)
        or origin not in ORIGINS
        or not isinstance(links, list)
        or not all(isinstance(link, str) for link in links)
    ):
        raise InvalidConfig("the manifest is not in the form the format defines")
    return Manifest(corpus, origin, frozenset(links))


def check_corpus(manifest: Manifest, tasks: TaskSet, run: RecordedRun | None = None) -> None:
    """Refuse a task set, or the hits of a run, that do not come from the manifest's corpus."""
    if tasks.corpus != manifest.corpus or any(t.origin != manifest.origin for t in tasks.tasks):
        raise InvalidConfig("the tasks do not belong to the corpus of the manifest")
    named = {e.link for t in tasks.tasks for e in t.essential}
    named |= {f.link for t in tasks.tasks for f in t.forbidden}
    if not named <= manifest.links:
        raise InvalidConfig("a task names a link that the corpus of the manifest does not hold")
    if run is not None and any(not set(q.links) <= manifest.links for q in run.queries):
        raise InvalidConfig("a hit is not of the corpus of the manifest")
