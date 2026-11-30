"""What a photo search asks for, in Happy Bot's own photo search (photo_index.py): dates and words.

Without a picture model the index knows each photo's date, place name, camera and file path, so a
question such as "photos from Paris in July 2023" or "beach videos last summer" becomes:

- ``ranges``: date spans ``[start, end)`` as ISO dates, any of which may match: a year ("2023"), a month
  with its year ("July 2023"), a season with its year ("summer 2023": June to August; "winter 2023":
  January, February and December of 2023, northern seasons), and "today", "yesterday", "this/last
  week", "this/last month", "this/last year" counted from ``today``;
- ``months``: months of any year, for a month or season named without one ("photos from July"; "may"
  counts as a month only before a year, since it is usually the verb);
- ``video``: True when it asks for videos ("video", "clips"); otherwise None (photos and videos);
- ``words``: everything else that is not a filler word (``FILLER``), each matched against the start of a
  word in the photo's place, camera, folders and file name ("paris", "iphone", "hawaii").

``words_of`` is the one normalisation both sides use: lower case, accents removed, split on anything
that is not a letter or digit, so "Île-de-France" and "ile de france" match. Pure functions, no state.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass, field

MONTHS = {name: n for n, names in enumerate((("january", "jan"), ("february", "feb"), ("march", "mar"),
                                             ("april", "apr"), ("may",), ("june", "jun"), ("july", "jul"),
                                             ("august", "aug"), ("september", "sep", "sept"),
                                             ("october", "oct"), ("november", "nov"), ("december", "dec")), 1)
          for name in names}
SEASONS = {"spring": (3, 4, 5), "summer": (6, 7, 8), "autumn": (9, 10, 11), "fall": (9, 10, 11),
           "winter": (1, 2, 12)}
VIDEO_WORDS = frozenset({"video", "videos", "movie", "movies", "clip", "clips", "film", "films"})
FILLER = frozenset({
    "photo", "photos", "picture", "pictures", "pic", "pics", "image", "images", "shot", "shots", "snap", "snaps",
    "of", "from", "in", "at", "on", "to", "by", "taken", "with", "my", "me", "our", "us", "we", "i", "show", "find",
    "search", "get", "the", "a", "an", "and", "or", "during", "near", "around", "all", "some", "any", "that",
    "these", "those", "were", "was", "when", "where", "had", "have", "this", "last", "past",
})


@dataclass
class PhotoQuery:
    ranges: list[tuple[str, str]] = field(default_factory=list)
    months: set[int] = field(default_factory=set)
    video: bool | None = None
    words: list[str] = field(default_factory=list)


def words_of(text: str) -> list[str]:
    plain = "".join(c for c in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(c))
    return re.findall(r"[^\W_]+", plain.lower())


def _month_span(year: int, month: int) -> tuple[str, str]:
    end = dt.date(year + (month == 12), month % 12 + 1, 1)
    return dt.date(year, month, 1).isoformat(), end.isoformat()


def _year(token: str, today: dt.date) -> int | None:
    return int(token) if token.isdigit() and len(token) == 4 and 1900 <= int(token) <= today.year + 1 else None


def _relative(which: str, unit: str, today: dt.date) -> tuple[str, str]:
    back = which == "last"
    if unit == "week":
        start = today - dt.timedelta(days=today.weekday() + (7 if back else 0))
        return start.isoformat(), (start + dt.timedelta(days=7)).isoformat()
    if unit == "month":
        year, month = (today.year - (today.month == 1), (today.month - 2) % 12 + 1) if back else (today.year, today.month)
        return _month_span(year, month)
    year = today.year - back
    return f"{year}-01-01", f"{year + 1}-01-01"


def parse(text: str, today: dt.date) -> PhotoQuery:
    tokens = words_of(text)
    query = PhotoQuery()
    n = 0
    while n < len(tokens):
        token, following = tokens[n], tokens[n + 1] if n + 1 < len(tokens) else ""
        year_after = _year(following, today)
        if token in ("today", "yesterday"):
            day = today - dt.timedelta(days=token == "yesterday")
            query.ranges.append((day.isoformat(), (day + dt.timedelta(days=1)).isoformat()))
        elif token in ("this", "last", "past") and following in ("week", "month", "year"):
            query.ranges.append(_relative("this" if token == "this" else "last", following, today))
            n += 1
        elif token in MONTHS or token in SEASONS:
            months = (MONTHS[token],) if token in MONTHS else SEASONS[token]
            if token == "may" and year_after is None:  # "may" alone is too often the verb
                n += 1
                continue
            if year_after is not None:
                query.ranges.extend(_month_span(year_after, month) for month in months)
                n += 1
            else:
                query.months.update(months)
        elif _year(token, today) is not None:
            year = int(token)
            query.ranges.append((f"{year}-01-01", f"{year + 1}-01-01"))
        elif token in VIDEO_WORDS:
            query.video = True
        elif token not in FILLER:
            query.words.append(token)
        n += 1
    return query
