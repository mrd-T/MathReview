"""API tests for MathReview 2.0 Teacher Workbench FastAPI server."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from workbench import db
from workbench.server import app


class WorkbenchAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "api_test.db"
        self._old_env = os.environ.get("MATHREVIEW_DB_PATH")
        os.environ["MATHREVIEW_DB_PATH"] = str(self.db_path)
        db.init_db(self.db_path)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("MATHREVIEW_DB_PATH", None)
        else:
            os.environ["MATHREVIEW_DB_PATH"] = self._old_env
        self._tmp.cleanup()

    def test_index_and_health(self) -> None:
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("MathReview", r.text)

        h = self.client.get("/api/health")
        self.assertEqual(h.status_code, 200)
        self.assertEqual(h.json()["status"], "ok")

    def test_review_patch_conflict_and_report_invalidation(self) -> None:
        bundle = self.client.get("/api/assignments/hw-06").json()
        sub01 = next(s for s in bundle["submissions"] if s["student_code"] == "01")

        # Valid PATCH
        res = self.client.patch(
            f"/api/submissions/{sub01['id']}/review",
            json={
                "step_scores": [4, 4, 6, 0],
                "comment": "认可部分推导",
                "ink": [{"color": "#d04431", "pts": [[10, 20], [30, 40]]}],
                "expected_version": sub01["version"],
            },
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["submission"]["total_score"], 78)
        self.assertEqual(body["bundle"]["diagnostics"]["avg_total"], 89.0)

        # Stale version -> 409 Conflict
        conflict = self.client.patch(
            f"/api/submissions/{sub01['id']}/review",
            json={
                "step_scores": [4, 6, 6, 0],
                "comment": "stale",
                "ink": [],
                "expected_version": sub01["version"],
            },
        )
        self.assertEqual(conflict.status_code, 409)

        # Generate reports -> ready
        gen = self.client.post("/api/assignments/hw-06/reports/generate")
        self.assertEqual(gen.status_code, 200)
        self.assertEqual(gen.json()["generated_count"], 2)

        # Printable student report succeeds once generated
        rep = self.client.get(f"/api/submissions/{sub01['id']}/report.html")
        self.assertEqual(rep.status_code, 200)
        self.assertIn("78", rep.text)

        # Edit score again -> old report returns 409 stale
        sub01_v2 = self.client.get(f"/api/submissions/{sub01['id']}").json()
        self.client.patch(
            f"/api/submissions/{sub01['id']}/review",
            json={
                "step_scores": [4, 6, 6, 0],
                "comment": "再调整为 16 分",
                "ink": [],
                "expected_version": sub01_v2["version"],
            },
        )
        stale_rep = self.client.get(f"/api/submissions/{sub01['id']}/report.html")
        self.assertEqual(stale_rep.status_code, 409)
        self.assertIn("失效", stale_rep.text)

        # Class CSV export includes UTF-8 BOM and confirmed scores
        csv_res = self.client.get("/api/assignments/hw-06/export.csv")
        self.assertEqual(csv_res.status_code, 200)
        self.assertTrue(csv_res.content.startswith(b"\xef\xbb\xbf"))
        self.assertIn("01 号", csv_res.text)
        self.assertIn("未交", csv_res.text)

    def test_upload_and_grade_offline_txt_and_png(self) -> None:
        txt_body = (
            "解：作点 A 关于 x 轴的对称点 A'(0, -3)。\n"
            "因为 P 在对称轴上，所以 PA = PA'，PA + PB >= A'B。\n"
            "A'B = √(6^2 + 8^2) = 10。\n"
            "当 P(9/4, 0) 为交点时取等。\n"
        ).encode("utf-8")
        res = self.client.post(
            "/api/assignments/hw-06/grade",
            files={"file": ("student07.txt", txt_body, "text/plain")},
            data={"student_code": "07", "student_name": "07 号（满分测试）", "base_score": "76", "mode": "offline"},
        )
        self.assertEqual(res.status_code, 200)
        sub = res.json()["submission"]
        self.assertEqual(sub["step_scores"], [4, 6, 6, 4])
        self.assertEqual(sub["total_score"], 96)
        self.assertEqual(sub["grading_mode"], "offline")

        # Also verify image upload serves via /api/uploads/
        tiny_png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
            b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        res_img = self.client.post(
            "/api/assignments/hw-06/grade",
            files={"file": ("sample08.png", tiny_png, "image/png")},
            data={"student_code": "08", "student_name": "08 号（图片测试）", "base_score": "70", "mode": "offline"},
        )
        self.assertEqual(res_img.status_code, 200)
        sub_img = res_img.json()["submission"]
        self.assertTrue(sub_img["image_url"].startswith("/api/uploads/"))
        img_fetch = self.client.get(sub_img["image_url"])
        self.assertEqual(img_fetch.status_code, 200)


if __name__ == "__main__":
    unittest.main()
