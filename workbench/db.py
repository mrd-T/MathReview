"""SQLite persistence and demo seed data for MathReview Teacher Workbench."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from utils.config import ROOT_DIR

DEFAULT_DB_PATH = ROOT_DIR / "data" / "workbench.db"
UPLOAD_DIR = ROOT_DIR / "data" / "workbench_uploads"


class VersionConflictError(Exception):
    """Raised when a review submission uses a stale version number."""


def get_db_path() -> Path:
    env_path = os.getenv("MATHREVIEW_DB_PATH")
    return Path(env_path) if env_path else DEFAULT_DB_PATH


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path | None = None, seed: bool = True) -> Path:
    path = db_path or get_db_path()
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with _connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS assignments (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                subject TEXT NOT NULL,
                class_name TEXT NOT NULL,
                question_text TEXT NOT NULL,
                explain_text TEXT NOT NULL,
                rubric_json TEXT NOT NULL,
                base_full_score INTEGER NOT NULL DEFAULT 80,
                total_full_score INTEGER NOT NULL DEFAULT 100,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                assignment_id TEXT NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
                student_code TEXT NOT NULL,
                student_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending_review',
                base_score INTEGER NOT NULL DEFAULT 0,
                step_scores_json TEXT NOT NULL,
                step_lines_json TEXT NOT NULL,
                step_statuses_json TEXT NOT NULL,
                comment TEXT NOT NULL DEFAULT '',
                ink_json TEXT NOT NULL DEFAULT '[]',
                image_path TEXT NOT NULL DEFAULT '',
                ocr_text TEXT NOT NULL DEFAULT '',
                grading_mode TEXT NOT NULL DEFAULT 'seed',
                grading_meta_json TEXT NOT NULL DEFAULT '{}',
                version INTEGER NOT NULL DEFAULT 1,
                report_version INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                UNIQUE(assignment_id, student_code)
            );

            CREATE TABLE IF NOT EXISTS review_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
                old_scores_json TEXT NOT NULL,
                new_scores_json TEXT NOT NULL,
                old_comment TEXT NOT NULL,
                new_comment TEXT NOT NULL,
                version INTEGER NOT NULL,
                operator TEXT NOT NULL DEFAULT 'teacher',
                created_at TEXT NOT NULL
            );
            """
        )
        if seed:
            row = conn.execute("SELECT COUNT(*) AS c FROM assignments").fetchone()
            if row["c"] == 0:
                _seed_demo_assignment(conn)
    return path


