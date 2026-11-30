"""Writing office files with Python's standard library: a spreadsheet with an optional chart (.xlsx) and a
document from Markdown (.docx). Presentations are in office_slides.py.

Used for every office suite Happy Bot cannot work inside (office_apps.py; the Craft suite has its own
command line, office_craft.py), so the result opens in LibreOffice, Collabora, ONLYOFFICE, Nextcloud
Office, Calligra and WPS alike: Office Open XML is a zip of XML parts, written here with only the parts
those programs need.

- ``write_xlsx(path, sheet, rows, chart)``: one sheet of ``rows`` (the first row is the header; numbers
  stay numbers, everything else is text); with ``chart`` (``{"type": line|column|bar|area|pie,
  "title"}``) a chart of every numeric column against the first column, placed right of the table.
- ``write_docx(path, markdown)``: headings (#, ##, ###), paragraphs with **bold** and *italic*, bullet
  and numbered lists (drawn as indented lines, so no numbering definitions are needed) and pipe tables.

Each writer checks its input (``OfficeFileError`` says what is wrong), writes to a temporary file next to
``path`` and renames it into place, so a failure never leaves half a file. Text is XML-escaped; control
characters XML cannot hold are dropped.
"""

from __future__ import annotations

import os
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

CHART_TYPES = ("line", "column", "bar", "area", "pie")
MAX_ROWS, MAX_COLUMNS = 100_000, 200
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
DECLARATION = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


class OfficeFileError(ValueError):
    pass


def text(value: Any) -> str:
    return escape(_BAD_XML.sub("", str(value)))


