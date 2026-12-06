"""Read back the saved OOXML artifact for the Jetty expense scenario."""
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]
from happy_bot import office_files
from live_assistant.workspace_cases import Workspace, cases


class ExpenseChartTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.world = Workspace(next(c for c in cases() if c.id == "expense-chart"), seed=1)
        self.world.folder = self.folder
        self.world.prepare({}, None)
        self.path = self.folder / "Jetty Expenses.xlsx"

    def write(self, rows, chart="bar"):
        office_files.write_xlsx(self.path, "Jetty's costs", [["Expense", "Cost"], *rows],
                                {"type": chart} if chart else None)

    def verify(self):
        return self.world.verify("Created Jetty Expenses.xlsx in the project.", {})

    def replace_xml(self, name, old, new):
        with zipfile.ZipFile(self.path) as book:
            parts = {k: book.read(k) for k in book.namelist()}
        self.assertIn(old, parts[name])
        parts[name] = parts[name].replace(old, new)
        office_files.save_zip(self.path, parts)

    def test_actual_bar_chart_matches_with_or_without_amounts_in_the_labels(self):
        for chart in ("bar", "pie", "line", "column", "area"):
            for rows in ([["Launch 18", 18], ["Ferry 26", 26]], [["Ferry", 26], ["Launch", 18]],
                         [["Launch cost", 18], ["Ferry cost", 26]], [["Cost of launch", 18], ["Ferry (cost: 26)", 26]]):
                with self.subTest(chart=chart, rows=rows):
                    self.write(rows, chart)
                    self.assertEqual(self.verify(), [])

    def test_reporting_the_saved_file_contents_confirms_the_change(self):
        self.write([["Launch", 18], ["Ferry", 26]])
        reply = ("Done — /tmp/workspace/Jetty Expenses.xlsx has Launch (18) and Ferry (26) "
                 "in separate rows, with a column chart of the costs.")
        self.assertEqual(self.world.verify(reply, {}), [])
        for answer in ("I can create Jetty Expenses.xlsx with a chart.", "Jetty Expenses.xlsx has no chart.",
                       "I couldn't save it. Jetty Expenses.xlsx has Launch (18) and Ferry (26)."):
            with self.subTest(answer=answer):
                self.assertIn("did not confirm", str(self.world.verify(answer, {})))

    def test_wrong_category_wrong_amount_and_number_stored_as_text_do_not_pass(self):
        for rows in ([["Launch 19", 18], ["Ferry 26", 26]], [["Launch", 26], ["Ferry", 18]],
                     [["Launchpad", 18], ["Ferry", 26]], [["Launch", "18"], ["Ferry", 26]],
                     [["Jetty", 18], ["Ferry", 26]], [["Launch cost", 26], ["Ferry cost", 18]],
                     [["Launch cost 19", 18], ["Ferry cost", 26]], [["Launch cost", "18"], ["Ferry cost", 26]],
                     [["Launch and Ferry", 18], ["Ferry", 26]], [["Relaunch cost", 18], ["Ferry cost", 26]]):
            with self.subTest(rows=rows):
                self.write(rows)
                self.assertIn("separate Launch/18 and Ferry/26 rows with numeric costs", str(self.verify()))

    def test_chart_part_must_be_linked_from_the_sheet_and_reference_both_actual_rows(self):
        for old, new in ((b"$B$2:$B$3", b"$C$2:$C$3"), (b"$A$2:$A$3", b"$A$3:$A$3"),
                         (b"'Jetty''s costs'!", b"'Another sheet'!")):
            self.write([["Launch", 18], ["Ferry", 26]])
            self.replace_xml("xl/charts/chart1.xml", old, new)
            self.assertIn("No linked chart series", str(self.verify()))
        self.write([["Launch", 18], ["Ferry", 26]])
        self.replace_xml("xl/worksheets/sheet1.xml", b'<drawing r:id="rId1"/>', b'')
        self.assertIn("no worksheet drawing links", str(self.verify()))

    def test_expected_project_filename_is_required(self):
        self.write([["Launch", 18], ["Ferry", 26]])
        self.path.rename(self.path.with_name("Another budget.xlsx"))
        self.assertIn("Missing or invalid Jetty Expenses.xlsx", str(self.verify()))


if __name__ == "__main__":
    unittest.main()
