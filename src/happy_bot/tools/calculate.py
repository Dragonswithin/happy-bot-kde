"""``calculate``: exact maths, units, currency, percentages, dates and time zones for the AI.

A language model works sums out in its head and gets them wrong; this tool computes them. The system
prompt tells the model to use it for every calculation and to quote its result. It tries, in order:

- the search bar's own exact answers (quick_answers.py): percentages ("17.5% of 2340"), date arithmetic
  ("3 weeks from friday", "days until 2026-12-25") and the time elsewhere ("time in Tokyo"), which qalc
  would misread;
- then the bar's converter for "<number> <unit> to|in <unit>" (qalc reads "in" as inches);
- then qalc (libqalculate) for anything else it understands: arithmetic, functions, statistics, units,
  number bases, currency (the maintainer chose everything qalc does, 2026-11-30). It runs with its default
  settings (``exchange_rates.QALC_FIXED``: the user's qalc configuration cannot change the answer or make
  it stop to ask a question), never fetches rates itself, and stops after ``TIME_LIMIT_MS``.

The result says how qalc read the expression ("(17.5 × percent) × (2340 USD)"), because qalc reads almost
any word as a unit ("friday" became femto-rad-days): the model is told to check the reading matches what
was meant. An error, or a warning that leaves no answer (division by zero), is a tool failure with
qalc's own words. A currency calculation first refreshes stale rates (exchange_rates.py, not under Local
only) and always names the rates' date. ``read``: nothing changes, and only a currency refresh uses the
network.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from typing import Any

from .. import exchange_rates, quick_answers
from .registry import RISK_READ, Tool, ToolFailure, object_schema

TIME_LIMIT_MS = 3000
PRECISION = 16
_RATES_WARNING = re.compile(r"since the exchange rates last were updated", re.IGNORECASE)


def _qalc(expression: str, money: bool = False) -> tuple[str, str, list[str]]:
    """``(reading, result, warnings)`` from qalc; ToolFailure on an error or no answer. Money is shown with
    two decimals."""
    qalc = shutil.which("qalc")
    if not qalc:
        raise ToolFailure("qalc (libqalculate) is not installed, so this cannot be calculated exactly")
    try:
        decimals = ["-s", "min decimals 2", "-s", "max decimals 2"] if money else []
        done = subprocess.run([qalc, *exchange_rates.QALC_FIXED, "-s", f"precision {PRECISION}", *decimals,
                               "-m", str(TIME_LIMIT_MS), expression], capture_output=True, text=True,
                              timeout=TIME_LIMIT_MS / 1000 + 5, stdin=subprocess.DEVNULL, check=False)
    except subprocess.TimeoutExpired as error:
        raise ToolFailure("the calculation took too long") from error
    except OSError as error:
        raise ToolFailure(f"qalc could not run: {error}") from error
    lines = [line.strip() for line in (done.stdout + "\n" + done.stderr).splitlines() if line.strip()]
    errors = [line.removeprefix("error:").strip() for line in lines if line.startswith("error:")]
    warnings = [line.removeprefix("warning:").strip() for line in lines
                if line.startswith("warning:") and not _RATES_WARNING.search(line)]
    answers = [line for line in lines if not line.startswith(("error:", "warning:"))]
    if errors or not answers:
        raise ToolFailure("qalc could not calculate that: " + ("; ".join(errors) or "no answer"))
    final = answers[-1]
    match = re.match(r"^(.*?)\s+(=|≈)\s+(.*)$", final)
    reading, sign, result = (match.group(1), match.group(2), match.group(3)) if match else ("", "=", final)
    if reading.replace(" ", "") == result.replace(" ", "") and warnings:
        raise ToolFailure("no result: " + "; ".join(warnings))  # 1 / 0 = 1 / 0
    return reading, ("≈ " if sign == "≈" else "") + result, warnings


def calculate(arguments: dict[str, Any], local_only: bool = False) -> str:
    expression = " ".join(str(arguments.get("expression") or "").split())
    if not expression:
        raise ToolFailure("give the calculation, such as \"17.5% of 2340\" or \"100 USD to EUR\"")
    if len(expression) > 500:
        raise ToolFailure("that expression is too long")
    for exact in (quick_answers.percentage, quick_answers.date_answer, quick_answers.world_time):
        found = exact(expression)
        if found:
            return f"Result: {found[0]}\n({found[1]})"
    money = exchange_rates.is_currency(expression)
    note = exchange_rates.refresh_if_old(local_only) if money else ""
    # "<n> <unit> to|in <unit>": the bar's converter, which reads "in" as "into" (to qalc it is inches).
    converted = quick_answers.convert(expression)
    if converted is not None:
        lines = [f"Result: {quick_answers.money(converted) if money else converted}", f"({expression})"]
        if money:
            date = exchange_rates.rates_date()
            lines.append(f"Exchange rates of {date}." if date else "The exchange rates' date is unknown.")
        return "\n".join([*lines, *([note] if note else [])])
    reading, result, warnings = _qalc(expression, money)
    lines = [f"Result: {result}"]
    if reading:
        lines.append(f"qalc read it as: {reading}. If that is not what was meant, rephrase it.")
    lines += [f"Warning: {warning}" for warning in warnings]
    if money:
        date = exchange_rates.rates_date()
        lines.append(f"Exchange rates of {date}." if date else "The exchange rates' date is unknown.")
    if note:
        lines.append(note)
    return "\n".join(lines)


def calculate_tools(local_only: bool = False) -> list[Tool]:
    return [Tool(
        "calculate", "Calculate exactly: arithmetic, percentages, functions and statistics, unit and currency "
        "conversions, number bases, date arithmetic (\"3 weeks from friday\") and the time in another place. "
        "Use it for every calculation instead of working it out yourself; quote its result, and check how it read "
        "the expression. Currency answers name the exchange rates' date.",
        object_schema({"expression": {"type": "string", "description": "Such as \"17.5% * 2340 USD to EUR\", "
                                      "\"sqrt(2) * 5 m to ft\", \"mean(3, 5, 10)\", \"days until 2026-12-25\""}},
                      ["expression"]),
        RISK_READ, lambda arguments: calculate(arguments, local_only),
        summarize=lambda a: f"Calculate {a.get('expression', '')}")]
