"""``parse_document``: explicit and document references in the text of an extracted document.

Pure and deterministic. Reads each element's text and then its cells, in order, and anchors every
reference to the element's anchor. Nothing in the text is followed, fetched or executed (spec D11).
"""

from __future__ import annotations

import re

from brain.core.exact_types import is_exactly
from brain.extraction import Document
from brain.references.errors import InvalidReference
from brain.references.reference import MAX_REFERENCES, Parsed, Reference
from brain.references.text_scan import scan_text

_PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9_]{1,9}")


def _check(document: object, project_keys: object) -> frozenset[str]:
    if not is_exactly(document, Document):
        raise InvalidReference("document is not valid")
    if not is_exactly(project_keys, frozenset):
        raise InvalidReference("project keys are not valid")
    assert isinstance(project_keys, frozenset)
    for key in project_keys:
        if not is_exactly(key, str) or _PROJECT_KEY.fullmatch(key) is None:
            raise InvalidReference("project keys are not valid")
    return project_keys


def parse_document(document: Document, *, project_keys: frozenset[str] = frozenset()) -> Parsed:
    """References of ``document`` in order, each distinct one once (M09-3 criteria 2 and 7).

    Stops at ``MAX_REFERENCES`` distinct references and sets ``truncated``; refusals after that
    are not counted.
    """
    keys = _check(document, project_keys)
    seen: dict[Reference, None] = {}
    dropped: dict[str, int] = {}
    truncated = False
    for element in document.elements:
        texts = [element.text]
        texts.extend(cell for row in element.rows or () for cell in row)
        for text in texts:
            for _, kind, value in scan_text(text, keys):
                if kind is None:
                    dropped[value] = dropped.get(value, 0) + 1
                    continue
                reference = Reference(kind, value, element.anchor)
                if reference in seen:
                    continue
                if len(seen) >= MAX_REFERENCES:
                    truncated = True
                    break
                seen[reference] = None
            if truncated:
                break
        if truncated:
            break
    return Parsed(tuple(seen), tuple(sorted(dropped.items())), truncated)
