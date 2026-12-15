import unittest
from unittest.mock import patch
from analysis_class import summarize


class ReviewTest(unittest.TestCase):
    def test_class(self):
        def paper(score):
            return {"grade_results": [{"qid": 1, "full_score": 10, "score": score}]}
        self.assertEqual(summarize([paper(n) for n in [0, 5, 10, None, 15]]),
                         [[1, 3, "50.0%", "33.3%", 1, 1]])
        self.assertEqual(summarize([]), [])

    def test_ocr_failure(self):
        from utils import call_ocr
        with patch.object(call_ocr, "is_ocr_mock", return_value=False), \
             patch.object(call_ocr, "_baidu_handwriting_sync", side_effect=TimeoutError):
            with self.assertRaises(RuntimeError):
                call_ocr.recognize("example.png")

    def test_math(self):
        from utils.grading import grade_objective
        for a, b in [
            ("2x+3x", "5x"),
            ("300cm", "3m"),
            ("250cm", "2.5m"),
            ("1.2kg", "1200g"),
            ("1m+50cm", "1.5m"),
            ("sqrt(8)", "2*sqrt(2)"),
        ]:
            self.assertTrue(grade_objective(a, b, "formula").is_correct, f"expected {a} == {b}")
        for a, b in [
            ("1", "2"),
            ("2.5g", "2.5m"),
            ("1m", "1g"),
            ("100cm", "1g"),
            ("2.5", "2.5m"),
        ]:
            self.assertFalse(grade_objective(a, b, "formula").is_correct, f"expected {a} != {b}")

