"""Writing a presentation (.pptx) with Python's standard library, for the office suites Happy Bot cannot work
inside (office_apps.py; the Craft suite's DeckCraft is driven by office_craft.py instead).

``write_pptx(path, slides)`` takes ``[{"title", "points": [text, ...], "picture": path}]``: the first slide is
a title slide (its points are the subtitle lines), the others a title with bullet points. A slide with a
``picture`` (PNG, JPEG or GIF; ``picture_kind``) shows it beside its points, or filling the slide under the
title when it has none, scaled to keep its proportions (``picture_box``, the same places office_craft.py
gives DeckCraft); the picture is copied into the file. Pictures are checked by the caller
(tools/office_tools.py). A PowerPoint file needs a
slide master, a layout and a theme even when every slide draws its own text boxes, so this writes the
smallest set every suite in office_apps.py opens: one plain theme (``THEME``, a white background with
the Calibri fonts), one master, one blank layout, and one part per slide whose two text boxes are placed
in EMUs on a 16:9 page (``WIDTH`` by ``HEIGHT``). Charts on slides are left to DeckCraft. The zip is
written atomically by office_files.py ``save_zip``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .office_files import DECLARATION, NS_REL, OfficeFileError, relationships, save_zip, text

WIDTH, HEIGHT = 12192000, 6858000  # 16:9, in EMUs (914,400 a inch); 960 by 540 points
EMU_PER_POINT = 12700
# Where a slide's parts go, in points on the 960 x 540 page: [x, y, width, height].
POINTS_BESIDE_PICTURE = (54, 126, 420, 360)
PICTURE_BESIDE_POINTS = (500, 126, 406, 360)
PICTURE_ALONE = (54, 126, 852, 360)
PICTURE_TYPES = {"png": "image/png", "jpeg": "image/jpeg", "gif": "image/gif"}
MAX_SLIDES = 200
NS_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_TREE_START = ('<p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
               '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/>'
               '<a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>')
_TREE_END = "</p:spTree></p:cSld>"
_ROOT = f'xmlns:a="{NS_A}" xmlns:r="{NS_REL}" xmlns:p="{NS_P}"'
_COLOURS = (("dk1", "000000"), ("lt1", "FFFFFF"), ("dk2", "1F2937"), ("lt2", "E5E7EB"), ("accent1", "2563EB"),
            ("accent2", "16A34A"), ("accent3", "EA580C"), ("accent4", "9333EA"), ("accent5", "0891B2"),
            ("accent6", "DB2777"), ("hlink", "2563EB"), ("folHlink", "7C3AED"))
_FILLS = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>' * 3
_LINES = '<a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>' * 3
THEME = (f'{DECLARATION}<a:theme xmlns:a="{NS_A}" name="Happy Bot"><a:themeElements><a:clrScheme name="Happy Bot">'
         + "".join(f"<a:{name}><a:srgbClr val=\"{value}\"/></a:{name}>" for name, value in _COLOURS)
         + '</a:clrScheme><a:fontScheme name="Happy Bot"><a:majorFont><a:latin typeface="Calibri"/><a:ea typeface=""/>'
         '<a:cs typeface=""/></a:majorFont><a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/>'
         f'</a:minorFont></a:fontScheme><a:fmtScheme name="Happy Bot"><a:fillStyleLst>{_FILLS}</a:fillStyleLst>'
         f'<a:lnStyleLst>{_LINES}</a:lnStyleLst><a:effectStyleLst>' + "<a:effectStyle><a:effectLst/></a:effectStyle>" * 3
         + f'</a:effectStyleLst><a:bgFillStyleLst>{_FILLS}</a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>')


def _box(ident: int, name: str, rect: tuple[int, int, int, int], paragraphs: list[str], size: int, bold: bool,
         bullets: bool, placeholder: str = "") -> str:
    """A text box, or with ``placeholder`` ("ctrTitle", "title") the slide's title, which outlines and
    screen readers name the slide by."""
    x, y, cx, cy = rect
    body = "".join(
        "<a:p>" + (f'<a:pPr marL="342900" indent="-342900"><a:buChar char="•"/></a:pPr>' if bullets else "")
        + f'<a:r><a:rPr lang="en-US" sz="{size}" b="{1 if bold else 0}" dirty="0"/><a:t>{text(line)}</a:t></a:r></a:p>'
        for line in paragraphs) or "<a:p/>"
    shape = (f'<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="{placeholder}"/></p:nvPr>'
             if placeholder else '<p:cNvSpPr txBox="1"/><p:nvPr/>')
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{ident}" name={_quote(name)}/>{shape}</p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/></p:spPr>'
            f'<p:txBody><a:bodyPr wrap="square"><a:normAutofit/></a:bodyPr><a:lstStyle/>{body}</p:txBody></p:sp>')


def picture_kind(data: bytes) -> str:
    """"png", "jpeg" or "gif" from the file's first bytes, else ""."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8"):
        return "jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return ""


