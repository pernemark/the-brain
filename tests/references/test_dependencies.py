"""The parser libraries import with warnings as errors (M09-4, criterion 1)."""

from __future__ import annotations


def test_libraries_import() -> None:
    import defusedxml.ElementTree
    import sqlglot
    import yaml

    assert hasattr(defusedxml.ElementTree, "DefusedXMLParser")
    assert hasattr(yaml, "SafeLoader")
    assert callable(sqlglot.parse_one)
