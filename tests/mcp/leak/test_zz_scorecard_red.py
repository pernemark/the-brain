"""TEMPORARY (M11-4 criterion 5): one skipped leak case, to show the job `scorecard` red. Taken
back by the next commit."""

import pytest


def test_a_skipped_leak_case() -> None:
    pytest.skip("M11-4: shows that the scorecard is then incomplete")