def _seed_demo_assignment(conn: sqlite3.Connection) -> None:
    now = _now_iso()
    rubric = [
        {"id": 1, "label": "作关于直线的对称点", "note": "对称点坐标正确", "max_score": 4},
        {"id": 2, "label": "说明路径等长", "note": "检查是否交代 P 在对称轴上", "max_score": 6},
        {"id": 3, "label": "计算两点距离", "note": "核对横纵坐标差和根号", "max_score": 6},
        {"id": 4, "label": "验证等号成立", "note": "交点是否能使路径最短", "max_score": 4},
    ]
    conn.execute(
        """
        INSERT INTO assignments (
            id, title, subject, class_name, question_text, explain_text,
            rubric_json, base_full_score, total_full_score, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "hw-06",
            "几何最值 · 将军饮马",
            "数学 · 第 6 次作业",
            "八年级（2）班",
            "已知 A(0, 3)、B(6, 5)，点 P 在 x 轴上移动。求 PA + PB 的最小值，并说明理由。",
            "将 A 关于 x 轴对称到 A′(0, −3)。因 P 在对称轴上，PA = PA′。由三角形两边之和不小于第三边，PA′ + PB ≥ A′B = √(6² + 8²) = 10。当 P 为线段 A′B 与 x 轴交点 (9/4, 0) 时取等。",
            json.dumps(rubric, ensure_ascii=False),
            80,
            100,
            now,
        ),
    )

    seeds = [
        (
            "01",
            "01 号（匿名）",
            "pending_review",
            64,
            [4, 2, 6, 0],
            ["作 A′(0, −3)", "PA = PA′，所以 PA + PB ≥ A′B", "A′B = √(6² + 8²) = 10", "答：最小值为 10"],
            ["ok", "check", "ok", "bad"],
            "补充最短路径的取等条件，说明 P 为线段 A′B 与 x 轴交点。",
            1,
            0,
        ),
        (
            "02",
            "02 号（匿名）",
            "confirmed",
            80,
            [4, 6, 6, 4],
            ["作 A′(0, −3)", "P 在对称轴上，PA = PA′，和 ≥ A′B", "A′B = √100 = 10", "P(9/4, 0) 在线段上，取等"],
            ["ok", "ok", "ok", "ok"],
            "论证完整，步骤清晰，保持规范书写。",
            1,
            1,
        ),
        (
            "03",
            "03 号（匿名）",
            "pending_review",
            48,
            [4, 6, 0, 0],
            ["A′(0, −3)", "由轴对称，PA + PB ≥ A′B", "A′B = √(6² + 2²)", "未写"],
            ["ok", "ok", "bad", "bad"],
            "检查纵坐标差的符号：5 − (−3) = 8，不是 2。",
            1,
            0,
        ),
        (
            "04",
            "04 号（匿名）",
            "pending_review",
            56,
            [4, 6, 6, 0],
            ["A′(0, −3)", "由轴对称，PA + PB ≥ A′B", "A′B = √100 = 10", "未写"],
            ["ok", "ok", "ok", "bad"],
            "计算正确，但需要补充交点 P 的位置并验证取等。",
            1,
            0,
        ),
        (
            "05",
            "05 号（匿名）",
            "pending_review",
            40,
            [4, 0, 0, 0],
            ["A′(0, −3)", "未写", "未写", "未写"],
            ["ok", "bad", "bad", "bad"],
            "补充路径等长的理由，再结合两点间距离公式求解。",
            1,
            0,
        ),
        (
            "06",
            "06 号（未交）",
            "missing",
            0,
            [0, 0, 0, 0],
            ["未提交", "未提交", "未提交", "未提交"],
            ["bad", "bad", "bad", "bad"],
            "",
            1,
            0,
        ),
    ]

    for (
        code,
        name,
        status,
        base_score,
        scores,
        lines,
        statuses,
        comment,
        version,
        report_version,
    ) in seeds:
        conn.execute(
            """
            INSERT INTO submissions (
                assignment_id, student_code, student_name, status, base_score,
                step_scores_json, step_lines_json, step_statuses_json,
                comment, ink_json, image_path, ocr_text, grading_mode,
                grading_meta_json, version, report_version, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', '', '', 'seed', '{}', ?, ?, ?)
            """,
            (
                "hw-06",
                code,
                name,
                status,
                base_score,
                json.dumps(scores),
                json.dumps(lines, ensure_ascii=False),
                json.dumps(statuses),
                comment,
                version,
                report_version,
                now,
            ),
        )


def reset_demo_data(db_path: Path | None = None) -> dict[str, Any]:
    path = db_path or get_db_path()
    with _connect(path) as conn:
        conn.execute("DELETE FROM review_logs")
        conn.execute("DELETE FROM submissions")
        conn.execute("DELETE FROM assignments")
        _seed_demo_assignment(conn)
    return get_assignment_bundle("hw-06", db_path=path)


def _row_to_assignment(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "subject": row["subject"],
        "class_name": row["class_name"],
        "question_text": row["question_text"],
        "explain_text": row["explain_text"],
        "rubric": json.loads(row["rubric_json"]),
        "base_full_score": row["base_full_score"],
        "total_full_score": row["total_full_score"],
        "created_at": row["created_at"],
    }


def _row_to_submission(row: sqlite3.Row) -> dict[str, Any]:
    step_scores = json.loads(row["step_scores_json"])
    step_total = sum(step_scores)
    total_score = row["base_score"] + step_total if row["status"] != "missing" else 0
    return {
        "id": row["id"],
        "assignment_id": row["assignment_id"],
        "student_code": row["student_code"],
        "student_name": row["student_name"],
        "status": row["status"],
        "base_score": row["base_score"],
        "step_scores": step_scores,
        "step_total": step_total,
        "total_score": total_score,
        "step_lines": json.loads(row["step_lines_json"]),
        "step_statuses": json.loads(row["step_statuses_json"]),
        "comment": row["comment"],
        "ink": json.loads(row["ink_json"]),
        "image_path": row["image_path"],
        "image_url": f"/api/uploads/{Path(row['image_path']).name}" if row["image_path"] else "",
        "ocr_text": row["ocr_text"],
        "grading_mode": row["grading_mode"],
        "grading_meta": json.loads(row["grading_meta_json"]),
        "version": row["version"],
        "report_version": row["report_version"],
        "report_ready": row["status"] == "confirmed" and row["report_version"] == row["version"],
        "report_stale": row["status"] == "confirmed" and row["report_version"] > 0 and row["report_version"] < row["version"],
        "updated_at": row["updated_at"],
    }


def compute_diagnostics(assignment: dict[str, Any], submissions: list[dict[str, Any]]) -> dict[str, Any]:
    rubric = assignment["rubric"]
    submitted = [s for s in submissions if s["status"] != "missing"]
    confirmed = [s for s in submitted if s["status"] == "confirmed"]
    pending = [s for s in submitted if s["status"] != "confirmed"]
    missing = [s for s in submissions if s["status"] == "missing"]

    avg_total = (
        round(sum(s["total_score"] for s in confirmed) / len(confirmed), 1)
        if confirmed
        else None
    )
    avg_step_total = (
        round(sum(s["step_total"] for s in confirmed) / len(confirmed), 1)
        if confirmed
        else None
    )

    step_stats = []
    for idx, r in enumerate(rubric):
        max_score = r["max_score"]
        if confirmed and max_score > 0:
            rate = round(
                100.0 * sum(s["step_scores"][idx] for s in confirmed) / (len(confirmed) * max_score),
                1,
            )
            lost_count = sum(1 for s in confirmed if s["step_scores"][idx] < max_score)
        else:
            rate = 0.0
            lost_count = 0
        step_stats.append(
            {
                "id": r["id"],
                "label": r["label"],
                "max_score": max_score,
                "rate": rate,
                "lost_count": lost_count,
            }
        )

    weakest = min(step_stats, key=lambda x: x["rate"]) if (confirmed and step_stats) else None
    return {
        "total_students": len(submissions),
        "submitted_count": len(submitted),
        "confirmed_count": len(confirmed),
        "pending_count": len(pending),
        "missing_count": len(missing),
        "report_pending_count": sum(1 for s in confirmed if not s["report_ready"]),
        "avg_total": avg_total,
        "avg_step_total": avg_step_total,
        "step_stats": step_stats,
        "weakest_step": weakest,
    }


def get_assignment_bundle(assignment_id: str = "hw-06", db_path: Path | None = None) -> dict[str, Any]:
    with _connect(db_path) as conn:
        a_row = conn.execute("SELECT * FROM assignments WHERE id = ?", (assignment_id,)).fetchone()
        if not a_row:
            raise KeyError(f"Assignment not found: {assignment_id}")
        assignment = _row_to_assignment(a_row)
        s_rows = conn.execute(
            "SELECT * FROM submissions WHERE assignment_id = ? ORDER BY student_code ASC",
            (assignment_id,),
        ).fetchall()
        submissions = [_row_to_submission(r) for r in s_rows]
    return {
        "assignment": assignment,
        "submissions": submissions,
        "diagnostics": compute_diagnostics(assignment, submissions),
    }


def get_submission(submission_id: int, db_path: Path | None = None) -> dict[str, Any]:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
        if not row:
            raise KeyError(f"Submission not found: {submission_id}")
        logs = conn.execute(
            "SELECT * FROM review_logs WHERE submission_id = ? ORDER BY id DESC LIMIT 10",
            (submission_id,),
        ).fetchall()
        sub = _row_to_submission(row)
        sub["review_logs"] = [
            {
                "id": l["id"],
                "old_scores": json.loads(l["old_scores_json"]),
                "new_scores": json.loads(l["new_scores_json"]),
                "old_comment": l["old_comment"],
                "new_comment": l["new_comment"],
                "version": l["version"],
                "operator": l["operator"],
                "created_at": l["created_at"],
            }
            for l in logs
        ]
        return sub


def save_review(
    submission_id: int,
    *,
    step_scores: list[int],
    comment: str,
    ink: list[dict[str, Any]],
    expected_version: int,
    operator: str = "teacher",
    db_path: Path | None = None,
) -> dict[str, Any]:
    now = _now_iso()
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
        if not row:
            raise KeyError(f"Submission not found: {submission_id}")
        if row["version"] != expected_version:
            raise VersionConflictError(
                f"Version conflict: expected {expected_version}, current {row['version']}"
            )
        a_row = conn.execute("SELECT rubric_json FROM assignments WHERE id = ?", (row["assignment_id"],)).fetchone()
        rubric = json.loads(a_row["rubric_json"])
        if len(step_scores) != len(rubric):
            raise ValueError(f"Expected {len(rubric)} step scores, got {len(step_scores)}")
        for score, r in zip(step_scores, rubric):
            if not isinstance(score, int) or score < 0 or score > r["max_score"]:
                raise ValueError(f"Invalid score {score} for {r['label']} (0..{r['max_score']})")

        old_scores = json.loads(row["step_scores_json"])
        old_comment = row["comment"]
        scores_or_comment_changed = (old_scores != step_scores) or (old_comment != comment)
        new_version = row["version"] + 1
        # Keep report_version unchanged if scores/comment changed -> marks old report stale!
        new_report_version = row["report_version"] if scores_or_comment_changed else row["report_version"]

        statuses = [
            "ok" if sc == r["max_score"] else ("check" if sc > 0 else "bad")
            for sc, r in zip(step_scores, rubric)
        ]

        conn.execute(
            """
            UPDATE submissions
            SET status = 'confirmed',
                step_scores_json = ?,
                step_statuses_json = ?,
                comment = ?,
                ink_json = ?,
                version = ?,
                report_version = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                json.dumps(step_scores),
                json.dumps(statuses),
                comment,
                json.dumps(ink),
                new_version,
                new_report_version,
                now,
                submission_id,
            ),
        )
        conn.execute(
            """
            INSERT INTO review_logs (
                submission_id, old_scores_json, new_scores_json,
                old_comment, new_comment, version, operator, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                submission_id,
                json.dumps(old_scores),
                json.dumps(step_scores),
                old_comment,
                comment,
                new_version,
                operator,
                now,
            ),
        )
    return get_submission(submission_id, db_path=db_path)


def generate_reports(assignment_id: str = "hw-06", db_path: Path | None = None) -> dict[str, Any]:
    now = _now_iso()
    with _connect(db_path) as conn:
        cur = conn.execute(
            """
            UPDATE submissions
            SET report_version = version, updated_at = ?
            WHERE assignment_id = ? AND status = 'confirmed'
            """,
            (now, assignment_id),
        )
        updated = cur.rowcount
    bundle = get_assignment_bundle(assignment_id, db_path=db_path)
    bundle["generated_count"] = updated
    return bundle


def create_or_update_graded_submission(
    *,
    assignment_id: str,
    student_code: str,
    student_name: str,
    base_score: int,
    step_scores: list[int],
    step_lines: list[str],
    step_statuses: list[str],
    comment: str,
    image_path: str,
    ocr_text: str,
    grading_mode: str,
    grading_meta: dict[str, Any],
    db_path: Path | None = None,
) -> dict[str, Any]:
    now = _now_iso()
    with _connect(db_path) as conn:
        existing = conn.execute(
            "SELECT id, version FROM submissions WHERE assignment_id = ? AND student_code = ?",
            (assignment_id, student_code),
        ).fetchone()
        if existing:
            sub_id = existing["id"]
            conn.execute(
                """
                UPDATE submissions
                SET student_name = ?, status = 'pending_review', base_score = ?,
                    step_scores_json = ?, step_lines_json = ?, step_statuses_json = ?,
                    comment = ?, ink_json = '[]', image_path = ?, ocr_text = ?,
                    grading_mode = ?, grading_meta_json = ?,
                    version = ?, report_version = 0, updated_at = ?
                WHERE id = ?
                """,
                (
                    student_name,
                    base_score,
                    json.dumps(step_scores),
                    json.dumps(step_lines, ensure_ascii=False),
                    json.dumps(step_statuses),
                    comment,
                    image_path,
                    ocr_text,
                    grading_mode,
                    json.dumps(grading_meta, ensure_ascii=False),
                    existing["version"] + 1,
                    now,
                    sub_id,
                ),
            )
        else:
            cur = conn.execute(
                """
                INSERT INTO submissions (
                    assignment_id, student_code, student_name, status, base_score,
                    step_scores_json, step_lines_json, step_statuses_json,
                    comment, ink_json, image_path, ocr_text, grading_mode,
                    grading_meta_json, version, report_version, updated_at
                ) VALUES (?, ?, ?, 'pending_review', ?, ?, ?, ?, ?, '[]', ?, ?, ?, ?, 1, 0, ?)
                """,
                (
                    assignment_id,
                    student_code,
                    student_name,
                    base_score,
                    json.dumps(step_scores),
                    json.dumps(step_lines, ensure_ascii=False),
                    json.dumps(step_statuses),
                    comment,
                    image_path,
                    ocr_text,
                    grading_mode,
                    json.dumps(grading_meta, ensure_ascii=False),
                    now,
                ),
            )
            sub_id = cur.lastrowid
    return get_submission(int(sub_id), db_path=db_path)