def picture_size(data: bytes) -> tuple[int, int]:
    """A PNG, JPEG or GIF's width and height in pixels; (0, 0) when they cannot be read."""
    kind = picture_kind(data)
    if kind == "png" and len(data) >= 24:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if kind == "gif" and len(data) >= 10:
        return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
    index = 2
    while kind == "jpeg" and index + 9 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        length = int.from_bytes(data[index + 2:index + 4], "big")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return int.from_bytes(data[index + 7:index + 9], "big"), int.from_bytes(data[index + 5:index + 7], "big")
        index += 2 + length
    return 0, 0


def picture_box(size: tuple[int, int], beside_points: bool) -> tuple[int, int, int, int]:
    """Where the picture goes, in points: the largest box of its proportions in its area, centred."""
    x, y, width, height = PICTURE_BESIDE_POINTS if beside_points else PICTURE_ALONE
    if size[0] <= 0 or size[1] <= 0:
        return x, y, width, height
    scale = min(width / size[0], height / size[1])
    shown = round(size[0] * scale), round(size[1] * scale)
    return x + (width - shown[0]) // 2, y + (height - shown[1]) // 2, shown[0], shown[1]


def _emu(box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    return tuple(value * EMU_PER_POINT for value in box)  # type: ignore[return-value]


def _picture(ident: int, box: tuple[int, int, int, int]) -> str:
    x, y, cx, cy = _emu(box)
    return (f'<p:pic><p:nvPicPr><p:cNvPr id="{ident}" name="Picture"/><p:cNvPicPr><a:picLocks noChangeAspect="1"/>'
            '</p:cNvPicPr><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="rId2"/><a:stretch><a:fillRect/></a:stretch>'
            f'</p:blipFill><p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>')


def _quote(value: str) -> str:
    return '"' + text(value).replace('"', "&quot;") + '"'


def _slide(number: int, slide: dict[str, Any], picture: bytes | None = None) -> str:
    title, points = str(slide.get("title") or ""), [str(point) for point in slide.get("points") or []]
    margin = 685800
    if picture is not None:
        shapes = _box(2, "Title", (margin, 365000, WIDTH - 2 * margin, 1100000), [title], 3600, True, False,
                      "ctrTitle" if number == 1 else "title")
        if points:
            shapes += _box(3, "Content", _emu(POINTS_BESIDE_PICTURE), points, 2400, False, number != 1)
        shapes += _picture(4, picture_box(picture_size(picture), bool(points)))
    elif number == 1:
        shapes = (_box(2, "Title", (margin, 2130000, WIDTH - 2 * margin, 1470000), [title], 4400, True, False, "ctrTitle")
                  + _box(3, "Subtitle", (margin, 3700000, WIDTH - 2 * margin, 1500000), points, 2400, False, False))
    else:
        shapes = (_box(2, "Title", (margin, 365000, WIDTH - 2 * margin, 1100000), [title], 3600, True, False, "title")
                  + _box(3, "Content", (margin, 1600000, WIDTH - 2 * margin, HEIGHT - 2100000), points, 2400, False, True))
    return f"{DECLARATION}<p:sld {_ROOT}>{_TREE_START}{shapes}{_TREE_END}<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>"


def write_pptx(path: Path, slides: Any) -> dict[str, Any]:
    """Write the presentation; returns ``{"slides"}``."""
    if not isinstance(slides, list) or not slides or not all(isinstance(slide, dict) for slide in slides):
        raise OfficeFileError('slides must be a list of {"title", "points": [...]}')
    if len(slides) > MAX_SLIDES:
        raise OfficeFileError(f"at most {MAX_SLIDES} slides")
    for slide in slides:
        if not isinstance(slide.get("points", []), list):
            raise OfficeFileError("each slide's points must be a list of text")
    count = len(slides)
    pictures: dict[int, tuple[bytes, str]] = {}
    for number, slide in enumerate(slides, start=1):
        if slide.get("picture"):
            data = Path(str(slide["picture"])).read_bytes()
            kind = picture_kind(data)
            if not kind:
                raise OfficeFileError("slide pictures must be PNG, JPEG or GIF")
            pictures[number] = (data, kind)
    slide_types = "".join(f'<Override PartName="/ppt/slides/slide{n}.xml" ContentType="application/vnd.openxmlformats-'
                          'officedocument.presentationml.slide+xml"/>' for n in range(1, count + 1))
    parts = {
        "[Content_Types].xml": (
            f'{DECLARATION}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            + "".join(f'<Default Extension="{kind}" ContentType="{PICTURE_TYPES[kind]}"/>'
                      for kind in sorted({kind for _data, kind in pictures.values()}))
            + '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
            '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
            '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
            '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
            f"{slide_types}</Types>"),
        "_rels/.rels": relationships([("rId1", "officeDocument", "ppt/presentation.xml")]),
        "ppt/presentation.xml": (
            f'{DECLARATION}<p:presentation {_ROOT}><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/>'
            '</p:sldMasterIdLst><p:sldIdLst>'
            + "".join(f'<p:sldId id="{255 + n}" r:id="rId{n + 2}"/>' for n in range(1, count + 1))
            + f'</p:sldIdLst><p:sldSz cx="{WIDTH}" cy="{HEIGHT}"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>'),
        "ppt/_rels/presentation.xml.rels": relationships(
            [("rId1", "slideMaster", "slideMasters/slideMaster1.xml"), ("rId2", "theme", "theme/theme1.xml")]
            + [(f"rId{n + 2}", "slide", f"slides/slide{n}.xml") for n in range(1, count + 1)]),
        "ppt/slideMasters/slideMaster1.xml": (
            f'{DECLARATION}<p:sldMaster {_ROOT}><p:cSld><p:bg><p:bgRef idx="1001"><a:schemeClr val="bg1"/></p:bgRef></p:bg>'
            + _TREE_START.removeprefix("<p:cSld>") + _TREE_END
            + '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" '
            'accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
            '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst></p:sldMaster>'),
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": relationships(
            [("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml"), ("rId2", "theme", "../theme/theme1.xml")]),
        "ppt/slideLayouts/slideLayout1.xml": (
            f'{DECLARATION}<p:sldLayout {_ROOT} type="blank" preserve="1">{_TREE_START.replace("<p:cSld>", "<p:cSld name=\"Blank\">")}'
            f'{_TREE_END}<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'),
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": relationships([("rId1", "slideMaster", "../slideMasters/slideMaster1.xml")]),
        "ppt/theme/theme1.xml": THEME,
    }
    for number, slide in enumerate(slides, start=1):
        picture = pictures.get(number)
        parts[f"ppt/slides/slide{number}.xml"] = _slide(number, slide, picture[0] if picture else None)
        links = [("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml")]
        if picture:
            parts[f"ppt/media/image{number}.{picture[1]}"] = picture[0]
            links.append(("rId2", "image", f"../media/image{number}.{picture[1]}"))
        parts[f"ppt/slides/_rels/slide{number}.xml.rels"] = relationships(links)
    save_zip(path, parts)
    return {"slides": count}
