"""What one read of stored parts allocates and costs (M07-13 criterion 8), in a fresh interpreter
(``parts_memory``). ``tracemalloc`` counts what Python allocates, so the figures do not depend on
the machine; the CPU bound is a ratio within one run. All content is synthetic."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

import pytest

BOUND = 8.0  # MiB
DOCUMENTS = ("pdf", "sheet", "elements", "large", "wide")


def measured(what: str) -> Any:
    done = subprocess.run(
        [sys.executable, "-m", "tests.extraction.parts_memory", what],
        capture_output=True,
        text=True,
        check=True,
        timeout=600,
    )
    return json.loads(done.stdout)


@pytest.fixture(scope="module")
def memory() -> Any:
    return measured("memory")


@pytest.mark.parametrize("name", DOCUMENTS)
def test_a_read_allocates_under_the_bound(memory: Any, name: str) -> None:
    assert max(memory[name]["peak"]) < BOUND, memory[name]


def test_a_document_of_16_million_characters_costs_no_more_than_the_pdf(memory: Any) -> None:
    for peak in memory["large"]["peak"]:  # whole, one, every, every second element
        assert peak <= 2 * max(memory["pdf"]["peak"]), memory
    assert memory["large"]["kinds"]["text"] == 161  # it is that large


def test_every_second_of_200_000_elements_asks_for_at_most_eight_text_parts(memory: Any) -> None:
    assert memory["elements"]["kinds"]["elements"] > 10
    assert 0 < memory["elements"]["text_parts"][3] <= 8


def test_64_full_parts_of_anchors_are_read_and_65_are_too_large(memory: Any) -> None:
    assert (memory["at_64"]["parts"], memory["at_64"]["answer"]) == (64, "excerpt")
    assert memory["at_64"]["peak"] < BOUND
    assert (memory["at_65"]["parts"], memory["at_65"]["answer"]) == (65, "too_large")
    assert memory["at_65"]["asked"] == 0  # the store is not asked


def test_a_place_costs_no_more_cpu_than_decoding_the_dearest_result_of_2_mib() -> None:
    made = measured("cpu")
    assert made["names_parts"] == 64
    assert made["ranges"] <= made["decode"], made  # 200,000 sheet ranges, all standing there
    assert made["names"] <= made["decode"], made  # 64 parts of the longest sheet names
