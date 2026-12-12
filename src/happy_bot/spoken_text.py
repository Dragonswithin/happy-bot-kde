"""Turn a reply's Markdown into plain sentences for reading aloud.

``read_aloud.Reader.start`` passes every text it speaks through ``speakable``, so the Read aloud button
(TranscriptEntry.qml, ``POST /speech/read``) and hands-free answers (``hands_free``) both sound like speech
instead of a voice reading ``**``, ``-``, ``#`` and whole web addresses aloud. Pure text in, text out; no
state, no I/O.

What it does, line by line and then within lines:

- A fenced code block becomes one sentence, ``CODE_NOTE``: code is for the screen, and a voice reading it
  symbol by symbol is not useful.
- Headings, list items, block quotes and table rows lose their markers; each becomes its own sentence
  (a full stop is added when the line ends without punctuation) so the voice pauses where the eye would.
  A numbered item keeps its number ("2. Open the file." reads as "2. Open the file."). Table separator rows
  and horizontal rules are dropped, and a table row's cells are joined with commas.
- Emphasis (``**``, ``__``, ``*``, ``_``, ``~~``), inline code backticks and HTML tags are removed and their
  text kept. A link or picture is read as its text; a bare web address as its site name ("example.com").
  Backslash escapes are undone. Underscores inside words (``file_name``) are kept.
- Paragraphs are separated by blank lines, which both speech engines treat as a pause.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

CODE_NOTE = "There is code on screen."

_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_RULE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^\s*(?:[-*+]|•)\s+(?:\[[ xX]\]\s+)?")
_NUMBERED = re.compile(r"^\s*(\d+)[.)]\s+")
_QUOTE = re.compile(r"^\s*(?:>\s?)+")
_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_AUTOLINK = re.compile(r"<(https?://[^>\s]+)>")
_URL = re.compile(r"\bhttps?://[^\s)\]>]*[^\s)\]>.,;:!?'\"]")  # trailing punctuation ends the sentence, not the address
_TAG = re.compile(r"</?[A-Za-z][^>]*>")
_STRONG = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
_STRIKE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_STAR = re.compile(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])")
_UNDERSCORE = re.compile(r"(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])")
_CODE = re.compile(r"`+([^`]*)`+")
_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|~>])")
_ENDS_SENTENCE = re.compile(r"[.!?:;…]['\")\]]*$")


def _site(match: re.Match) -> str:
    host = urlsplit(match.group(0)).hostname or ""
    return host.removeprefix("www.") or "a link"


def _inline(text: str) -> str:
    # An escaped mark is a literal character: hide it from the patterns below, then put it back.
    text = _ESCAPE.sub(lambda match: chr(0xF0000 + ord(match.group(1))), text)
    text = _IMAGE.sub(r"\1", text)
    text = _LINK.sub(r"\1", text)
    text = _AUTOLINK.sub(r"\1", text)
    text = _URL.sub(_site, text)
    text = _TAG.sub("", text)
    text = _CODE.sub(r"\1", text)
    for pattern in (_STRONG, _STRIKE):
        text = pattern.sub(lambda match: match.group(match.lastindex), text)
    text = _STAR.sub(r"\1", text)
    text = _UNDERSCORE.sub(r"\1", text)
    text = re.sub("[\U000F0000-\U000F007F]", lambda match: chr(ord(match.group(0)) - 0xF0000), text)
    return re.sub(r"[ \t]+", " ", text).strip()


def _sentence(text: str) -> str:
    return text if not text or _ENDS_SENTENCE.search(text) else text + "."


def speakable(markdown: str) -> str:
    """The text of ``markdown`` as it should be spoken; see the module header for each rule."""
    paragraphs: list[list[str]] = [[]]
    fence = ""
    for line in markdown.replace("\r\n", "\n").split("\n"):
        opening = _FENCE.match(line)
        if fence:
            if opening and line.strip().startswith(fence):
                fence = ""
            continue
        if opening:
            fence = opening.group(1)
            paragraphs.append([CODE_NOTE])
            paragraphs.append([])
            continue
        if not line.strip():
            paragraphs.append([])
            continue
        if _RULE.match(line) or _TABLE_SEPARATOR.match(line):
            continue
        if heading := _HEADING.match(line):
            paragraphs.append([_sentence(_inline(heading.group(1)))])
            paragraphs.append([])
            continue
        line = _QUOTE.sub("", line)
        if line.strip().startswith("|") or line.count("|") >= 2:
            cells = [_inline(cell) for cell in line.strip().strip("|").split("|")]
            paragraphs[-1].append(_sentence(", ".join(cell for cell in cells if cell)))
            continue
        if numbered := _NUMBERED.match(line):
            paragraphs[-1].append(_sentence(f"{numbered.group(1)}. {_inline(line[numbered.end():])}"))
            continue
        if bullet := _BULLET.match(line):
            paragraphs[-1].append(_sentence(_inline(line[bullet.end():])))
            continue
        paragraphs[-1].append(_inline(line))
    spoken = [" ".join(part for part in paragraph if part) for paragraph in paragraphs]
    return "\n\n".join(text for text in spoken if text)
