"""OCR against the Tika stand-in (M07-6 criteria 1, 3, 4, 5 and 6), which is the stage ``tika`` of
the Dockerfile run with ``scripts/dev/tika/tika-config.json``. Synthetic documents only."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import time
import uuid
import zipfile
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from docx import Document as new_docx
from PIL import Image

from brain.extraction.anchor_calc import anchor_text
from brain.extraction.document import Document
from brain.extraction.extractor import ExtractionRequest
from brain.extraction.result import ExtractionFailure
from brain.extraction.tika_extractor import TikaExtractor
from brain.testing import services
from tests.extraction import ocr_inputs, tika_inputs
from tests.extraction.ocr_inputs import LANGUAGES, document, printed, scan, text_page

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parents[2]
PDF = tika_inputs.PDF
IMAGE = "brain-tika:4.3.0"  # the tag compose.yaml builds


class Recorder(httpx.AsyncBaseTransport):
    """The real transport, with the paths of the documents that were sent."""

    def __init__(self) -> None:
        self.paths: list[str] = []
        self.inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            self.paths.append(request.url.path)
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


async def extract(
    content: bytes, media_type: str = PDF, *, url: str | None = None, sent: Recorder | None = None
) -> Document | ExtractionFailure:
    endpoint = url or services.require(services.TIKA_URL)
    return await TikaExtractor(endpoint, transport=sent).extract(
        ExtractionRequest(content, media_type)
    )


def by_page(found: Document | ExtractionFailure) -> dict[str, str]:
    assert isinstance(found, Document), found
    pages: dict[str, str] = {}
    for element in found.elements:
        key = anchor_text(element.anchor)
        pages[key] = f"{pages.get(key, '')} {element.text}".strip()
    return pages


def lost(found: Document | ExtractionFailure) -> list[tuple[str, str]]:
    assert isinstance(found, Document), found
    return [(anchor_text(f.anchor), f.reason) for f in found.part_failures]


async def test_a_scanned_pdf_is_read_in_every_language_page_by_page() -> None:
    found = await extract(ocr_inputs.six_languages())
    pages = by_page(found)
    for number, (language, (_, words)) in enumerate(LANGUAGES.items(), start=1):
        for word in words:
            assert word in pages[f"page={number}"], (language, word)
            others = [text for page, text in pages.items() if page != f"page={number}"]
            assert not any(word in text for text in others), word
    assert list(pages) == [f"page={n}" for n in range(1, 6)]
    assert lost(found) == [("page=6", "no_text")]


async def test_a_mixed_pdf_keeps_its_text_pages_as_they_are_today() -> None:
    first, second = text_page("The first page has text."), text_page("So does the second page.")
    mixed = document(
        [first, scan(ocr_inputs.raster("eng")), second, scan(ocr_inputs.raster("swe"),
         over="BT /F1 14 Tf 40 20 Td (7) Tj ET"), scan(ocr_inputs.raster("fin"))],
        bookmarks=("A chapter with a long title", "Another chapter title"),
    )  # fmt: skip
    found = await extract(mixed)
    pages = by_page(found)
    assert "harbour" in pages["page=2"]
    assert "smörgåsar" in pages["page=4"]
    assert "Jäätelöä" in pages["page=5"]
    assert lost(found) == [("page=5", "unsupported")]  # the bookmarks, as before
    sent = Recorder()
    today = await extract(document([first, second]), sent=sent)
    assert sent.paths == ["/tika/xml"]
    assert isinstance(today, Document)
    assert isinstance(found, Document)
    kept = [e for e in found.elements if anchor_text(e.anchor) in ("page=1", "page=3")]
    assert [e.text for e in kept] == [e.text for e in today.elements]


@pytest.mark.parametrize(("media_type", "kind"), [("image/png", "PNG"), ("image/jpeg", "JPEG")])
async def test_an_image_with_text_and_one_without(media_type: str, kind: str) -> None:
    words = ocr_inputs.encoded(ocr_inputs.raster("eng"), kind)
    sent = Recorder()
    found = await extract(words, media_type, sent=sent)
    assert "harbour" in by_page(found)["page=1"]
    assert sent.paths == ["/tika/preset/ocr/xml"]
    assert isinstance(found, Document)
    assert found.layout == "paged"
    blank = ocr_inputs.encoded(ocr_inputs.printed("", size=(600, 400)), kind)
    assert lost(await extract(blank, media_type)) == [("page=1", "no_text")]


async def test_a_small_and_a_damaged_image() -> None:
    small = ocr_inputs.encoded(printed("tiny", size=(199, 99), points=20), "PNG")
    assert lost(await extract(small, "image/png")) == [("page=1", "no_text")]
    damaged = ocr_inputs.encoded(printed("words"), "PNG")[:200]
    assert await extract(damaged, "image/png") == ExtractionFailure("corrupt")


async def test_pages_after_the_fiftieth_are_not_read() -> None:
    picture = printed("page", size=(400, 200), points=60)
    found = await extract(document([scan(picture)] * 51))
    assert len(by_page(found)) == 50
    assert lost(found) == [("page=51", "ocr_unreadable")]


def picture_png() -> bytes:
    return ocr_inputs.encoded(ocr_inputs.printed("Words inside the picture only."), "PNG")


def docx_with_picture() -> bytes:
    made = new_docx()
    made.add_paragraph("Words of the document itself.")
    made.add_picture(io.BytesIO(picture_png()))
    out = io.BytesIO()
    made.save(out)
    return out.getvalue()


def _with_member(package: bytes, name: str, content: bytes) -> bytes:
    out = io.BytesIO(package)
    with zipfile.ZipFile(out, "a") as archive:
        archive.writestr(name, content)
    return out.getvalue()


@pytest.mark.parametrize(
    ("media_type", "content"),
    [
        (tika_inputs.DOCX, docx_with_picture()),
        (tika_inputs.ODT, _with_member(tika_inputs.odt(), "Pictures/i.png", picture_png())),
        (tika_inputs.EMAIL, tika_inputs.mail_with("image/png", picture_png())),
    ],
    ids=["docx", "odt", "mail"],
)
async def test_no_other_route_starts_the_engine(media_type: str, content: bytes) -> None:
    sent = Recorder()
    found = await extract(content, media_type, sent=sent)
    assert sent.paths == ["/tika/xml"]
    assert isinstance(found, Document)
    assert "inside the picture" not in encode_text(found)


def encode_text(found: Document) -> str:
    return " ".join(e.text or "" for e in found.elements)


def docker_with_image() -> str:
    docker = shutil.which("docker")
    seen = docker and subprocess.run([docker, "image", "inspect", IMAGE], capture_output=True)
    if not docker or not seen or seen.returncode != 0:
        if services.in_ci():
            pytest.fail(f"the image {IMAGE} is required")
        pytest.skip(f"the image {IMAGE} is not built")
    return docker


@pytest.fixture
def small_limit(tmp_path: Path) -> Iterator[str]:
    """A stand-in of its own whose preset has one second for a document."""
    docker = docker_with_image()
    config = json.loads((ROOT / "scripts/dev/tika/tika-config.json").read_text())
    limits = config["presets"]["ocr"]["timeout-limits"]
    limits["totalTaskTimeoutMillis"] = limits["progressTimeoutMillis"] = 1000
    (tmp_path / "tika-config.json").write_text(json.dumps(config))
    tmp_path.chmod(0o755)
    name = f"brain-ocr-limit-{uuid.uuid4().hex[:8]}"
    run = [docker, "run", "--detach", "--rm", "--name", name, "--memory", "1536m", "--cpus", "2"]
    run += ["--publish", "127.0.0.1::9998", "--volume", f"{tmp_path}:/etc/tika:ro"]
    run += [IMAGE, "-c", "/etc/tika/tika-config.json"]
    subprocess.run(run, capture_output=True, check=True)
    try:
        port = subprocess.run(
            [docker, "port", name, "9998/tcp"], capture_output=True, text=True, check=True
        ).stdout.rsplit(":", 1)[1].strip()  # fmt: skip
        url = f"http://127.0.0.1:{port}"
        for _ in range(120):
            try:
                httpx.get(f"{url}/version", trust_env=False).raise_for_status()
                break
            except httpx.HTTPError:
                time.sleep(1)
        yield url
    finally:
        subprocess.run([docker, "rm", "--force", name], capture_output=True)


async def test_a_task_limit_that_is_met_costs_no_text_and_no_job(small_limit: str) -> None:
    pages: list[tuple[str, Image.Image | None]] = [text_page("The first page has text.")]
    pages += [scan(ocr_inputs.raster(language)) for language in LANGUAGES] * 4
    found = await extract(document(pages), url=small_limit)
    assert by_page(found)["page=1"] == "The first page has text."
    assert lost(found) == [("page=2-21", "ocr_unreadable")]


def test_the_image_has_the_listed_versions_of_the_packages_and_the_language_files() -> None:
    docker = docker_with_image()
    script = (
        "cd / && sha256sum /usr/share/tesseract-ocr/5/tessdata/*.traineddata && echo --- && "
        "dpkg-query --show --showformat '${Package}=${Version}\\n' 'tesseract-ocr*' | grep '=.'"
    )
    run = [docker, "run", "--rm", "--network", "none", "--entrypoint", "sh", IMAGE, "-c", script]
    out = subprocess.run(run, capture_output=True, text=True, check=True).stdout
    files, packages = out.split("---\n")
    listed = ROOT / "scripts" / "dev" / "tika-image"
    assert files.split() == (listed / "tessdata.sha256").read_text().split()
    assert sorted(packages.split()) == sorted((listed / "packages.txt").read_text().split())
