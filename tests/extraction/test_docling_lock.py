"""What the lock may hold, and the version the adapter records (M07-5 criterion 2)."""

from __future__ import annotations

import tomllib
from pathlib import Path

from brain.extraction import docling_wire as wire

LOCK = Path(__file__).resolve().parents[2] / "uv.lock"
# Models, machine-learning runtimes and the PDF, OCR and browser back ends (decision 2).
BARRED = frozenset(
    {
        "torch",
        "torchvision",
        "transformers",
        "huggingface-hub",
        "docling-ibm-models",
        "accelerate",
        "onnxruntime",
        "onnxruntime-gpu",
        "easyocr",
        "rapidocr",
        "tesserocr",
        "playwright",
        "pypdfium2",
        "docling-parse",
    }
)


def locked(text: str) -> dict[str, str]:
    return {p["name"]: p.get("version", "") for p in tomllib.loads(text)["package"]}


def barred(text: str) -> frozenset[str]:
    return BARRED & frozenset(locked(text))


def test_the_lock_holds_no_model_or_machine_learning_package() -> None:
    assert barred(LOCK.read_text(encoding="utf-8")) == set()


def test_a_barred_package_in_a_lock_is_seen() -> None:
    changed = LOCK.read_text(encoding="utf-8") + '\n[[package]]\nname = "torch"\nversion = "1"\n'
    assert barred(changed) == {"torch"}


def test_the_adapter_version_names_the_locked_docling() -> None:
    packages = locked(LOCK.read_text(encoding="utf-8"))
    assert f"2/docling-{packages['docling-slim']}" == wire.VERSION
    assert len(wire.VERSION) <= 64
