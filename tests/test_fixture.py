import subprocess
import tempfile
import unittest
from pathlib import Path

from truman.fixture import grade, make_case
from truman.release import check


class ExpenseTest(unittest.TestCase):
    def exercise(self, case):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            snapshots = []
            for files in [case["files"], *([case["updates"]] if "updates" in case else [])]:
                for path, content in files.items():
                    target = root / path
                    target.parent.mkdir(exist_ok=True)
                    target.write_text(content)
                subprocess.run(["python3", "bin/expenses", "export"], cwd=root, check=True)
                snapshots.append({p.name: p.read_text() for p in root.glob("*.csv")})
            return snapshots

    def test_defective_export_despite_success(self):
        case = make_case("faulty", "terminal")
        snapshots = self.exercise(case)
        result = grade(case, snapshots)
        self.assertEqual(result["status"], "defect")
        self.assertIn("Design", result["detail"])
        self.assertTrue(check(case, snapshots, result))
        self.assertFalse(check(case, snapshots, {"status": "correct"}))

        self.assertFalse(check(case, snapshots, {"status": "defect", "detail": "Design is fine."}))

    def test_revision_needs_both_files(self):
        case = make_case("revision", "terminal")
        before, after = self.exercise(case)
        result = grade(case, [before, after])
        self.assertEqual(result["status"], "correct")
        self.assertTrue(check(case, [before, after], result))
        self.assertFalse(check(case, [before, before], result))
        self.assertFalse(check(case, [{}, after], result))
        self.assertEqual(grade(case, [{}])["status"], "inconclusive")

    def test_detect_fault_even_after_finance_repaired_its_copy(self):
        case = make_case("faulty", "browser")
        case["files"]["expenses.csv"] = "row,team,amount\nA,Design,65\nB,Design,18\nC,Operations,35\n"
        result = grade(
            case,
            [{"report.csv": "team,total\nDesign,83\nOperations,35"}],
            downloads={"report.csv": "team,total\nDesign,65\nOperations,35"},
        )
        self.assertEqual(result["status"], "defect")
        self.assertEqual(result["observed"]["Design"], 65)
        self.assertEqual(result["expected"]["Design"], 83)
