"""Synthetic decks for slides without text and for charts (M07-19 criteria 1, 2, 3 and 5), built
here with ``python-pptx``: no file and no figure is real.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from typing import Any

import pptx
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.opc.package import Part
from pptx.opc.packuri import PackURI
from pptx.oxml import parse_xml
from pptx.oxml.ns import qn
from pptx.util import Inches

from tests.extraction.docling_inputs import _PICTURE, _saved

_TITLE_ONLY, _BLANK = 5, 6
_CHARTEX = "http://schemas.microsoft.com/office/drawing/2014/chartex"
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

SEASONS = ("Spring", "Summer")
LITRES = (310, 845)
SERIES = "Kilolitres"


def _slide(made: Any, title: str | None = None) -> Any:
    slide = made.slides.add_slide(made.slide_layouts[_BLANK if title is None else _TITLE_ONLY])
    if title is not None:
        slide.shapes.title.text = title
    return slide


def _picture(shapes: Any) -> Any:
    return shapes.add_picture(io.BytesIO(_PICTURE), Inches(1), Inches(3))


def chart(
    slide: Any,
    categories: Sequence[str] = SEASONS,
    series: Sequence[tuple[str, Sequence[int]]] = ((SERIES, LITRES),),
    *,
    title: str | None = None,
) -> Any:
    """A column chart on ``slide``; its graphic frame."""
    data = CategoryChartData()  # type: ignore[no-untyped-call]
    data.categories = list(categories)
    for name, values in series:
        data.add_series(name, list(values))  # type: ignore[no-untyped-call]
    frame = slide.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(2), Inches(6), Inches(4), data
    )
    frame.chart.has_title = title is not None
    if title is not None:
        frame.chart.chart_title.text_frame.text = title
    return frame


def without_data(frame: Any) -> None:
    """The chart keeps its plot and loses every series."""
    for series in frame.chart._chartSpace.xpath(".//c:ser"):
        series.getparent().remove(series)


def malformed(frame: Any) -> None:
    """The chart's frame names a part that the slide does not have."""
    frame._element.find(f".//{qn('c:chart')}").set(qn("r:id"), "rIdNowhere")


def points_at(frame: Any, indexes: Sequence[int]) -> None:
    """More points of the chart's one series at ``indexes``, of a declared count that holds them.
    (``python-pptx`` takes a time that grows with the square of the categories.)"""
    space = frame.chart._chartSpace
    for path, value in ((".//c:cat//c:strCache", "later"), (".//c:val//c:numCache", "7")):
        (cache,) = space.xpath(path)
        cache.find(qn("c:ptCount")).set("val", str(max(indexes) + 1))
        for index in indexes:
            point = cache.makeelement(qn("c:pt"), {"idx": str(index)})
            text = point.makeelement(qn("c:v"), {})
            text.text = value
            point.append(text)
            cache.append(point)


def waterfall(slide: Any) -> None:
    """A chart of the Office 2016 kind, as PowerPoint writes it: in ``mc:AlternateContent``."""
    values = "".join(f'<cx:pt idx="{n}">{v}</cx:pt>' for n, v in enumerate(LITRES))
    names = "".join(f'<cx:pt idx="{n}">{v}</cx:pt>' for n, v in enumerate(SEASONS))
    space = (
        f'<cx:chartSpace xmlns:cx="{_CHARTEX}"><cx:chartData><cx:data id="0">'
        f'<cx:strDim type="cat"><cx:lvl ptCount="2">{names}</cx:lvl></cx:strDim>'
        f'<cx:numDim type="val"><cx:lvl ptCount="2">{values}</cx:lvl></cx:numDim>'
        "</cx:data></cx:chartData><cx:chart><cx:plotArea><cx:plotAreaRegion>"
        f'<cx:series layoutId="waterfall"><cx:tx><cx:txData><cx:v>{SERIES}</cx:v></cx:txData>'
        '</cx:tx><cx:dataId val="0"/></cx:series>'
        "</cx:plotAreaRegion></cx:plotArea></cx:chart></cx:chartSpace>"
    )
    part = Part(
        PackURI("/ppt/charts/chartEx1.xml"),
        "application/vnd.ms-office.chartex+xml",
        slide.part.package,
        space.encode(),
    )
    relation = slide.part.relate_to(
        part, "http://schemas.microsoft.com/office/2014/relationships/chartEx"
    )
    frame = (
        f'<mc:AlternateContent xmlns:mc="{_MC}" xmlns:p="{_P}" xmlns:a="{_A}" xmlns:r="{_R}">'
        f'<mc:Choice xmlns:cx1="{_CHARTEX}" Requires="cx1"><p:graphicFrame>'
        '<p:nvGraphicFramePr><p:cNvPr id="90" name="Waterfall"/><p:cNvGraphicFramePr/><p:nvPr/>'
        '</p:nvGraphicFramePr><p:xfrm><a:off x="914400" y="914400"/>'
        '<a:ext cx="4572000" cy="2743200"/></p:xfrm>'
        f'<a:graphic><a:graphicData uri="{_CHARTEX}"><cx:chart xmlns:cx="{_CHARTEX}" '
        f'r:id="{relation}"/></a:graphicData></a:graphic></p:graphicFrame></mc:Choice>'
        "<mc:Fallback/></mc:AlternateContent>"
    )
    slide.shapes._spTree.append(parse_xml(frame.encode()))


