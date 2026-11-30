"""Exact calculations for the AI (src/happy_bot/tools/calculate.py) and currency rates (src/happy_bot/exchange_rates.py).

qalc is faked (its output lines are given) except in the one test marked for a real qalc; rates live in a temporary
XDG_DATA_HOME. Covered: the bar's exact answers come first (percentages, dates, conversions with "in"); qalc runs
with fixed settings, never fetching, and its reading is reported; errors and answerless warnings fail; money has two
decimals and names the rates' date; rates are refreshed only when a currency question finds them over a day old,
never under Local only; and the bar shows money the same way."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import exchange_rates, quick_answers  # noqa: E402
from happy_bot.tools import calculate as calc  # noqa: E402
from happy_bot.tools.registry import ToolFailure  # noqa: E402


class RatesCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        patcher = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.data)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def keep_rates(self, date: str, hours_old: float) -> None:
        folder = self.data / "qalculate"
        folder.mkdir(exist_ok=True)
        path = folder / "rates.json"
        path.write_text(json.dumps({"date": date, "eur": {"usd": 1.1}}))
        stamp = time.time() - hours_old * 3600
        os.utime(path, (stamp, stamp))


class ExchangeRateTest(RatesCase):
    def test_the_rates_date_and_age(self):
        self.keep_rates("2026-11-29", 2)
        self.assertEqual(exchange_rates.rates_date(), "2026-11-29")
        self.assertAlmostEqual(exchange_rates.age_hours(), 2, delta=0.1)

    def test_currency_questions_are_recognised(self):
        for text in ("100 USD to EUR", "100 usd in eur", "€5 + €3", "1250 JPY to USD"):
            self.assertTrue(exchange_rates.is_currency(text), text)
        for text in ("5 km to miles", "2+2", "mean(3, 5, 10)", "days until friday"):
            self.assertFalse(exchange_rates.is_currency(text), text)

    def test_rates_are_refreshed_only_when_old_and_never_under_local_only(self):
        ran = []
        with mock.patch.object(exchange_rates.shutil, "which", return_value="/usr/bin/qalc"), \
                mock.patch.object(exchange_rates.subprocess, "run",
                                  side_effect=lambda command, **_: ran.append(command) or self.keep_rates("2026-11-30", 0)
                                  or SimpleNamespace(returncode=0)):
            self.keep_rates("2026-11-29", 3)
            self.assertEqual(exchange_rates.refresh_if_old(False), "")  # fresh enough: nothing fetched
            self.keep_rates("2026-11-28", 30)
            self.assertIn("Local only is on", exchange_rates.refresh_if_old(True))
            self.assertEqual(ran, [])
            self.assertEqual(exchange_rates.refresh_if_old(False), "")
        self.assertEqual(ran, [["/usr/bin/qalc", *exchange_rates.QALC_FIXED, "-e", "1"]])
        self.assertEqual(exchange_rates.rates_date(), "2026-11-30")


def qalc_says(*lines: str):
    return mock.patch.object(calc.subprocess, "run", return_value=SimpleNamespace(stdout="\n".join(lines), stderr=""))


class CalculateTest(RatesCase):
    def setUp(self):
        super().setUp()
        self.keep_rates("2026-11-29", 1)
        patcher = mock.patch.object(calc.shutil, "which", return_value="/usr/bin/qalc")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_exact_answers_come_first(self):
        self.assertEqual(calc.calculate({"expression": "17.5% of 2340"}), "Result: 409.5\n(17.5% of 2340)")
        self.assertTrue(calc.calculate({"expression": "days until 2099-01-01"}).startswith("Result: "))

    def test_qalc_runs_with_fixed_settings_and_its_reading_is_shown(self):
        with qalc_says("mean([3  5  10]) = 6") as run:
            text = calc.calculate({"expression": "mean(3, 5, 10)"})
        self.assertEqual(text.splitlines()[:2], ["Result: 6", "qalc read it as: mean([3  5  10]). If that is not what "
                                                 "was meant, rephrase it."])
        command = run.call_args.args[0]
        self.assertEqual(command[1:4], exchange_rates.QALC_FIXED)
        self.assertNotIn("-e", command)

    def test_money_has_two_decimals_and_the_rates_date(self):
        with qalc_says("warning: It has been 62 days since the exchange rates last were updated.",
                       "(17.5 × percent) × (2340 USD) ≈ €373.73") as run:
            text = calc.calculate({"expression": "17.5% * 2340 USD to EUR"})
        self.assertIn("Result: ≈ €373.73", text)
        self.assertIn("Exchange rates of 2026-11-29.", text)
        self.assertNotIn("62 days", text)  # Happy Bot names the date itself
        self.assertIn("max decimals 2", run.call_args.args[0])
        with mock.patch.object(quick_answers, "_qalc", return_value="91.26585744"):
            self.assertIn("Result: 91.27 eur", calc.calculate({"expression": "100 usd in eur"}))

    def test_errors_and_answerless_warnings_fail(self):
        with qalc_says('error: "p" is not a valid variable/function/unit.', "3 apples = 3 apples"):
            with self.assertRaisesRegex(ToolFailure, "not a valid variable"):
                calc.calculate({"expression": "3 apples"})
        with qalc_says("warning: Division by zero.", "1 / 0 = 1 / 0"):
            with self.assertRaisesRegex(ToolFailure, "no result: Division by zero"):
                calc.calculate({"expression": "1/0"})
        with self.assertRaisesRegex(ToolFailure, "give the calculation"):
            calc.calculate({"expression": " "})

    def test_the_bar_shows_money_the_same_way(self):
        with mock.patch.object(quick_answers, "_qalc", return_value="91.26585744"):
            found = quick_answers.answer("100 usd in eur")
        self.assertEqual((found["title"], found["subtitle"]), ("91.27 eur", "100 usd in eur · exchange rates of 2026-11-29"))

    @unittest.skipUnless(shutil.which("qalc"), "qalc is not installed")
    def test_a_real_qalc(self):
        with mock.patch.object(exchange_rates, "refresh_if_old", return_value=""):
            self.assertIn("Result: 34", calc.calculate({"expression": "0x1F + 3"}))
            self.assertIn("Exchange rates of", calc.calculate({"expression": "10 USD to EUR"}))


if __name__ == "__main__":
    unittest.main()
