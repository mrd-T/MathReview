"""批量批改结果导出：ZIP 内按「试卷文件名」分子目录，含 JSON 记录 / Markdown（评语与学情）/ 图表。"""

from __future__ import annotations

import json
import logging
import re
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from utils.config import OUTPUT_DIR
from utils.display_labels import grading_method_display, question_type_display, subject_display

logger = logging.getLogger(__name__)

# Windows / 通用文件系统禁用字符
_INVALID_FS_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _sanitize_archive_dir_name(name: str) -> str:
    """单层目录名：去非法字符并限长，避免 zip 解压失败。"""
    s = _INVALID_FS_CHARS.sub("_", (name or "").strip())
    s = s.strip(" .") or "unnamed"
    return s[:120]


def _json_ready(obj):  # noqa: ANN001
    """尽量把嵌套结构变成 json.dumps 可接受类型（兜底 str）"""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _json_ready(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_ready(v) for v in obj]
    if isinstance(obj, Path):
        return str(obj)
    return str(obj)


def _build_markdown_record(
    *,
    original_filename: str,
    idx: int,
    result: dict,
    img_pie_arc: str | None,
    img_bar_arc: str | None,
    img_subject_arc: str | None,
) -> str:
    """可读 Markdown：概要、评语、知识点、复核、逐题表、插图引用。"""
    summary = (result.get("analysis_report") or {}).get("summary", {}) or {}
    kt = result.get("knowledge_tags") or {}
    wrong_tags = kt.get("wrong_tags") or {}
    all_tags = kt.get("all_tags") or {}
    grades = result.get("grade_results") or []
    review = result.get("review_queue") or []

    lines: list[str] = [
        f"# 批改记录：{original_filename}",
        "",
        f"- 批量序号：`#{idx}`",
        "",
        "## 学情概要",
        "",
        f"| 总分 | {summary.get('total_score', 0):.1f} / {summary.get('total_full', 0):.1f} |",
        f"| 正确率 | {summary.get('accuracy', 0):.0%} |",
        f"| 题型正确率明细 | `{summary.get('by_type', {})}` |",
        "",
        "## 总体评语",
        "",
        str(result.get("overall_comment") or "（暂无）"),
        "",
        "## 错题知识点分布（汇总）",
        "",
    ]
    if wrong_tags:
        for k, v in wrong_tags.items():
            lines.append(f"- **{k}**：{v}")
    else:
        lines.append("（无明显错题知识点统计）")

    lines.extend(["", "## 全部知识点频次（可选）", ""])
    if all_tags:
        for k, v in sorted(all_tags.items(), key=lambda x: (-x[1], x[0])):
            lines.append(f"- {k}：{v}")
    else:
        lines.append("（空）")

    lines.extend(["", "## 人工复核队列", ""])
    if review:
        for r in review:
            lines.append(
                f"- 题号 {r.get('qid')}｜判分方式 {grading_method_display(str(r.get('method') or ''))}"
                f"｜置信度 {r.get('confidence', 0):.2f}"
            )
    else:
        lines.append("（无）")

    lines.extend(["", "## 逐题结果", "", "|题号|题型|满分|得分|对错|判别方法|批注摘录|", "|---|---|---|---|---|---|---|"])
    for r in grades:
        reason = (r.get("detail") or "")[:200].replace("|", "\\|").replace("\n", " ")
        ok = "对" if r.get("is_correct") else "错"
        lines.append(
            f"|{r.get('qid','')}|{question_type_display(str(r.get('type') or ''))}|"
            f"{r.get('full_score', '')}|{r.get('score', '')}|{ok}|"
            f"{grading_method_display(str(r.get('method') or ''))}|{reason}|"
        )

    # 各学科题正确率 + 满分加权得分率（与 LearningAnalysisNode.summary.by_subject 一致）
    by_sub = summary.get("by_subject") or {}
    if by_sub:
        lines.extend(["", "## 各学科学情", "", "|学科|题正确率|得分率（满分加权）|", "|---|---|---|"])
        for eng in sorted(by_sub.keys(), key=lambda x: str(x)):
            info = by_sub[eng] or {}
            acc = float(info.get("accuracy", 0))
            sr = float(info.get("score_rate", 0))
            lines.append(f"|{subject_display(str(eng))}|{acc:.0%}|{sr:.0%}|")

    if img_pie_arc or img_bar_arc or img_subject_arc:
        lines.extend(["", "## 学情图表", ""])
        if img_pie_arc:
            lines.append(f"![错题知识点分布]({img_pie_arc})")
        if img_bar_arc:
            lines.append(f"![各题型正确率]({img_bar_arc})")
        if img_subject_arc:
            lines.append(f"![各学科正确率与得分率]({img_subject_arc})")

    lines.append("")
    return "\n".join(lines)


def export_batch_results_to_zip(detail_results: list[dict]) -> Path:
    """将 `_build_grade_result` 产出的 `detail_results` 打成 ZIP。

    结构：`{试卷名stem}/record.json`、`record.md`、图表 png（若有路径且文件存在）。
    """
    if not detail_results:
        raise ValueError("detail_results 为空，请先完成批改")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_path = OUTPUT_DIR / f"batch_grade_export_{ts}.zip"
    stem_counts: defaultdict[str, int] = defaultdict(int)

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for i, result in enumerate(detail_results):
            raw_name = str(result.get("_zhupi_filename") or "").strip() or f"student_{i}"
            orig_stem = Path(raw_name).stem
            sanitized = _sanitize_archive_dir_name(orig_stem)

            stem_counts[sanitized] += 1
            n = stem_counts[sanitized]
            archive_dir = sanitized if n == 1 else f"{sanitized}_{n}"

            idx = result.get("_zhupi_student_idx")
            if idx is None:
                idx = i

            payload = _json_ready(dict(result))
            zf.writestr(
                f"{archive_dir}/record.json",
                json.dumps(payload, ensure_ascii=False, indent=2),
                compress_type=zipfile.ZIP_DEFLATED,
            )

            ana = result.get("analysis_report") or {}
            pie_path = ana.get("pie_path")
            bar_path = ana.get("bar_path")
            subject_bar_path = ana.get("subject_bar_path")
            arc_pie: str | None = None
            arc_bar: str | None = None
            arc_subject: str | None = None

            if pie_path:
                pp = Path(pie_path)
                if pp.is_file():
                    arc_pie = "knowledge_pie.png"
                    zf.write(pp, arcname=f"{archive_dir}/{arc_pie}")
            if bar_path:
                bp = Path(bar_path)
                if bp.is_file():
                    arc_bar = "type_accuracy_bar.png"
                    zf.write(bp, arcname=f"{archive_dir}/{arc_bar}")
            if subject_bar_path:
                sp = Path(subject_bar_path)
                if sp.is_file():
                    arc_subject = "subject_bar.png"
                    zf.write(sp, arcname=f"{archive_dir}/{arc_subject}")

            md_text = _build_markdown_record(
                original_filename=raw_name,
                idx=int(idx),
                result=result,
                img_pie_arc=arc_pie,
                img_bar_arc=arc_bar,
                img_subject_arc=arc_subject,
            )
            zf.writestr(
                f"{archive_dir}/record.md",
                md_text.encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )

    logger.info("[batch_export] 已生成 ZIP：%s（%d 份）", zip_path.name, len(detail_results))
    return zip_path