def save_zip(path: Path, parts: dict[str, str | bytes]) -> None:
    """Write ``parts`` (name -> XML text, or bytes for a picture) as a zip at ``path``, atomically;
    [Content_Types].xml goes first."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".happy-bot-", suffix=path.suffix)
    os.close(handle)
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in sorted(parts, key=lambda item: item != "[Content_Types].xml"):
                archive.writestr(name, parts[name])
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def relationships(items: list[tuple[str, str, str]]) -> str:
    """A .rels part from ``(id, type suffix, target)``."""
    body = "".join(f'<Relationship Id="{ident}" Type="{NS_REL}/{kind}" Target={quoteattr(target)}/>'
                   for ident, kind, target in items)
    return f'{DECLARATION}<Relationships xmlns="{NS_PKG}">{body}</Relationships>'


def _column(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        name = chr(65 + rest) + name
    return name


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) != float("inf")


def _sheet_name(name: str) -> str:
    cleaned = re.sub(r"[\[\]:*?/\\]", " ", str(name or "")).strip().strip("'")[:31]
    return cleaned or "Sheet1"


def _checked_rows(rows: Any) -> list[list[Any]]:
    if not isinstance(rows, list) or not rows or not all(isinstance(row, list) for row in rows):
        raise OfficeFileError("rows must be a list of rows, each a list of cells; the first row is the header")
    if len(rows) > MAX_ROWS or max(len(row) for row in rows) > MAX_COLUMNS:
        raise OfficeFileError(f"at most {MAX_ROWS} rows of {MAX_COLUMNS} columns")
    return [[cell if _number(cell) else ("" if cell is None else str(cell)) for cell in row] for row in rows]


def _chart_xml(kind: str, title: str, sheet: str, rows: list[list[Any]], series: list[int]) -> str:
    last = len(rows)
    quoted = "'" + sheet.replace("'", "''") + "'"
    categories = f"{quoted}!$A$2:$A${last}"
    parts = []
    for order, column in enumerate(series):
        letter = _column(column)
        parts.append(
            f'<c:ser><c:idx val="{order}"/><c:order val="{order}"/>'
            f'<c:tx><c:strRef><c:f>{text(quoted)}!${letter}$1</c:f></c:strRef></c:tx>'
            + ('<c:marker><c:symbol val="none"/></c:marker>' if kind == "line" else "")
            + f'<c:cat><c:strRef><c:f>{text(categories)}</c:f></c:strRef></c:cat>'
            f'<c:val><c:numRef><c:f>{text(quoted)}!${letter}$2:${letter}${last}</c:f></c:numRef></c:val>'
            + ('<c:smooth val="0"/>' if kind == "line" else "") + "</c:ser>")
    axes = '<c:axId val="500000001"/><c:axId val="500000002"/>'
    if kind == "pie":
        plot = f'<c:pieChart><c:varyColors val="1"/>{parts[0]}</c:pieChart>'
        axis_parts = ""
    else:
        element = {"line": "lineChart", "area": "areaChart", "column": "barChart", "bar": "barChart"}[kind]
        direction = f'<c:barDir val="{"bar" if kind == "bar" else "col"}"/><c:grouping val="clustered"/>' \
            if element == "barChart" else '<c:grouping val="standard"/>'
        plot = f'<c:{element}>{direction}<c:varyColors val="0"/>{"".join(parts)}{axes}</c:{element}>'
        axis_parts = ('<c:catAx><c:axId val="500000001"/><c:scaling><c:orientation val="minMax"/></c:scaling>'
                      f'<c:delete val="0"/><c:axPos val="{"l" if kind == "bar" else "b"}"/>'
                      '<c:crossAx val="500000002"/></c:catAx>'
                      '<c:valAx><c:axId val="500000002"/><c:scaling><c:orientation val="minMax"/></c:scaling>'
                      f'<c:delete val="0"/><c:axPos val="{"b" if kind == "bar" else "l"}"/><c:majorGridlines/>'
                      '<c:crossAx val="500000001"/></c:valAx>')
    heading = (f'<c:title><c:tx><c:rich><a:bodyPr/><a:p><a:r><a:t>{text(title)}</a:t></a:r></a:p></c:rich></c:tx>'
               '<c:overlay val="0"/></c:title><c:autoTitleDeleted val="0"/>') if title else '<c:autoTitleDeleted val="1"/>'
    return (f'{DECLARATION}<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            f'xmlns:r="{NS_REL}"><c:chart>{heading}<c:plotArea><c:layout/>{plot}{axis_parts}</c:plotArea>'
            '<c:legend><c:legendPos val="b"/><c:overlay val="0"/></c:legend><c:plotVisOnly val="1"/></c:chart>'
            '</c:chartSpace>')


def _drawing_xml(column: int) -> str:
    return (f'{DECLARATION}<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            f'<xdr:twoCellAnchor><xdr:from><xdr:col>{column}</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>1</xdr:row>'
            f'<xdr:rowOff>0</xdr:rowOff></xdr:from><xdr:to><xdr:col>{column + 9}</xdr:col><xdr:colOff>0</xdr:colOff>'
            '<xdr:row>21</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:to><xdr:graphicFrame macro="">'
            '<xdr:nvGraphicFramePr><xdr:cNvPr id="2" name="Chart 1"/><xdr:cNvGraphicFramePr/></xdr:nvGraphicFramePr>'
            '<xdr:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/></xdr:xfrm><a:graphic>'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
            f'<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" xmlns:r="{NS_REL}" r:id="rId1"/>'
            '</a:graphicData></a:graphic></xdr:graphicFrame><xdr:clientData/></xdr:twoCellAnchor></xdr:wsDr>')


# Two cell looks: 0 plain, 1 bold (the header row). Spreadsheet programs warn about a file without styles.
STYLES = (f'{DECLARATION}<styleSheet xmlns="{NS_MAIN}"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
          '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/>'
          '</fill><fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border><left/><right/><top/>'
          '<bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
          '</cellStyleXfs><cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
          '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
          '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')


def write_xlsx(path: Path, sheet: str, rows: Any, chart: dict[str, Any] | None = None) -> dict[str, Any]:
    """Write the spreadsheet; returns ``{"rows", "columns", "chart": series count or 0}``."""
    rows = _checked_rows(rows)
    sheet = _sheet_name(sheet)
    width = max(len(row) for row in rows)
    series: list[int] = []
    if chart:
        kind = str(chart.get("type") or "line")
        if kind not in CHART_TYPES:
            raise OfficeFileError("chart type must be one of " + ", ".join(CHART_TYPES))
        if len(rows) < 2:
            raise OfficeFileError("a chart needs a header row and at least one row of data")
        series = [column for column in range(1, width)
                  if any(_number(row[column]) for row in rows[1:] if column < len(row))]
        if not series:
            raise OfficeFileError("a chart needs at least one column of numbers after the first (label) column")
        series = series[:1] if kind == "pie" else series
    cells = []
    for number, row in enumerate(rows, start=1):
        values = []
        look = ' s="1"' if number == 1 else ""
        for column, value in enumerate(row):
            reference = f"{_column(column)}{number}"
            if _number(value):
                values.append(f'<c r="{reference}"{look}><v>{value!r}</v></c>')
            elif value != "":
                values.append(f'<c r="{reference}"{look} t="inlineStr"><is><t xml:space="preserve">{text(value)}</t></is></c>')
        cells.append(f'<row r="{number}">{"".join(values)}</row>')
    drawing = '<drawing r:id="rId1"/>' if series else ""
    parts = {
        "[Content_Types].xml": (
            f'{DECLARATION}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            + ('<Override PartName="/xl/drawings/drawing1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/>'
               '<Override PartName="/xl/charts/chart1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.chart+xml"/>'
               if series else "") + "</Types>"),
        "_rels/.rels": relationships([("rId1", "officeDocument", "xl/workbook.xml")]),
        "xl/workbook.xml": (f'{DECLARATION}<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL}"><sheets>'
                            f'<sheet name={quoteattr(sheet)} sheetId="1" r:id="rId1"/></sheets></workbook>'),
        "xl/_rels/workbook.xml.rels": relationships([("rId1", "worksheet", "worksheets/sheet1.xml"),
                                                     ("rId2", "styles", "styles.xml")]),
        "xl/styles.xml": STYLES,
        "xl/worksheets/sheet1.xml": (f'{DECLARATION}<worksheet xmlns="{NS_MAIN}" xmlns:r="{NS_REL}">'
                                     f'<sheetData>{"".join(cells)}</sheetData>{drawing}</worksheet>'),
    }
    if series:
        parts["xl/worksheets/_rels/sheet1.xml.rels"] = relationships([("rId1", "drawing", "../drawings/drawing1.xml")])
        parts["xl/drawings/drawing1.xml"] = _drawing_xml(width + 1)
        parts["xl/drawings/_rels/drawing1.xml.rels"] = relationships([("rId1", "chart", "../charts/chart1.xml")])
        parts["xl/charts/chart1.xml"] = _chart_xml(str(chart.get("type") or "line"), str(chart.get("title") or ""),
                                                   sheet, rows, series)
    save_zip(path, parts)
    return {"rows": len(rows), "columns": width, "chart": len(series)}


NS_WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_INLINE = re.compile(r"(\*\*[^*]+\*\*|\*[^*]+\*)")


def _runs(line: str, bold: bool = False, size: int = 0) -> str:
    runs = []
    for piece in _INLINE.split(line):
        if not piece:
            continue
        strong, emphasis = bold or piece.startswith("**"), piece.startswith("*") and not piece.startswith("**")
        piece = piece.strip("*") if strong and piece.startswith("**") or emphasis else piece
        look = ("<w:b/>" if strong else "") + ("<w:i/>" if emphasis else "") + (f'<w:sz w:val="{size}"/>' if size else "")
        runs.append(f'<w:r>{f"<w:rPr>{look}</w:rPr>" if look else ""}<w:t xml:space="preserve">{text(piece)}</w:t></w:r>')
    return "".join(runs)


def _paragraph(body: str, spacing_after: int = 120, indent: int = 0) -> str:
    look = f'<w:spacing w:after="{spacing_after}"/>' + (f'<w:ind w:left="{indent}" w:hanging="280"/>' if indent else "")
    return f"<w:p><w:pPr>{look}</w:pPr>{body}</w:p>"


def _table(lines: list[str]) -> str:
    rows = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in lines
            if not re.fullmatch(r"\s*\|?\s*:?-{2,}.*", line)]
    border = "".join(f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="999999"/>'
                     for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
    body = "".join("<w:tr>" + "".join(f'<w:tc><w:p>{_runs(cell, bold=number == 0)}</w:p></w:tc>' for cell in row) + "</w:tr>"
                   for number, row in enumerate(rows))
    return f'<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/><w:tblBorders>{border}</w:tblBorders></w:tblPr>{body}</w:tbl>' \
           + _paragraph("")


def write_docx(path: Path, markdown: str) -> dict[str, Any]:
    """Write the document; returns ``{"paragraphs", "tables"}``."""
    if not isinstance(markdown, str) or not markdown.strip():
        raise OfficeFileError("the document needs some text")
    blocks, tables, lines = [], 0, markdown.replace("\r\n", "\n").split("\n")
    index = 0
    while index < len(lines):
        line = lines[index].rstrip()
        if line.lstrip().startswith("|"):
            block = []
            while index < len(lines) and lines[index].lstrip().startswith("|"):
                block.append(lines[index])
                index += 1
            blocks.append(_table(block))
            tables += 1
            continue
        heading = re.match(r"^(#{1,3})\s+(.*)$", line)
        bullet = re.match(r"^\s*[-*+]\s+(.*)$", line)
        numbered = re.match(r"^\s*(\d+)[.)]\s+(.*)$", line)
        if heading:
            size = {1: 36, 2: 30, 3: 26}[len(heading.group(1))]
            blocks.append(_paragraph(_runs(heading.group(2), bold=True, size=size), 160))
        elif bullet:
            blocks.append(_paragraph(_runs("•\t" + bullet.group(1)), 60, 560))
        elif numbered:
            blocks.append(_paragraph(_runs(f"{numbered.group(1)}.\t{numbered.group(2)}"), 60, 560))
        elif line.strip():
            blocks.append(_paragraph(_runs(line.strip())))
        index += 1
    parts = {
        "[Content_Types].xml": (
            f'{DECLARATION}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>"),
        "_rels/.rels": relationships([("rId1", "officeDocument", "word/document.xml")]),
        "word/document.xml": (f'{DECLARATION}<w:document xmlns:w="{NS_WORD}" xmlns:r="{NS_REL}"><w:body>'
                              f'{"".join(blocks)}<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
                              '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="708" '
                              'w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>'),
    }
    save_zip(path, parts)
    return {"paragraphs": len(blocks) - tables, "tables": tables}
