"""The regulation (EU) 2016/679: one page for each article, and the Norwegian pages of the EEA
Supplement as PDFs. The XML is read with ``defusedxml``; the PDF tools only cut pages."""

from __future__ import annotations

import subprocess
from pathlib import Path
from xml.etree import ElementTree

from defusedxml.ElementTree import fromstring

XHTML = "{http://www.w3.org/1999/xhtml}"


def articles(document: bytes, numbers: range) -> dict[int, str]:
    """``number -> page`` for each article of ``numbers``, from the Official Journal's XHTML."""
    root = fromstring(document)
    found: dict[int, str] = {}
    for division in root.iter(f"{XHTML}div"):
        name = division.get("id", "")
        if not name.startswith("art_") or not name[4:].isdigit() or int(name[4:]) not in numbers:
            continue
        parts = list(division.iter(f"{XHTML}p"))
        lines = [" ".join("".join(p.itertext()).split()) for p in parts]
        lines = [line for line in lines if line]
        found[int(name[4:])] = _page(lines[0], lines[1], lines[2:])
    missing = set(numbers) - set(found)
    if missing:
        raise ValueError(f"articles not found: {sorted(missing)}")
    return found


def _page(number: str, title: str, paragraphs: list[str]) -> str:
    def element(tag: str, text: str) -> str:
        node = ElementTree.Element(tag)
        node.text = text
        return ElementTree.tostring(node, encoding="unicode")

    body = "\n".join(element("p", text) for text in paragraphs)
    return (
        f'<!DOCTYPE html>\n<html><head><meta charset="utf-8">{element("title", title)}</head>\n'
        f"<body>\n{element('h1', number + ' ' + title)}\n{body}\n</body></html>\n"
    )


def page_text(pdf: Path, page: int) -> str:
    command = ["pdftotext", "-f", str(page), "-l", str(page), str(pdf), "-"]
    return subprocess.run(command, check=True, capture_output=True, timeout=60).stdout.decode()


def cut(pdf: Path, first: int, last: int, out: Path, work: Path) -> None:
    """The pages ``first`` to ``last`` of ``pdf`` as one file."""
    pattern = work / "page-%d.pdf"
    command = ["pdfseparate", "-f", str(first), "-l", str(last), str(pdf), str(pattern)]
    subprocess.run(command, check=True, capture_output=True, timeout=60)
    pages = [str(work / f"page-{n}.pdf") for n in range(first, last + 1)]
    subprocess.run(["pdfunite", *pages, str(out)], check=True, capture_output=True, timeout=60)
    for page in pages:
        Path(page).unlink()
