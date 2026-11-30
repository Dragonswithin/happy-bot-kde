"""Currency exchange rates for Happy Bot's calculations: how old they are, and keeping them fresh.

Conversions run in qalc (libqalculate), which ships rates with the package (``/usr/share/qalculate``)
and can fetch newer ones itself (``qalc -e``: the European Central Bank's daily rates and its community
feed for about 170 currencies, written to ``$XDG_DATA_HOME/qalculate``). Happy Bot never asks qalc to fetch on
its own (calculations pass ``update exchange rates 0``); instead ``refresh_if_old`` updates them only when a
currency question comes in and the user's copy is more than ``MAX_AGE_HOURS`` old, and never under
"local only" (the maintainer's choice, 2026-11-30: no background traffic). ``rates_date`` is the date the
rates are for, so every currency answer can say it. ``is_currency`` tells a currency question by its
codes (``USD``, any code in qalc's rate list) or symbols. Nothing here raises: a failed refresh leaves the
older rates in use, and the answer still names their date.
"""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

MAX_AGE_HOURS = 24
REFRESH_TIMEOUT = 60
BUNDLED = Path("/usr/share/qalculate")
SYMBOLS = "$€£¥₹₩₽₺₪₫฿₴₦₱"
QALC_FIXED = ["-defaults", "-s", "update exchange rates 0"]  # qalc's own settings ignored; it never fetches


def user_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "qalculate"


def _rates_file() -> Path:
    mine = user_dir() / "rates.json"
    return mine if mine.is_file() else BUNDLED / "rates.json"


def rates_date() -> str:
    """The date the rates in use are for ("2026-11-29"), or "" when unknown."""
    try:
        return str(json.loads(_rates_file().read_text(encoding="utf-8")).get("date") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def age_hours(now: float | None = None) -> float:
    """Hours since the user's rates were fetched; infinite when only the bundled ones exist."""
    try:
        return ((now or time.time()) - (user_dir() / "rates.json").stat().st_mtime) / 3600
    except OSError:
        return float("inf")


@functools.lru_cache(maxsize=1)
def _codes() -> frozenset[str]:
    try:
        rates = json.loads((BUNDLED / "rates.json").read_text(encoding="utf-8"))
        return frozenset(code.upper() for code in rates.get("eur", {}) if len(code) == 3 and code.isalpha()) | {"EUR"}
    except (OSError, ValueError, AttributeError):
        return frozenset({"USD", "EUR", "GBP", "JPY", "CAD", "AUD", "CHF", "CNY", "INR", "MXN"})


def is_currency(text: str) -> bool:
    """Whether a calculation involves money: a currency code (any case) or a currency symbol."""
    return any(symbol in text for symbol in SYMBOLS) or any(
        word.upper() in _codes() for word in re.findall(r"(?<![A-Za-z])[A-Za-z]{3}(?![A-Za-z])", text))


def refresh_if_old(local_only: bool) -> str:
    """Fetch newer rates when the user's are over ``MAX_AGE_HOURS`` old; a note when they could not be."""
    if age_hours() <= MAX_AGE_HOURS:
        return ""
    if local_only:
        return "Newer exchange rates were not fetched: Local only is on."
    qalc = shutil.which("qalc")
    if not qalc:
        return ""
    try:
        done = subprocess.run([qalc, *QALC_FIXED, "-e", "1"], capture_output=True, text=True,
                              timeout=REFRESH_TIMEOUT, stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "Newer exchange rates could not be fetched."
    return "" if done.returncode == 0 and age_hours() <= MAX_AGE_HOURS else "Newer exchange rates could not be fetched."
