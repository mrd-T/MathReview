"""Single-paper grading bridge for MathReview Teacher Workbench (Live OCR+DeepSeek / Offline)."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from utils import call_llm, call_ocr
from utils.config import is_llm_mock, is_ocr_mock

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def _build_rubric_prompt(assignment: dict[str, Any], student_text: str) -> str:
    rubric_lines = "\n".join(
        f"- 步骤{r['id']}（满分 {r['max_score']} 分）：{r['label']}（核查要点：{r['note']}）"
        for r in assignment["rubric"]
    )
    return f"""你是一位严谨的初中数学阅卷教师。请根据题目、标准解析和采分点，对学生的手写识别文本进行分步评分。

【题目】
{assignment['question_text']}

【标准解析】
{assignment['explain_text']}

【采分点】
{rubric_lines}

【学生作答识别文本】
{student_text}

【输出要求】
严格输出合法 JSON，不要输出任何额外解释或 Markdown 围栏，字段如下：
{{
  "step_scores": [整数数组，长度与采分点数量一致，每项在 0 到该步满分之间],
  "step_lines": [字符串数组，摘录学生作答中对应每一步的原文片段；若未写或无法识别，填 "未识别到对应步骤"],
  "step_statuses": [字符串数组，每项只能是 "ok"（满分认可）、"check"（部分得分或识别存疑待教师核对）、"bad"（0分或明显错误）],
  "comment": "不超过 80 字的中文订正建议，指出主要失分点与改进方向"
}}
"""


def _sanitize_grading_result(
    raw: dict[str, Any], rubric: list[dict[str, Any]]
) -> tuple[list[int], list[str], list[str], str]:
    n = len(rubric)
    raw_scores = raw.get("step_scores") if isinstance(raw.get("step_scores"), list) else []
    raw_lines = raw.get("step_lines") if isinstance(raw.get("step_lines"), list) else []
    raw_statuses = raw.get("step_statuses") if isinstance(raw.get("step_statuses"), list) else []

    scores: list[int] = []
    lines: list[str] = []
    statuses: list[str] = []

    for i, r in enumerate(rubric):
        max_sc = int(r["max_score"])
        try:
            sc = int(round(float(raw_scores[i]))) if i < len(raw_scores) else 0
        except (TypeError, ValueError):
            sc = 0
        sc = max(0, min(max_sc, sc))
        scores.append(sc)

        line = str(raw_lines[i]).strip() if i < len(raw_lines) and raw_lines[i] else "未识别到对应步骤"
        lines.append(line)

        st = str(raw_statuses[i]).strip().lower() if i < len(raw_statuses) else ""
        if st not in ("ok", "check", "bad"):
            st = "ok" if sc == max_sc else ("check" if sc > 0 else "bad")
        statuses.append(st)

    comment = str(raw.get("comment") or "").strip() or "请对照标准解析核对失分步骤，补全推导依据。"
    return scores, lines, statuses, comment


def _offline_grade_text(assignment: dict[str, Any], student_text: str) -> dict[str, Any]:
    """Deterministic local rubric matcher for offline demo mode."""
    rubric = assignment["rubric"]
    text = student_text.strip()
    compact = re.sub(r"\s+", "", text)
    lines_src = [ln.strip() for ln in text.splitlines() if ln.strip()]

    def find_line(patterns: list[str]) -> str:
        for ln in lines_src:
            c = re.sub(r"\s+", "", ln)
            if any(re.search(p, c, re.IGNORECASE) for p in patterns):
                return ln
        return ""

    # Step 1: symmetric point A'(0, -3)
    l1 = find_line([r"A['′]", r"\(0[,，][-−]3\)", r"对称点"])
    s1 = rubric[0]["max_score"] if l1 else 0
    st1 = "ok" if s1 == rubric[0]["max_score"] else "bad"

    # Step 2: PA = PA' and triangle inequality
    l2 = find_line([r"PA=PA", r"对称轴", r"A['′]B", r"两边之和"])
    if re.search(r"对称轴", compact) and re.search(r"PA=PA", compact, re.IGNORECASE):
        s2, st2 = rubric[1]["max_score"], "ok"
    elif l2:
        s2, st2 = max(1, rubric[1]["max_score"] // 2), "check"
    else:
        s2, st2 = 0, "bad"

    # Step 3: distance = 10
    l3 = find_line([r"10", r"100", r"6\^?2.*8\^?2", r"36.*64"])
    if re.search(r"=10|最小值.*10|√100", compact):
        s3, st3 = rubric[2]["max_score"], "ok"
    elif l3:
        s3, st3 = max(1, rubric[2]["max_score"] // 2), "check"
    else:
        s3, st3 = 0, "bad"

    # Step 4: equality condition P(9/4, 0)
    l4 = find_line([r"9/4", r"2\.25", r"交点", r"取等"])
    if re.search(r"9/4|2\.25", compact) and re.search(r"交点|线段|取等", compact):
        s4, st4 = rubric[3]["max_score"], "ok"
    elif l4:
        s4, st4 = max(1, rubric[3]["max_score"] // 2), "check"
    else:
        s4, st4 = 0, "bad"

    scores = [s1, s2, s3, s4][: len(rubric)]
    step_lines = [
        l1 or "未识别到对称点坐标",
        l2 or "未写路径等长推导",
        l3 or "未写距离计算过程",
        l4 or "未写取等条件与 P 点位置",
    ][: len(rubric)]
    statuses = [st1, st2, st3, st4][: len(rubric)]

    missing_labels = [
        rubric[i]["label"] for i in range(len(rubric)) if scores[i] < rubric[i]["max_score"]
    ]
    if not missing_labels:
        comment = "四步推导完整，计算准确，取等条件交代清楚。"
    else:
        comment = f"离线规则初评完成，建议重点复核：{'、'.join(missing_labels)}。"

    return {
        "step_scores": scores,
        "step_lines": step_lines,
        "step_statuses": statuses,
        "comment": comment,
    }


def grade_uploaded_submission(
    assignment: dict[str, Any],
    file_path: Path,
    original_filename: str,
    mode: str = "auto",
) -> dict[str, Any]:
    """Grade an uploaded image or text file in live or offline mode."""
    t0 = time.perf_counter()
    ext = file_path.suffix.lower()
    is_image = ext in IMAGE_EXTS

    live_ready = not (is_llm_mock() or (is_image and is_ocr_mock()))
    if mode == "live":
        if not live_ready:
            raise RuntimeError(
                "当前未配置完整的联网密钥（需在 .env 中设置 DEEPSEEK_API_KEY/DOUBAO_API_KEY 以及百度 OCR 密钥），无法使用联网真批模式。"
            )
        use_live = True
    elif mode == "offline":
        use_live = False
    else:
        use_live = live_ready

    if is_image:
        if use_live:
            ocr_text = call_ocr.recognize(file_path)
            ocr_provider = "baidu_handwriting"
        else:
            ocr_text = (
                "解：作点 A 关于 x 轴的对称点 A′(0, -3)。\n"
                "因为 P 在 x 轴上，所以 PA = PA′，PA + PB >= A′B。\n"
                "A′B = √(6² + 8²) = √100 = 10。\n"
                "答：最小值为 10。"
            )
            ocr_provider = "offline_sample_ocr"
    else:
        ocr_text = file_path.read_text(encoding="utf-8", errors="replace").strip()
        ocr_provider = "text_input"

    if not ocr_text:
        raise RuntimeError("未能从上传文件中提取到有效作答文本，请检查图片清晰度或文件内容。")

    if use_live:
        prompt = _build_rubric_prompt(assignment, ocr_text)
        raw_resp = call_llm.call_llm(prompt, json_mode=True, temperature=0.1)
        if not isinstance(raw_resp, dict):
            try:
                raw_resp = json.loads(str(raw_resp))
            except Exception as exc:
                raise RuntimeError(f"大模型返回格式异常，无法解析为 JSON：{exc}") from exc
        scores, step_lines, statuses, comment = _sanitize_grading_result(raw_resp, assignment["rubric"])
        has_deepseek = bool(os.getenv("DEEPSEEK_API_KEY"))
        llm_provider = "deepseek" if has_deepseek else "doubao"
        llm_model = (
            (os.getenv("DEEPSEEK_MODEL") or "deepseek-flash")
            if has_deepseek
            else (os.getenv("DOUBAO_MODEL") or "doubao-pro-4k")
        )
        grading_mode = "live"
    else:
        raw_resp = _offline_grade_text(assignment, ocr_text)
        scores, step_lines, statuses, comment = _sanitize_grading_result(raw_resp, assignment["rubric"])
        llm_provider = "offline_rules"
        llm_model = "local-rubric-matcher"
        grading_mode = "offline"

    duration_ms = int((time.perf_counter() - t0) * 1000)
    return {
        "step_scores": scores,
        "step_lines": step_lines,
        "step_statuses": statuses,
        "comment": comment,
        "ocr_text": ocr_text,
        "grading_mode": grading_mode,
        "grading_meta": {
            "original_filename": original_filename,
            "duration_ms": duration_ms,
            "ocr_provider": ocr_provider,
            "llm_provider": llm_provider,
            "llm_model": llm_model,
        },
    }
