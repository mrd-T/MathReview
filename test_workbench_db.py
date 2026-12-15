"""Unit tests for MathReview Teacher Workbench SQLite persistence."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from workbench import db


class WorkbenchDBTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test_workbench.db"
        db.init_db(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_seed_and_v2_walkthrough_math(self) -> None:
        bundle = db.get_assignment_bundle("hw-06", db_path=self.db_path)
        self.assertEqual(bundle["assignment"]["title"], "几何最值 · 将军饮马")
        self.assertEqual(bundle["diagnostics"]["total_students"], 6)
        self.assertEqual(bundle["diagnostics"]["submitted_count"], 5)
        self.assertEqual(bundle["diagnostics"]["confirmed_count"], 1)
        self.assertEqual(bundle["diagnostics"]["missing_count"], 1)

        # Follow V2 walkthrough: edit student 01 step 2 from 2 -> 4
        sub01 = next(s for s in bundle["submissions"] if s["student_code"] == "01")
        self.assertEqual(sub01["total_score"], 76)
        updated = db.save_review(
            sub01["id"],
            step_scores=[4, 4, 6, 0],
            comment="认可部分推导，补充取等条件。",
            ink=[{"color": "#d04431", "pts": [[10, 10], [50, 50]]}],
            expected_version=sub01["version"],
            db_path=self.db_path,
        )
        self.assertEqual(updated["step_total"], 14)
        self.assertEqual(updated["total_score"], 78)
        self.assertEqual(updated["status"], "confirmed")
        self.assertEqual(len(updated["review_logs"]), 1)

        # Diagnostics average of confirmed (78, 100) should be 89.0
        bundle2 = db.get_assignment_bundle("hw-06", db_path=self.db_path)
        self.assertEqual(bundle2["diagnostics"]["confirmed_count"], 2)
        self.assertEqual(bundle2["diagnostics"]["avg_total"], 89.0)

        # Generate reports -> report_ready becomes True
        gen = db.generate_reports("hw-06", db_path=self.db_path)
        self.assertEqual(gen["generated_count"], 2)
        sub01_after = db.get_submission(sub01["id"], db_path=self.db_path)
        self.assertTrue(sub01_after["report_ready"])

        # Edit score again -> old report becomes stale (report_ready=False, report_stale=True)
        sub01_reedit = db.save_review(
            sub01["id"],
            step_scores=[4, 6, 6, 0],
            comment="改为 16 分。",
            ink=[],
            expected_version=sub01_after["version"],
            db_path=self.db_path,
        )
        self.assertFalse(sub01_reedit["report_ready"])
        self.assertTrue(sub01_reedit["report_stale"])

    def test_optimistic_lock_conflict(self) -> None:
        bundle = db.get_assignment_bundle("hw-06", db_path=self.db_path)
        sub01 = next(s for s in bundle["submissions"] if s["student_code"] == "01")
        with self.assertRaises(db.VersionConflictError):
            db.save_review(
                sub01["id"],
                step_scores=[4, 2, 6, 0],
                comment="stale",
                ink=[],
                expected_version=999,
                db_path=self.db_path,
            )


if __name__ == "__main__":
    unittest.main()
