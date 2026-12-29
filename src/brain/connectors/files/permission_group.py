"""``permissions_of``: the evidence of several files from one connection (``docs/work/M12-73.md``
decisions 1 to 7; D5).

The configuration is checked as ``permissions`` checks it, before any I/O; the paths of the refs
without one come from one lookup (``known_ref.resolve_all``). A file that ``permissions`` would
refuse there (no known path, a path no listing holds) is ``unknown`` for itself. All others are
read on one connection, by directory, as one group (``groups.run``), so each directory above them
is read once and confirmed once; nothing is kept for the next call.

* **An answer is its file's own.** It is built directly after the file's read, before the next one
  is asked for, under the id that was asked for. Its ``read_at`` is the platform's clock directly
  before the first request for this file, in the try whose answer is used. The directories may have
  been read earlier in the group; they are confirmed after the last file. A file whose own rights
  change after its read keeps the earlier ones, under the earlier time, as with ``permissions``.
* **Nothing leaves before the group is confirmed.** The answers of a try that was not confirmed are
  dropped, whatever they are, before every file is read again with its whole chain.
* **``at_one_moment`` only where it was proved** (``docs/work/M12-105.md`` decision 5): over SMB
  for the answers of a confirmed group, never for those of the second try; on a local share as
  each file's ``access`` says.
* **What fails for one file is ``unknown`` for that file,** never ``gone``. But when a file of a try
  gave no facts, the share root is asked for once after the last one: if that fails in any way (a
  lost connection, a root that is gone or replaced), the call ends in an error and answers for
  nobody, as it does when the confirmation fails. The core then asks file by file.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime

from brain.connectors.files import evidence_read, fetching, groups, known_ref, permission_read
from brain.connectors.files.backend import BackendError, ShareBackend, open_backend
from brain.connectors.files.config_policy import ShareConfig
from brain.connectors.files.errors import RootUnavailable
from brain.core.connector_api import EvidenceAnswer, EvidenceBatch, ItemRef, Source


@dataclass(frozen=True)
class _File:
    external_id: str
    names: tuple[str, ...]
    file_id: int


def _clock() -> datetime:
    return datetime.now(UTC)


def _unknown(external_id: str) -> EvidenceAnswer:
    return EvidenceAnswer(external_id, outcome="unknown")


async def _read(
    backend: ShareBackend, config: ShareConfig, file: _File
) -> tuple[bool, EvidenceAnswer]:
    """Whether the backend gave the file's facts, and the file's answer."""
    read_at = _clock()  # before the first request for this file, never after one
    read = await evidence_read.principals_of(backend, config, file.names, file.file_id)
    evidence = None
    if read.principals is not None:
        evidence = permission_read.evidence_of(read.principals, read_at, read.at_one_moment)
    if evidence is None:
        return not (read.vanished or read.failed), _unknown(file.external_id)
    return True, EvidenceAnswer(file.external_id, evidence)


def _proved(answer: EvidenceAnswer) -> EvidenceAnswer:
    """The answer of a confirmed group: its directories were as read before and after its file."""
    if answer.evidence is None:
        return answer
    return replace(answer, evidence=replace(answer.evidence, at_one_moment=True))


async def root_answers(backend: ShareBackend) -> None:
    """Raise unless the share root is there: without it, that a file is not says nothing."""
    try:
        await backend.root_access()
        return
    except BackendError:
        pass
    raise RootUnavailable


async def _attempt(
    backend: ShareBackend, config: ShareConfig, files: list[_File]
) -> list[EvidenceAnswer]:
    answers: list[EvidenceAnswer] = []
    every = True
    for file in files:
        observed, answer = await _read(backend, config, file)
        every = every and observed
        answers.append(answer)
    if not every:
        await root_answers(backend)
    return answers


async def permissions_of(source: Source, refs: tuple[ItemRef, ...]) -> EvidenceBatch:
    config = permission_read.evidence_config(source)
    if config is None:
        return EvidenceBatch([_unknown(ref.external_id) for ref in refs])
    answers: list[EvidenceAnswer] = []
    files: list[_File] = []
    for asked, ref in zip(refs, await known_ref.resolve_all(source, refs), strict=True):
        parsed = None if ref is None else fetching.raw_names(ref)
        if parsed is None:
            answers.append(_unknown(asked.external_id))
        else:
            files.append(_File(asked.external_id, parsed[1], parsed[2]))
    files.sort(key=lambda file: (file.names[:-1], file.names[-1]))
    if files:
        async with open_backend(source) as backend:
            found, confirmed = await groups.run_confirmed(
                backend, lambda: _attempt(backend, config, files)
            )
            if confirmed and backend.group_confirms:
                found = [_proved(answer) for answer in found]
            answers += found
    return EvidenceBatch(answers)
