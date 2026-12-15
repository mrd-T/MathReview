"""朱批 ZhuPi · Gradio Web Demo（两阶段 + 批量并发）

页面布局：
- Tab 1「准备答案」：上传题面/答卷 → 解析题目 → Dataframe 编辑 → 确认 / 导出 / 导入
- Tab 2「批改学生卷」：上传 N 份学生卷 → 并发批改 → 摘要表 + 详情表（含复核列与可编辑得分/对错）
  → **逐卷「保存」会话与学情图** → **全部卷统一生成评语**（避免逐卷卡住界面）

核心机制：
- gr.State 保存确认后的答案模板（list[dict]）
- 异步 click handler，与 PocketFlow 的 AsyncFlow / AsyncParallelBatchFlow 直接对接
- Dataframe 单元格可编辑；standard_answer 留空时由 LLM 兜底判题（自动入 HITL）
"""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import logging
import os
import time
from pathlib import Path

import gradio as gr

from flow import create_batch_grade_flow, create_homework_flow, create_setup_flow
from nodes import (
    CommentGenerationNode,
    HITLNode,
    KnowledgeTagNode,
    LearningAnalysisNode,
)
from utils.batch_grade_export import export_batch_results_to_zip
from utils.config import OUTPUT_DIR, is_llm_mock, is_ocr_mock
from utils.display_labels import (
    grading_method_display,
    parse_question_type_cell,
    parse_subject_cell,
    question_type_display,
    subject_display,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
_log_app = logging.getLogger(__name__)


# Dataframe 列定义（与 questions JSON 对齐）
_DF_HEADERS = ["qid", "type", "stem", "standard_answer", "full_score", "subject"]
# Step1 展示表头：仅用于前端展示，字段顺序需与 _DF_HEADERS 保持一致
_DF_HEADERS_ZH = ["题号", "题型", "题干", "标准答案", "满分", "学科"]

# Tab2 批改详情表：列顺序须与 `_format_detail`、合并回填逻辑保持一致（首列为复核标记）
_DETAIL_DF_HEADERS_ZH = [
    "复核", "题号", "题型", "题干", "学生作答", "标准答案",
    "得分", "对错", "置信度", "方法", "理由/批注",
]
# 列索引（与 `_DETAIL_DF_HEADERS_ZH` 对齐，供表格→grade_results 解析）
_DETAIL_COL_QID = 1
_DETAIL_COL_SCORE = 6
_DETAIL_COL_FLAG = 7
# 页面样式：固定页头与表格标题行，并优化视觉层次
_APP_CSS = """
/* 核心：页头主容器 */
.zhupi-header-wrap {
  position: sticky;
  top: 0;
  z-index: 20;
  background: linear-gradient(180deg, #ffffff 0%, #fafcff 100%);
  border-bottom: 1px solid #e8eef7;
  padding: 6px 12px !important;
  /* 清除Gradio默认容器样式 */
  background: transparent !important;
  border: none !important;
  box-shadow: none !important;
}

/* 核心：行布局 - 垂直居中，零距离，清除默认卡片样式 */
.zhupi-header-row {
  gap: 6px !important;
  align-items: center !important;
  margin: 0 !important;
  padding: 0 !important;
  /* 干掉Gradio Row默认的卡片/背景/边框 */
  border: none !important;
  background: transparent !important;
  box-shadow: none !important;
}

/* 核心：标题列 - 清除默认卡片容器，完全贴合Logo */
.zhupi-header-text {
  display: flex !important;
  flex-direction: column !important;
  /* 这里统一控制标题与模式行之间的真实间距 */
  gap: 2px !important;
  margin: 0 !important;
  padding: 0 !important;
  border: none !important;
  background: transparent !important;
  box-shadow: none !important;
}

/* 核心：清除Logo HTML组件的默认容器 */
.zhupi-header-row > div:first-child {
  border: none !important;
  background: transparent !important;
  padding: 0 !important;
  margin: 0 !important;
  box-shadow: none !important;
}

/* Logo 样式（原样保留） */
.zhupi-logo-anchor {
  flex-shrink: 0;
}
.zhupi-logo-box {
  width: clamp(40px, 4vw, 56px);
  height: clamp(40px, 4vw, 56px);
  border-radius: 12px;
  border: 1px solid #dbe6fb;
  background: linear-gradient(135deg, #eef4ff 0%, #f8fbff 100%);
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
}
.zhupi-logo-img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}
.zhupi-logo-fallback {
  font-size: clamp(16px, 1.6vw, 24px);
  line-height: 1;
}

/* 标题文字：紧凑无间距 */
.zhupi-title {
  margin: 0 0 2px 0 !important;
  line-height: 1.2 !important;
}
.zhupi-mode {
  margin: 0 !important;
  line-height: 1.2 !important;
}
/* 清除 gr.Markdown 内部标签默认外边距，避免“看起来不紧挨” */
.zhupi-title h1,
.zhupi-title p,
.zhupi-mode h1,
.zhupi-mode p {
  margin: 0 !important;
}

/* 表格样式（保持不变） */
.zhupi-df [data-testid="dataframe"] thead th {
  position: sticky;
  top: 0;
  z-index: 12;
  background: #f6f8fc !important;
  border-bottom: 1px solid #dfe6f3 !important;
  cursor: default !important;
}
/* Tab1 专用：可编辑表格里只锁死表头交互（不影响 tbody 单元格编辑） */
.zhupi-df-editable thead th,
.zhupi-df-editable thead th *,
.zhupi-df-editable .wrap table thead th,
.zhupi-df-editable .wrap table thead th *,
.zhupi-df-editable [data-testid="dataframe"] thead th,
.zhupi-df-editable [data-testid="dataframe"] thead th * {
  pointer-events: none !important;
  user-select: none !important;
}
/* 兜底：即使前端插入了可编辑输入框，也在表头层禁用 */
.zhupi-df-editable thead input,
.zhupi-df-editable thead textarea,
.zhupi-df-editable thead [contenteditable="true"] {
  pointer-events: none !important;
  user-select: none !important;
}
.zhupi-df [data-testid="dataframe"] {
  border-radius: 8px;
  border: 1px solid #e6ecf7;
  overflow: auto;
}
"""


# ---------- 数据互转 helper ----------

def _questions_to_rows(questions: list[dict]) -> list[list]:
    """questions list[dict] → Dataframe rows list[list]

    题型、学科列展示为中文（导出 JSON 仍由 `_rows_to_questions` 还原为内部枚举）。
    """
    rows: list[list] = []
    for q in questions:
        row = [q.get(h, "") for h in _DF_HEADERS]
        # 列顺序与 _DF_HEADERS：题号、题型、题干、标准答案、满分、学科
        row[1] = question_type_display(str(row[1]) if row[1] else "")
        row[5] = subject_display(str(row[5]) if row[5] else "")
        rows.append(row)
    return rows


def _rows_to_questions(rows) -> list[dict]:
    """Dataframe rows → questions list[dict]，做必要类型转换；template 中 student_answer 始终为空"""
    questions: list[dict] = []
    if rows is None:
        return questions
    # Gradio Dataframe value 可能是 list[list]，也可能是 pd.DataFrame
    try:
        rows_iter = rows.values.tolist() if hasattr(rows, "values") else rows
    except Exception:
        rows_iter = rows

    for row in rows_iter:
        if not row or all(c is None or c == "" for c in row):
            continue
        q = {_DF_HEADERS[i]: row[i] for i in range(min(len(row), len(_DF_HEADERS)))}
        # 数值字段：尽力转换，失败则保留原值
        try:
            q["qid"] = int(q["qid"])
        except (ValueError, TypeError):
            pass
        try:
            q["full_score"] = int(q["full_score"])
        except (ValueError, TypeError):
            pass
        # 表格中为中文展示时，写回题目 dict 仍使用内部英文枚举
        q["type"] = parse_question_type_cell(q.get("type"))
        q["subject"] = parse_subject_cell(q.get("subject"))
        q["student_answer"] = ""    # template 始终留空，批改阶段由 MatchStudent 填
        questions.append(q)
    return questions


def _locked_answers_df_update(rows: list[list]):
    """统一返回“列头锁定”的 Dataframe 更新对象。

    说明：
    - 部分场景下 Dataframe 在 value 刷新时会回退到可编辑列头状态；
    - 这里每次都显式重申 headers/column_count，确保列头始终冻结。
    """
    return gr.update(
        value=rows,
        headers=_DF_HEADERS_ZH,
        column_count=(len(_DF_HEADERS_ZH), "fixed"),
    )


# ---------- Tab 1: 准备答案 ----------

async def parse_handler(file_obj):
    """上传文件 → setup_flow → 题目集"""
    if file_obj is None:
        gr.Warning("请先上传题面或答卷文件。", duration=4)
        return _locked_answers_df_update([]), "请先上传题面或答卷文件。"
    file_path = file_obj if isinstance(file_obj, str) else file_obj.name
    flow = create_setup_flow()
    shared = {"input_path": file_path}
    await flow.run_async(shared)
    questions = shared.get("questions", [])
    return _locked_answers_df_update(_questions_to_rows(questions)), f"已解析 {len(questions)} 道题，请核对/补全标准答案后点「确认题目集」。"


def confirm_handler(rows):
    """把当前表格数据写入 gr.State"""
    questions = _rows_to_questions(rows)
    if not questions:
        gr.Warning("请先解析题目或导入题目集。", duration=4)
        return [], "请先解析题目或导入题目集。"
    return questions, f"已确认 {len(questions)} 道题，可前往「2. 批改学生卷」"


def export_handler(rows):
    """导出当前题目集为 JSON 文件"""
    questions = _rows_to_questions(rows)
    if not questions:
        gr.Warning("题目集为空，无法导出。", duration=4)
        return None, "题目集为空，无法导出。"
    out_path = OUTPUT_DIR / "answers_template_export.json"
    out_path.write_text(
        json.dumps({"questions": questions}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return str(out_path), f"已导出 {len(questions)} 道题到 {out_path.name}"


def import_handler(file_obj):
    """导入 JSON 题目集 → Dataframe"""
    if file_obj is None:
        gr.Warning("请选择一个 JSON 文件。", duration=4)
        return _locked_answers_df_update([]), "请选择一个 JSON 文件。"
    file_path = file_obj if isinstance(file_obj, str) else file_obj.name
    try:
        data = json.loads(Path(file_path).read_text(encoding="utf-8"))
    except Exception as e:
        gr.Warning(f"读取失败：{e}", duration=4)
        return _locked_answers_df_update([]), f"读取失败：{e}"
    questions = data.get("questions", [])
    if not questions:
        gr.Warning("JSON 文件中未找到 questions 字段。", duration=4)
        return _locked_answers_df_update([]), "JSON 文件中未找到 questions 字段。"
    return _locked_answers_df_update(_questions_to_rows(questions)), f"已导入 {len(questions)} 道题，可继续编辑或直接点「确认题目集」。"


# ---------- Tab 2: 批改学生卷 ----------

def _grade_outputs_error(msg_html: str, confirm_btn_visible: bool = False) -> tuple:
    """构造批改区统一错误返回（10 个输出值：三张学情图 + state + 作业模式按钮）"""
    return (
        [],
        msg_html,
        gr.update(choices=[], value=None),
        [],
        msg_html,
        None,
        None,
        None,
        [],
        gr.update(visible=confirm_btn_visible),
    )


async def grade_handler(file_objs, answers):
    """N 份学生卷并发批改（需已确认题目集）

    当 answers 为空时：提示用户并显示「作业批改模式」确认按钮，
    不直接报错，让用户自主选择是否走无标准答案的端到端流程。
    """
    if not answers:
        # 展示提示 + 让确认按钮浮现，引导用户决策
        gr.Warning(
            "未检测到已确认的题目集。\n"
            "如需直接批改（家庭作业模式），请点击下方「确认：作业批改模式」按钮。",
            duration=6,
        )
        return _grade_outputs_error(
            "<span style='color:#b07d00;font-weight:700;'>"
            "未确认题目集——如需直接批改学生作业（无标准答案），请点击下方「确认：作业批改模式」按钮；"
            "如需精准批改，请先在「1. 准备试卷和答案」完成题目集确认。"
            "</span>",
            confirm_btn_visible=True,
        )

    if not file_objs:
        gr.Warning("请先上传至少 1 份学生卷。", duration=4)
        return _grade_outputs_error(
            "<span style='color:#b42318;font-weight:700;'>请先上传至少 1 份学生卷。</span>",
        )

    paths: list[str] = [f if isinstance(f, str) else f.name for f in file_objs]

    flow = create_batch_grade_flow()
    shared = {"answers_template": answers, "student_paths": paths, "_zhupi_batch_log_source": "gradio"}
    await flow.run_async(shared)

    return (
        _build_grade_result(
            shared.get("batch_results", {}),
            paths,
            batch_wall_secs=shared.get("_zhupi_batch_wall_secs"),
        )
        + (gr.update(visible=False),)
    )


async def grade_homework_handler(file_objs):
    """家庭作业批改：无标准答案，每份卷子独立走端到端 homework flow（并发）

    OCR → ParseQuestionNode(homework 模式) → Router → LLM 判题 → 分析报告
    """
    if not file_objs:
        gr.Warning("请先上传至少 1 份学生卷。", duration=4)
        return _grade_outputs_error(
            "<span style='color:#b42318;font-weight:700;'>请先上传至少 1 份学生卷。</span>",
        )

    paths: list[str] = [f if isinstance(f, str) else f.name for f in file_objs]

    async def _run_one(idx: int, path: str) -> tuple[int, dict]:
        """单份卷子 homework flow"""
        flow = create_homework_flow()
        shared: dict = {"input_path": path}
        await flow.run_async(shared)
        return idx, shared

    # 多份卷子并发执行；本模式的批量墙钟记入日志（家庭作业不走 StudentBatchFlow）
    preview = ",".join(Path(str(p)).name for p in paths[:12])
    if len(paths) > 12:
        preview += f"|+{len(paths) - 12}more"
    batch_wall0 = time.perf_counter()
    task_results = await asyncio.gather(*[_run_one(i, p) for i, p in enumerate(paths)])
    elapsed = time.perf_counter() - batch_wall0
    _log_app.info(
        "[BatchGrade] source=gradio mode=homework_parallel status=OK wall_s=%.2fs papers=%d avg_s=%.2fs files_sample=[%s]",
        elapsed,
        len(paths),
        elapsed / len(paths) if paths else 0.0,
        preview,
    )

    batch_results: dict = {}
    for idx, shared in task_results:
        batch_results[idx] = {
            "input_path": paths[idx],
            "final_output": shared.get("final_output", {}),
        }

    # 隐藏确认按钮（本次批改已启动，重置状态）
    return _build_grade_result(batch_results, paths, batch_wall_secs=elapsed) + (gr.update(visible=False),)


def _grade_success_status_markdown(num_papers: int, batch_wall_secs: float | None) -> str:
    """批改成功后 Tab2 上部状态 Markdown：份数 + 可选整批端到端耗时"""
    msg = f"批改完成：**{num_papers}** 份学生卷。"
    if batch_wall_secs is not None:
        avg = batch_wall_secs / num_papers if num_papers else 0.0
        msg += (
            "\n\n**本次批改总耗时**（从开始到全部完成）："
            f"**{batch_wall_secs:.2f}s**，平均 **{avg:.2f}s**/卷。"
        )
    return msg


def _build_grade_result(
    batch_results: dict,
    paths: list[str],
    *,
    batch_wall_secs: float | None = None,
) -> tuple:
    """将 batch_results 格式化为摘要表 + 详情所需的 9 个返回值（含学科学情图）。

    batch_wall_secs 由批改入口写入，供前端 grade_status 展示整批墙钟耗时。
    """
    summary_rows: list[list] = []
    detail_choices: list[str] = []
    detail_results: list[dict] = []

    for idx in sorted(batch_results.keys()):
        ctx = batch_results[idx]
        result = ctx.get("final_output", {})
        analysis = (result.get("analysis_report") or {}).get("summary", {})
        summary_rows.append([
            f"#{idx} {Path(paths[idx]).name}",
            f"{analysis.get('total_score', 0):.0f} / {analysis.get('total_full', 0):.0f}",
            f"{analysis.get('accuracy', 0):.0%}",
            len(result.get("review_queue", [])),
        ])
        detail_choices.append(f"#{idx} {Path(paths[idx]).name}")
        # 附加 UI 元数据：摘要刷新、学情重算时需文件名与批量下标（不影响 final_output 消费者）
        enriched = dict(result)
        enriched["_zhupi_student_idx"] = idx
        enriched["_zhupi_filename"] = Path(paths[idx]).name
        detail_results.append(enriched)

    msg = _grade_success_status_markdown(len(batch_results), batch_wall_secs)
    fd = _format_detail(detail_results[0]) if detail_results else ([], "（无数据）", None, None, None)
    first_detail = fd

    return (
        summary_rows,
        msg,
        gr.update(choices=detail_choices, value=detail_choices[0] if detail_choices else None),
        first_detail[0],
        first_detail[1],
        first_detail[2],
        first_detail[3],
        first_detail[4],
        detail_results,
    )


def _extract_reasoning(r: dict) -> str:
    """从批改记录中提取人类可读的判题理由/批注

    优先级：
    1. 客观题 LLM 判题 → detail 字段（存的就是 LLM reasoning）
    2. 主观题 → suggestion（数学/简答/语文分析）或 personalized_comment（作文）
    3. 步骤题 → 各步 comment 拼接
    4. 其余（exact/sympy/levenshtein）→ 留空，技术细节不面向用户
    """
    if r.get("method") == "llm" and r.get("detail"):
        return r["detail"]

    payload = r.get("subjective_payload") or {}

    if payload.get("suggestion"):
        return payload["suggestion"]
    if payload.get("personalized_comment"):
        return payload["personalized_comment"]

    # 步骤批改题：把各步点评拼成一句
    steps = payload.get("steps") or []
    if steps:
        parts = [
            f"[{s.get('step', '')}] {s.get('comment', '')}"
            for s in steps if s.get("comment")
        ]
        return "；".join(parts)[:300]

    return ""


def _format_detail(result: dict) -> tuple[list[list], str, str | None, str | None, str | None]:
    """把单份学生卷的批改结果格式化为 (题目表, 评语 md, 饼图, 题型柱状图, 学科柱状图)"""
    if not result:
        return [], "（无数据）", None, None, None

    grade_results = result.get("grade_results", [])
    # 复核队列仅为「引用」的子集——用题号对齐表格行的「复核」列
    review_qids = {r.get("qid") for r in (result.get("review_queue") or [])}
    detail_rows: list[list] = []
    for r in grade_results:
        # 「对错」列改为布尔值，前端 Dataframe 会渲染为勾选框（True=√，False=×）
        flag = bool(r.get("is_correct"))
        mark = "待复核" if r.get("qid") in review_qids else ""
        detail_rows.append([
            mark,
            r.get("qid"),
            question_type_display(str(r.get("type") or "")),
            # 题干需完整展示，避免详情表中关键信息被截断
            (r.get("stem") or ""),
            r.get("student_answer", ""),
            r.get("standard_answer", ""),
            f"{r.get('score', 0)}/{r.get('full_score', 0)}",
            flag,
            f"{r.get('confidence', 0):.2f}",
            grading_method_display(str(r.get("method") or "")),
            _extract_reasoning(r),          # 理由/批注
        ])

    summary = (result.get("analysis_report") or {}).get("summary", {})
    review_queue = result.get("review_queue", [])
    md_parts = [
        f"### 总分 {summary.get('total_score', 0):.1f} / "
        f"{summary.get('total_full', 0):.1f}    "
        f"正确率 {summary.get('accuracy', 0):.0%}",
        "",
        "### 总体评语",
        result.get("overall_comment", "（暂无）"),
    ]
    if result.get("_zhupi_comment_pending"):
        md_parts.extend(
            [
                "",
                "> **说明**：你已保存本卷复核表，尚未执行「全部卷 · 统一生成评语」；"
                "下方总体评语可能仍是旧稿，请以统一步骤完成后再导出。",
            ]
        )
    if review_queue:
        md_parts.extend([
            "",
            f"### 人工复核：{len(review_queue)} 道题待人工确认",
            *[
                f"- Q{r.get('qid')}（判分方式={grading_method_display(str(r.get('method') or ''))}, "
                f"置信度={r.get('confidence', 0):.2f}）"
                for r in review_queue
            ],
        ])

    by_sub = summary.get("by_subject") or {}
    if by_sub:
        md_parts.extend(["", "### 各学科学情（题正确率 / 满分加权得分率）", ""])
        for eng in sorted(by_sub.keys(), key=lambda x: str(x)):
            info = by_sub[eng] or {}
            acc = float(info.get("accuracy", 0))
            sr = float(info.get("score_rate", 0))
            md_parts.append(f"- **{subject_display(str(eng))}**：正确率 {acc:.0%}；得分率 {sr:.0%}")

    pie = (result.get("analysis_report") or {}).get("pie_path")
    bar = (result.get("analysis_report") or {}).get("bar_path")
    subject_bar = (result.get("analysis_report") or {}).get("subject_bar_path")
    return detail_rows, "\n".join(md_parts), pie, bar, subject_bar


def _iter_matrix_rows(rows) -> list[list]:
    """与 `_rows_to_questions` 一致：Gradio 可能返回嵌套 list 或 DataFrame"""
    if rows is None:
        return []
    try:
        return rows.values.tolist() if hasattr(rows, "values") else rows
    except Exception:
        return rows or []


def _parse_choice_student_idx(choice: str | None) -> int | None:
    """下拉项形如 「#3 foo.pdf」→ 3"""
    if not choice or not str(choice).strip():
        return None
    try:
        return int(str(choice).split()[0].lstrip("#"))
    except (ValueError, IndexError):
        return None


def _parse_detail_score_cell(cell) -> tuple[int, int] | None:
    """「得分」列：`{整数}/{整数}`"""
    raw = str(cell or "").strip()
    if "/" not in raw:
        return None
    left, _, right = raw.partition("/")
    try:
        return int(float(left.strip())), int(float(right.strip()))
    except (ValueError, TypeError):
        return None


def _parse_detail_correct_flag(cell) -> bool | None:
    """「对错」列解析：
    - 新版前端勾选框：True/False
    - 兼容旧版手填： [√]/[X]、√/X、对/错
    """
    if isinstance(cell, bool):
        return cell
    s = str(cell or "").strip()
    if "[√]" in s or s in ("√", "✓", "对"):
        return True
    if "[X]" in s.upper() or s.upper() in ("X", "[X]", "错"):
        return False
    return None


def _merged_grade_results_from_detail_rows(
    matrix_rows,
    baseline: list[dict],
) -> tuple[list[dict] | None, list[dict] | str]:
    """把老师编辑后的详情表合并进 `grade_results` 快照。

    规则：
    - 按「题号」对齐；得分列必须为 `score/full_score` 两个整数
    - 对错列可读则写入 `is_correct`，否则沿用原值
    - 任议题的得分/满分/`is_correct` 与合并前快照不同 → 视作人工裁决，`confidence`=1.0
    - 最后用 HITL 规则重写 `review_queue`（置信度阈值与流水线一致）

    Returns:
        成功：`(grade_results, review_queue)`；失败：`(None, 错误文案字符串)`。
    """
    if not baseline:
        return None, "没有可合并的批改记录，请先批改。"

    old_snap = {
        int(r["qid"]): (r.get("score"), r.get("full_score"), r.get("is_correct"))
        for r in baseline
        if r.get("qid") is not None
    }
    merged_list = [copy.deepcopy(r) for r in baseline]
    by_qid: dict[int, dict] = {int(r["qid"]): r for r in merged_list if r.get("qid") is not None}

    nc = len(_DETAIL_DF_HEADERS_ZH)
    for row in _iter_matrix_rows(matrix_rows):
        if not row or all(c is None or c == "" for c in row):
            continue
        if len(row) < nc:
            return None, f"表格列数不符（至少需要 {nc} 列），请刷新页面后重试。"
        qid_cell = row[_DETAIL_COL_QID]
        try:
            qid = int(qid_cell)
        except (ValueError, TypeError):
            continue
        rec = by_qid.get(qid)
        if rec is None:
            return None, f"表中题号 {qid} 在原批改结果中不存在。"

        sp = _parse_detail_score_cell(row[_DETAIL_COL_SCORE])
        if sp is None:
            return None, f"题号 {qid}「得分」列格式须为 「得分/满分」两个整数。"
        score, full_score = sp
        if full_score < 0:
            return None, f"题号 {qid} 满分无效。"

        flag = _parse_detail_correct_flag(row[_DETAIL_COL_FLAG])
        if flag is None:
            flag = bool(rec.get("is_correct"))

        rec["score"] = score
        rec["full_score"] = full_score
        rec["is_correct"] = flag

        before = old_snap.get(qid)
        if before is not None:
            prev_s, prev_f, prev_ok = before
            if prev_s != score or prev_f != full_score or prev_ok != flag:
                rec["confidence"] = 1.0

    hitl_exec = HITLNode().exec(merged_list)
    # exec 返回值即新队列副本；外层 dict 不包含 review_queue 字段时需由调用方写入
    return merged_list, hitl_exec


def _detail_locked_df_update(rows: list[list]):
    """刷新详情表：固定中英表头，避免 Gradio 将列头拉回可编辑态"""
    return gr.update(
        value=rows,
        headers=_DETAIL_DF_HEADERS_ZH,
        column_count=(len(_DETAIL_DF_HEADERS_ZH), "fixed"),
    )


def _rebuild_summary_rows(detail_results: list[dict]) -> list[list]:
    """与 `_build_grade_result` 摘要表结构一致：`学生卷｜总分｜正确率｜人工复核数量`"""
    rows_out: list[list] = []
    for i, result in enumerate(detail_results):
        idx = result.get("_zhupi_student_idx")
        fname = result.get("_zhupi_filename")
        if idx is None:
            idx = i
        if not fname:
            fname = "?"

        analysis = (result.get("analysis_report") or {}).get("summary", {})
        rows_out.append([
            f"#{idx} {fname}",
            f"{analysis.get('total_score', 0):.0f} / {analysis.get('total_full', 0):.0f}",
            f"{analysis.get('accuracy', 0):.0%}",
            len(result.get("review_queue", [])),
        ])
    return rows_out


def _recompute_tags_and_learning_inplace(current: dict) -> None:
    """按 `current[\"grade_results\"]` 重算错题标签与三张学情图；不调评语模型。

    `student_idx` 使用各卷自带的 `_zhupi_student_idx`，与批量内图表文件名后缀一致。
    """
    merged_list = current.get("grade_results") or []
    kt = KnowledgeTagNode().exec(merged_list)
    current["knowledge_tags"] = kt or {}
    ana_prep = {
        "results": merged_list,
        "wrong_tags": (kt or {}).get("wrong_tags", {}),
        "student_idx": current.get("_zhupi_student_idx"),
    }
    current["analysis_report"] = LearningAnalysisNode().exec(ana_prep)


def save_manual_review_for_current_paper(
    detail_rows,
    choice: str | None,
    detail_results: list[dict],
) -> tuple:
    """下拉框所指这份卷：**把表格并入会话**，并即时重算错题标签 / 三张学情图；**不落评语**，避免卡住其它操作。

    逐卷复核时：每一份改完都点保存，再切换到其它卷。**全部保存后**再点统一生成评语。

    Returns:
        8 项：摘要表 / 锁定详情表 / 评语区 Markdown / 三图 / detail_results_state / 状态提示。
    """
    idle_status = ""

    idx = _parse_choice_student_idx(choice)
    if idx is None or not detail_results:
        gr.Warning("请先完成批改并在下拉框中选择一份学生卷。", duration=5)
        d0, m0, p0, b0, s0 = _select_detail_view(choice, detail_results)
        return (
            _rebuild_summary_rows(detail_results) if detail_results else [],
            _detail_locked_df_update(d0) if d0 else gr.update(),
            m0 or "（无数据）",
            p0,
            b0,
            s0,
            detail_results,
            "**保存**：请先批改并在下拉中选择一份学生卷。",
        )

    if idx >= len(detail_results):
        gr.Warning("学生卷索引无效，请重新选择。", duration=4)
        dd, md, pie, bar, subj = _select_detail_view(choice, detail_results)
        return (
            _rebuild_summary_rows(detail_results),
            _detail_locked_df_update(dd),
            md,
            pie,
            bar,
            subj,
            detail_results,
            idle_status,
        )

    current = dict(detail_results[idx])
    baseline_grade = current.get("grade_results", [])

    merged_list, extra = _merged_grade_results_from_detail_rows(detail_rows, baseline_grade)
    if merged_list is None:
        msg = extra if isinstance(extra, str) else "合并表格失败。"
        gr.Warning(msg, duration=6)
        dd, md, pie, bar, subj = _select_detail_view(choice, detail_results)
        return (
            _rebuild_summary_rows(detail_results),
            gr.update(),
            md,
            pie,
            bar,
            subj,
            detail_results,
            "**保存**：合并失败，请检查「得分」列格式与题号。",
        )

    review_queue = extra if isinstance(extra, list) else []
    current["grade_results"] = merged_list
    current["review_queue"] = review_queue
    _recompute_tags_and_learning_inplace(current)
    # 标记评语尚未与本卷最新得分对齐，统一评语步骤再清掉
    current["_zhupi_comment_pending"] = True

    new_detail_results = list(detail_results)
    new_detail_results[idx] = current

    rows, md, pie, bar, subj = _format_detail(current)
    fname = current.get("_zhupi_filename") or f"#{idx}"
    return (
        _rebuild_summary_rows(new_detail_results),
        _detail_locked_df_update(rows),
        md,
        pie,
        bar,
        subj,
        new_detail_results,
        f"**已保存**当前卷：`{fname}`（含复核字段与三张学情图）。可对其它卷继续「保存」，"
        "**全部完成后**再点 **「全部卷 · 统一生成评语」**。",
    )


async def finalize_manual_review_all_papers(
    choice: str | None,
    detail_results: list[dict],
) -> tuple:
    """对会话内**每一份卷子**按其**已写入会话**的 `grade_results` 重算标签/学情，并依次生成评语（LLM）。

    不会读取当前屏幕上未提交的表格；其它卷只靠各自已「保存」的结果。
    """
    if not detail_results:
        gr.Warning("当前没有批改会话数据。", duration=4)
        d0, m0, p0, b0, s0 = _select_detail_view(choice, [])
        return (
            [],
            _detail_locked_df_update(d0) if d0 else gr.update(),
            m0 or "（无数据）",
            p0,
            b0,
            s0,
            [],
            "**统一评语**：请先完成批改。",
        )

    comment_node_singleton = CommentGenerationNode()
    updated: list[dict] = []

    # 会话内每一份独立图表后缀；串行调用 LLM，避免瞬时打满服务端并发
    for raw in detail_results:
        current = dict(raw)
        _recompute_tags_and_learning_inplace(current)
        merged_list = current.get("grade_results") or []
        if merged_list:
            prep_c = await comment_node_singleton.prep_async({"grade_results": merged_list})
            current["overall_comment"] = await comment_node_singleton.exec_async(prep_c)
        current["_zhupi_comment_pending"] = False
        updated.append(current)

    rows, md, pie, bar, subj = _select_detail_view(choice, updated)
    return (
        _rebuild_summary_rows(updated),
        _detail_locked_df_update(rows),
        md,
        pie,
        bar,
        subj,
        updated,
        f"**已全部统一处理**：已对 **{len(updated)}** 份学生卷刷新学情图与评语。"
        "若某一卷改过表格但没点「保存」，请到该卷先保存后再执行本子步骤。",
    )


def _select_detail_view(
    choice: str | None, detail_results: list[dict]
) -> tuple[list[list], str, str | None, str | None, str | None]:
    """与下拉框切换时一致的详情：题目表 + Markdown + 学情图（知识点 / 题型 / 学科）。"""
    if not choice or not detail_results:
        return [], "（请先批改并选择一份学生卷）", None, None, None
    ix = _parse_choice_student_idx(choice)
    if ix is None:
        ix = 0
    if ix >= len(detail_results):
        return [], "（索引越界）", None, None, None
    return _format_detail(detail_results[ix])


def select_detail_handler(choice: str | None, detail_results: list[dict]):
    """下拉框切换某份学生卷 → 刷新详情区"""
    return _select_detail_view(choice, detail_results)


# ---------- 模式 banner ----------

def _mode_banner() -> str:
    """展示当前运行模式，并映射后端模型名为可读中文名称。"""
    if is_llm_mock():
        return "**离线演示 · 第 2 页可直接试批四套测试卷。测试集按文件实际答案计分，普通上传使用固定示例。**"
    ocr_mode = "mock" if is_ocr_mock() else "百度 OCR"
    llm_mode = "mock" if is_llm_mock() else _display_llm_model_name()
    return (
        f"**联网批改**　{ocr_mode} · {llm_mode}。图片会发送到 OCR 服务，文字会发送到模型服务。请先脱敏，调用可能计费。"
    )


def _display_llm_model_name() -> str:
    """从后端环境变量读取模型名，并映射成前端易读文案。"""
    if os.getenv("DEEPSEEK_API_KEY"):
        return "DeepSeek / " + (os.getenv("DEEPSEEK_MODEL") or "deepseek-flash")
    model_name = os.getenv("DOUBAO_MODEL", "doubao-pro-4k").strip().lower()

    # 关键字映射：优先命中更具体的模型能力描述
    if "doubao" in model_name and "pro" in model_name:
        return f"豆包 Pro（{model_name}）"
    if "doubao" in model_name and ("lite" in model_name or "mini" in model_name):
        return f"豆包 轻量版（{model_name}）"
    if "doubao" in model_name:
        return f"豆包（{model_name}）"
    if "gpt" in model_name:
        return f"GPT 系列（{model_name}）"
    if "qwen" in model_name:
        return f"通义千问（{model_name}）"
    if "glm" in model_name:
        return f"智谱 GLM（{model_name}）"
    return f"自定义模型（{model_name}）"


def export_batch_zip_handler(detail_results: list[dict]):
    """将当前会话中全部学生卷批改结果打成 ZIP（评语 + 学情 + 逐题 JSON/Markdown）。"""
    if not detail_results:
        gr.Warning("请先完成批改。", duration=5)
        return None, "（无可导出数据）"
    try:
        p = export_batch_results_to_zip(detail_results)
    except ValueError as e:
        gr.Warning(str(e), duration=5)
        return None, str(e)
    except Exception as e:
        logging.exception("batch zip export failed")
        gr.Warning(f"导出失败：{e}", duration=8)
        return None, f"导出失败：`{e}`"
    return (
        str(p),
        f"已打包 **{len(detail_results)}** 份试卷 → `{Path(p).name}`（点击右侧下载zip）",
    )


def _render_logo_html() -> str:
    """渲染左上角 Logo：优先使用本地文件，缺失时回退为文字徽标。"""
    # 约定的 logo 路径（可自行替换为同名文件）
    logo_path = Path(__file__).resolve().parent / "assets" / "logo.png"
    if logo_path.exists():
        # 使用 data URL 内嵌图片，避免 Gradio 的文件白名单拦截
        logo_b64 = base64.b64encode(logo_path.read_bytes()).decode("ascii")
        return (
            "<div class='zhupi-logo-box'>"
            f"<img class='zhupi-logo-img' src='data:image/png;base64,{logo_b64}' alt='logo' />"
            "</div>"
        )
    return (
        "<div class='zhupi-logo-box' title='可在 assets/logo.png 放置自定义 Logo'>"
        "<span class='zhupi-logo-fallback'>朱</span>"
        "</div>"
    )


# ---------- UI 装配 ----------

_samples = {p.name:p for p in sorted((Path(__file__).parent / "测试集").glob("*")) if p.is_dir()}


async def run_sample(name):
    folder = _samples[name]
    questions = json.loads((folder / "题目和标准答案.json").read_text(encoding="utf8"))["questions"]
    paths = [str(p) for p in sorted((folder / "答卷").glob("*.txt"))]
    result = await grade_handler(paths, questions)
    return (*result, questions, _locked_answers_df_update(_questions_to_rows(questions)), f"已载入 {name}")


def build_ui() -> gr.Blocks:
    with gr.Blocks(title="MathReview · 数学阅卷助手") as demo:
        with gr.Column(elem_classes=["zhupi-header-wrap"]):
            with gr.Row(elem_classes=["zhupi-header-row"]):
                # Logo 列固定宽度，避免和标题列 1:1 平分空间
                with gr.Column(scale=0, min_width=80, elem_classes=["zhupi-logo-anchor"]):
                    gr.HTML(_render_logo_html())
                # 标题列占据剩余宽度，实现“紧挨 + 自适应”
                with gr.Column(scale=5, elem_classes=["zhupi-header-text"]):
                    gr.Markdown("# MathReview · 数学阅卷助手", elem_classes=["zhupi-title"])
                    gr.Markdown(_mode_banner(), elem_classes=["zhupi-mode"])

        # 全局 state
        answers_state = gr.State([])           # list[dict] 题目集
        detail_results_state = gr.State([])    # list[dict] 批改详情列表

        with gr.Tab("1. 准备试卷和答案"):
            gr.Markdown("**第一步**：上传题面或答卷，AI 解析后老师在表格里核对/补全标准答案，然后点「确认题目集」。")

            with gr.Row():
                with gr.Column(scale=1):
                    setup_file = gr.File(
                        label="上传题面 / 答卷（图 / PDF / txt）",
                        file_types=[".png", ".jpg", ".jpeg", ".pdf", ".txt"],
                        type="filepath",
                    )
                    parse_btn = gr.Button("解析题目", variant="primary")
                    gr.Markdown("---")
                    import_file = gr.File(
                        label="或：直接导入已有题目集 JSON",
                        file_types=[".json"],
                        type="filepath",
                    )
                    import_btn = gr.Button("导入 JSON")

                with gr.Column(scale=2):
                    answers_df = gr.Dataframe(
                        headers=_DF_HEADERS_ZH,
                        datatype=["number", "str", "str", "str", "number", "str"],
                        interactive=True,
                        wrap=True,
                        # 固定列数可防止导入后列头进入可编辑态
                        column_count=(len(_DF_HEADERS_ZH), "fixed"),
                        row_count=(1, "dynamic"),
                        elem_classes=["zhupi-df", "zhupi-df-editable"],
                    )
                    gr.Markdown(
                        "> **标准答案列 `standard_answer` 留空时会由大模型兜底判题**（置信度较低时会自动进入人工复核）。"
                    )
                    setup_status = gr.Markdown()
                    with gr.Row():
                        confirm_btn = gr.Button("确认题目集", variant="primary")
                        export_btn = gr.Button("导出 JSON 备份")
                    export_file = gr.File(label="导出文件下载", interactive=False)

        with gr.Tab("2. 批改学生卷"):
            with gr.Row(visible=is_llm_mock()):
                sample_name = gr.Dropdown(choices=list(_samples), value=next(iter(_samples),None), label="离线测试集 · 每套 5 份答卷")
                sample_btn = gr.Button("试批这套卷（替换当前结果）", variant="primary")
            gr.Markdown("**第二步**：上传 1 或多份学生卷，并发批改后查看结果")

            with gr.Row():
                with gr.Column(scale=1):
                    student_files = gr.File(
                        label="上传 N 份学生卷",
                        file_count="multiple",
                        file_types=[".png", ".jpg", ".jpeg", ".pdf", ".txt"],
                        type="filepath",
                    )
                    grade_btn = gr.Button("开始批改（并发）", variant="primary")
                    # 仅在未确认题目集时动态显现，引导用户选择家庭作业模式
                    homework_confirm_btn = gr.Button(
                        "✅ 确认：作业批改模式（无标准答案，LLM 直接判题）",
                        variant="secondary",
                        visible=False,
                    )
                    grade_status = gr.Markdown()

                with gr.Column(scale=2):
                    gr.Markdown("### 批改摘要")
                    summary_df = gr.Dataframe(
                        headers=["学生卷", "总分", "正确率", "人工复核数量"],
                        datatype=["str", "str", "str", "number"],
                        interactive=False,
                        column_count=(4, "fixed"),
                        elem_classes=["zhupi-df"],
                    )

            gr.Markdown("---")
            with gr.Row():
                detail_dropdown = gr.Dropdown(
                    label="选择查看哪份学生卷的详情",
                    choices=[],
                    interactive=True,
                )

            with gr.Row():
                detail_md = gr.Markdown()

            with gr.Row():
                detail_df = gr.Dataframe(
                    headers=_DETAIL_DF_HEADERS_ZH,
                    datatype=["str", "number", "str", "str", "str", "str",
                              "str", "bool", "str", "str", "str"],
                    interactive=True,
                    wrap=True,
                    column_count=(len(_DETAIL_DF_HEADERS_ZH), "fixed"),
                    elem_classes=["zhupi-df", "zhupi-df-editable"],
                )

            with gr.Row():
                pie_img = gr.Image(label="错题知识点分布", type="filepath")
                bar_img = gr.Image(label="题型正确率", type="filepath")
                subject_bar_img = gr.Image(label="各学科正确率与得分率", type="filepath")

            gr.Markdown(
                "**人工复核（两步入）**："
                "**① 保存当前卷** —— 只对「下拉框所选」那份卷：把表格中的得分 / 对错写进会话并刷新三张学情图，"
                "**不调用评语模型**，可尽快切到其他卷。"
                "**② 全部卷 · 统一生成评语** —— 在每张卷都曾点过保存的前提下，对已保存的会话**逐卷**刷新总体评语（会依次调 LLM，期间请稍候）；"
                "不会替你合并当前屏幕上尚未保存的编辑。"
                "**下拉切换学生卷之前**，请先对当前卷点 **保存**，否则会话里仍是上一份数据。"
            )
            with gr.Row():
                save_manual_review_btn = gr.Button(
                    "保存当前卷复核（不写评语，可继续改其它卷）",
                    variant="secondary",
                )
                finalize_manual_review_btn = gr.Button(
                    "全部卷 · 统一生成评语并重算（按已保存数据）",
                    variant="primary",
                )
            manual_review_status = gr.Markdown()

            gr.Markdown("---")
            gr.Markdown("### 批量导出")
            gr.Markdown(
                "将**当前会话内全部学生卷**打成 ZIP：每卷一个文件夹（以试卷文件名命名），内含 "
                "`record.json`（原始结构）、`record.md`（可读：评语、学情概要、逐题表）、学情图 PNG。"
            )
            export_batch_btn = gr.Button("导出当前全部批改结果为 ZIP", variant="secondary")
            batch_export_zip = gr.File(label="ZIP 下载", interactive=False)
            export_batch_status = gr.Markdown()

        with gr.Tab("3. 班级分析"):
            from analysis_class import summarize
            gr.Markdown("同一套试卷批改或保存改分后，点击刷新。缺失作答记录不计入分母。")
            refresh = gr.Button("刷新班级统计", variant="primary")
            stats = gr.Dataframe(headers=["题号", "有效份数", "得分率", "零分率", "满分人数", "部分得分人数"], interactive=False)
            refresh.click(summarize, inputs=[detail_results_state], outputs=[stats])

        # ---- Tab 1 事件绑定 ----
        parse_btn.click(parse_handler, inputs=[setup_file], outputs=[answers_df, setup_status])
        import_btn.click(import_handler, inputs=[import_file], outputs=[answers_df, setup_status])
        confirm_btn.click(confirm_handler, inputs=[answers_df], outputs=[answers_state, setup_status])
        export_btn.click(export_handler, inputs=[answers_df], outputs=[export_file, setup_status])

        # ---- Tab 2 事件绑定 ----
        # 正常两阶段批改（answers 不为空时直接批改；为空时显示确认按钮）
        _grade_outputs = [
            summary_df, grade_status, detail_dropdown,
            detail_df, detail_md, pie_img, bar_img, subject_bar_img,
            detail_results_state,
            homework_confirm_btn,
        ]
        sample_btn.click(run_sample, inputs=[sample_name], outputs=[*_grade_outputs, answers_state, answers_df, setup_status])
        grade_btn.click(grade_handler, inputs=[student_files, answers_state], outputs=_grade_outputs)

        # 家庭作业模式确认按钮：绕过 answers_template，直接走 homework flow
        homework_confirm_btn.click(
            grade_homework_handler,
            inputs=[student_files],
            outputs=_grade_outputs,
        )

        detail_dropdown.change(
            select_detail_handler,
            inputs=[detail_dropdown, detail_results_state],
            outputs=[detail_df, detail_md, pie_img, bar_img, subject_bar_img],
        )

        # 人工复核分两键：前者快（仅会话+图），后者慢（每张卷评语 LLM，一次跑完会话内全部）
        _manual_review_refresh_outputs = [
            summary_df,
            detail_df,
            detail_md,
            pie_img,
            bar_img,
            subject_bar_img,
            detail_results_state,
            manual_review_status,
        ]
        save_manual_review_btn.click(
            save_manual_review_for_current_paper,
            inputs=[detail_df, detail_dropdown, detail_results_state],
            outputs=_manual_review_refresh_outputs,
        )
        finalize_manual_review_btn.click(
            finalize_manual_review_all_papers,
            inputs=[detail_dropdown, detail_results_state],
            outputs=_manual_review_refresh_outputs,
        )

        export_batch_btn.click(
            export_batch_zip_handler,
            inputs=[detail_results_state],
            outputs=[batch_export_zip, export_batch_status],
        )

    return demo


if __name__ == "__main__":
    # Gradio launch 会向本机做一次 startup-events 自检。
    # 若系统/VPN 把 localhost 交给代理（可能返回 502），需让本机绕过代理。
    os.environ.setdefault("NO_PROXY", "localhost,127.0.0.1,127.0.0.1:7860,::1")
    os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "0")

    # 热重载（如 `gradio app.py` 监视整个项目目录）会在保存文件后重建 Blocks，
    # 浏览器仍持有旧会话时，postprocess 里合并 gr.update 会访问已失效的 block id → KeyError。
    # 稳定使用请：`python app.py`；若用监视模式，每次重载后请硬刷新（Ctrl+F5）或新开标签页。
    # 自检 502：先换端口「set ZHUPI_GRADIO_PORT=7861」，或关掉占用 7860 的旧进程，
    # 或关闭 Clash/VPN「系统代理」；仍失败请直接用 `python app.py`。
    if os.environ.get("GRADIO_WATCH_DIRS"):
        logging.warning(
            "已启用 Gradio 文件监视：保存代码会重载应用，请务必刷新浏览器页面，"
            "否则可能出现 KeyError（会话与组件 ID 不一致）。生产/长时间批改建议用 "
            "`python app.py` 而非 `gradio app.py`。"
        )
    app = build_ui()
    # 异步 handler（parse/grade）走队列，与 Gradio 官方推荐一致，减轻并发下状态异常概率
    app.queue()
    _listen_host = "127.0.0.1"
    _listen_port = int(os.environ.get("ZHUPI_GRADIO_PORT", "7860"))
    app.launch(
        server_name=_listen_host,
        server_port=_listen_port,
        share=False,
        blocked_paths=[str(Path(__file__).resolve().parent / ".env")],
        css=_APP_CSS,
    )