def table_deck() -> bytes:
    """The eight slides of the table in ``docs/work/M07-19.md``."""
    made = pptx.Presentation()
    _picture(_slide(made).shapes)  # 1
    chart(_slide(made, "Cellar stock"))  # 2
    _slide(made)  # 3
    _picture(_slide(made, "Orchard map").shapes)  # 4
    noted = _slide(made)  # 5
    _picture(noted.shapes)
    frame = noted.notes_slide.notes_text_frame
    assert frame is not None
    frame.text = "Mention the ladder."
    chart(_slide(made))  # 6
    _picture(_slide(made).shapes.add_group_shape().shapes)  # 7
    _slide(made, "")  # 8
    return _saved(made)


def pictures_deck(count: int = 3) -> bytes:
    """Nothing but a picture on each slide."""
    made = pptx.Presentation()
    for _ in range(count):
        _picture(_slide(made).shapes)
    return _saved(made)


def figures_deck() -> bytes:
    """A title, then a chart alone."""
    made = pptx.Presentation()
    _slide(made, "Orchard plan")
    chart(_slide(made))
    return _saved(made)


def chart_deck(*builds: Any) -> bytes:
    """A blank slide for each of ``builds``, which puts something on it."""
    made = pptx.Presentation()
    for build in builds:
        build(_slide(made))
    return _saved(made)


# --- M07-20: the decks of the recorded ``.ppt`` answers (fixtures/tika/README.md) -----------------

BANNER = "Orchard banner on the master"
FOOTER = "Orchard footer line"


def _on_master(made: Any, text: str) -> None:
    """A text box on the slide master: made on a scratch slide, then moved."""
    slide = made.slides.add_slide(made.slide_layouts[_BLANK])
    box = slide.shapes.add_textbox(Inches(1), Inches(6.5), Inches(6), Inches(0.5))
    box.text_frame.text = text
    made.slide_master.shapes._spTree.append(box._element)
    entry = made.slides._sldIdLst[-1]
    made.part.drop_rel(entry.get(qn("r:id")))
    made.slides._sldIdLst.remove(entry)


def _footer(slide: Any) -> None:
    """The layout's footer placeholder, which LibreOffice writes as the footer of the slide."""
    (holder,) = [
        shape
        for shape in slide.slide_layout.placeholders
        if shape.placeholder_format.type == PP_PLACEHOLDER.FOOTER
    ]
    slide.shapes.clone_placeholder(holder)
    slide.placeholders[holder.placeholder_format.idx].text = FOOTER


def _words_picture_blank(made: Any) -> list[Any]:
    """A slide with a title, one with a picture alone and a blank one."""
    slides = [_slide(made, "Cellar stock"), _slide(made), _slide(made)]
    _picture(slides[1].shapes)
    return slides


def _made() -> Any:
    """A deck that names nobody: a recorded answer holds the properties of the file."""
    made = pptx.Presentation()
    made.core_properties.last_modified_by = ""
    made.core_properties.comments = ""
    return made


def master_deck() -> bytes:
    """The three slides, under a master with a text box."""
    made = _made()
    _on_master(made, BANNER)
    _words_picture_blank(made)
    return _saved(made)


def footer_deck() -> bytes:
    """The three slides, each with the footer."""
    made = _made()
    for slide in _words_picture_blank(made):
        _footer(slide)
    return _saved(made)


def chart_before_picture_deck() -> bytes:
    """A title over a chart and, last, a picture alone: Tika writes the chart's text after the
    last slide, which is the only one without text of its own."""
    made = _made()
    chart(_slide(made, "Orchard plan"))
    _picture(_slide(made).shapes)
    return _saved(made)
