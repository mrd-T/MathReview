"""朱批 ZhuPi · PocketFlow 节点定义（异步版本）

整体流程：
- Step 1 setup_flow：OCR -> ParseQuestion(mode=setup)
  老师上传题面/答卷 -> AI 解析 -> Gradio Dataframe 编辑确认 -> 答案模板

- Step 2 grade_flow（单份）：OCR -> MatchStudent -> ParallelGradeQuestionsNode -> HITL ... Output
  使用已确认的答案模板，只抽取学生作答；卷内题目 asyncio.gather 并发批改（LLM 全局 Semaphore 限流）

- Step 2 batch（多份并发）：StudentBatchFlow(AsyncParallelBatchFlow) 包 grade_flow
  多份学生卷通过 params["student_idx"] 隔离 shared 子上下文，asyncio.gather 并发

shared 隔离规则：
- 单卷模式（无 student_idx）：节点写入 shared 顶层 -> 兼容旧测试和 CLI
- 批量模式（有 student_idx）：节点写入 shared["batch_results"][idx]
- 通过 _ctx(shared, params) 统一寻址，节点代码不感知模式
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from pathlib import Path
from typing import Any

import matplotlib

# 服务端无界面：先切 Agg 后端，避免 Gradio/CLI 启动时弹窗
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from pocketflow import AsyncNode, Node , AsyncBatchNode  # noqa: E402
from utils import call_llm, call_ocr, pdf_loader  # noqa: E402
from utils.config import OUTPUT_DIR, load_prompt  # noqa: E402
from utils.display_labels import question_type_display, subject_display  # noqa: E402
from utils.knowledge_tag_cn import canonicalize_chart_knowledge_tags_list  # noqa: E402
from utils.grading import agrade_with_llm, grade_objective  # noqa: E402
from utils.prompt_builder import build_subjective_prompt  # noqa: E402

logger = logging.getLogger(__name__)


# 题型分类：用于 Router 决定走客观/主观分支
_OBJECTIVE_TYPES = {
    "choice", "judge", "single_choice", "multi_choice", "true_false",
    "fill_text","formula", "math_calc",
    "fill_number",
}
_SUBJECTIVE_TYPES = {"math_solve", "essay", "short_answer", "translation","code"}

# 评语 prompt 中客观题加餐：单行题干上限，整块总字符上限（防超长 prompt）
_OBJECTIVE_DIGEST_STEM_MAX = 160
_OBJECTIVE_DIGEST_TOTAL_CHARS = 10000
# 主观题按块进评语：单题题干摘要上限、整块总字符上限
_SUBJECTIVE_BLOCK_STEM_MAX = 140
_SUBJECTIVE_BLOCKS_TOTAL_CHARS = 10000


def _norm_comment_str_list(raw) -> list[str]:
    """批改 JSON 里列表/单字符串皆可，统一成非空字符串列表。"""
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if x is not None and str(x).strip()]
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    return []


def _brace_safe_for_prompt_format(text: str) -> str:
    """`comment.txt` 使用 str.format ：注入段落中若有 `{`/`}` 会误解析占位符。"""
    return str(text).replace("{", "[").replace("}", "]")


def _join_comment_fragments(parts: list[str], sep: str, empty_label: str = "无") -> str:
    """拼接列表并做 format 安全化；条目去空."""
    trimmed = [str(p).strip() for p in parts if p is not None and str(p).strip()]
    if not trimmed:
        return empty_label
    return _brace_safe_for_prompt_format(sep.join(trimmed))


def _objective_digest_for_comment(results: list[dict]) -> str:
    """客观题逐题块状文本，与 `_subjective_dim_blocks_for_comment` 同构，便于评语模型按题解析。

    路由与 ParallelGradeQuestionsNode 一致：非 `_SUBJECTIVE_TYPES` 即客观路径。
    每块：标题行含题号、题型、对错、得分；题干单独一行；再列判定与得分要点（与标题一致，便于机器/模型对齐）。
    """
    objective_rows = [
        r
        for r in results
        if str(r.get("type") or "").strip().lower() not in _SUBJECTIVE_TYPES
    ]

    def _qk(r: dict) -> tuple:
        q = r.get("qid")
        try:
            return (0, int(q))
        except (TypeError, ValueError):
            return (1, str(q))

    objective_rows.sort(key=_qk)

    if not objective_rows:
        return (
            "（本卷批改结果中无归入「客观路径」的题目；可能尚未批改或全部为主观题型；"
            "请结合对错比例与主观题按题块、错题知识点写评语。）"
        )

    blocks: list[str] = []
    for r in objective_rows:
        qid = r.get("qid", "?")
        ok_sym = "对" if r.get("is_correct") else "错"
        sc = r.get("score", 0)
        fs = r.get("full_score", 0)
        typ_zh = question_type_display(str(r.get("type") or ""))
        stem_raw = str(r.get("stem") or "").replace("\r", "").replace("\n", " ").strip()
        stem = stem_raw.replace("{", "[").replace("}", "]")
        if stem and len(stem) > _OBJECTIVE_DIGEST_STEM_MAX:
            stem = stem[: _OBJECTIVE_DIGEST_STEM_MAX] + "…"
        stem_line = stem if stem else "（题干未提供）"

        chunk_lines = [
            f"【Q{qid}｜{typ_zh}｜{ok_sym}｜得分 {sc}/{fs}】",
            f"题干摘要：{stem_line}",
            f"- 对错：{ok_sym}",
            f"- 得分：{sc}/{fs}",
        ]
        blocks.append("\n".join(chunk_lines))

    body = "\n\n".join(blocks)
    if len(body) <= _OBJECTIVE_DIGEST_TOTAL_CHARS:
        return body

    trimmed_bl: list[str] = []
    used = 0
    for blk in blocks:
        sep_cost = 2 if trimmed_bl else 0
        nl = len(blk) + sep_cost
        if used + nl > _OBJECTIVE_DIGEST_TOTAL_CHARS - 72:
            rest = len(blocks) - len(trimmed_bl)
            if rest > 0:
                trimmed_bl.append(
                    f"…（尚余 {rest} 道客观题块未展示；可依据已列题目写针对性反馈）"
                )
            break
        trimmed_bl.append(blk)
        used += nl
    return "\n\n".join(trimmed_bl)


def _subjective_dim_blocks_for_comment(results: list[dict]) -> str:
    """主观题逐题块状文本：同一题下「题干摘要｜得分｜亮点｜不足｜可选知识点」，便于评语模型对齐。

    仅包含 `_SUBJECTIVE_TYPES` 与并发批改器中「主观路径」一致的题目。"""
    subj_rows = [
        r for r in results if str(r.get("type") or "").strip().lower() in _SUBJECTIVE_TYPES
    ]

    def _qk(rr: dict) -> tuple:
        q = rr.get("qid")
        try:
            return (0, int(q))
        except (TypeError, ValueError):
            return (1, str(q))

    subj_rows.sort(key=_qk)

    if not subj_rows:
        return (
            "（本卷批改结果中无主观题型条目；请以客观概要及上方汇总「主要错误知识点」为主写评语。）"
        )

    blocks: list[str] = []
    for r in subj_rows:
        qid = r.get("qid", "?")
        typ_zh = question_type_display(str(r.get("type") or ""))
        ok_sym = "对" if r.get("is_correct") else "错"
        sc = r.get("score", 0)
        fs = r.get("full_score", 0)
        stem_raw = str(r.get("stem") or "").replace("\r", "").replace("\n", " ").strip()
        stem = stem_raw.replace("{", "[").replace("}", "]")
        if stem and len(stem) > _SUBJECTIVE_BLOCK_STEM_MAX:
            stem = stem[: _SUBJECTIVE_BLOCK_STEM_MAX] + "…"
        stem_line = stem if stem else "（题干未提供）"

        payload = r.get("subjective_payload") or {}
        hl = _norm_comment_str_list(payload.get("highlights"))
        wn = _norm_comment_str_list(payload.get("weaknesses"))
        kt = _norm_comment_str_list(payload.get("knowledge_tags"))
        hl_s = _join_comment_fragments(hl, sep="；")
        wn_s = _join_comment_fragments(wn, sep="；")
        kt_s = _join_comment_fragments(kt, sep="、") if kt else ""

        chunk_lines = [
            f"【Q{qid}｜{typ_zh}｜{ok_sym}｜得分 {sc}/{fs}】",
            f"题干摘要：{stem_line}",
            f"- 亮点：{hl_s}",
            f"- 不足：{wn_s}",
        ]
        if kt_s and kt_s != "无":
            chunk_lines.append(f"- 本题标注知识点：{kt_s}")
        blocks.append("\n".join(chunk_lines))

    body = "\n\n".join(blocks)
    if len(body) <= _SUBJECTIVE_BLOCKS_TOTAL_CHARS:
        return body

    trimmed_bl: list[str] = []
    used = 0
    for blk in blocks:
        sep_cost = 2 if trimmed_bl else 0  # "\n\n"
        nl = len(blk) + sep_cost
        if used + nl > _SUBJECTIVE_BLOCKS_TOTAL_CHARS - 72:
            rest = len(blocks) - len(trimmed_bl)
            if rest > 0:
                trimmed_bl.append(
                    f"…（尚余 {rest} 道主观题块未展示，以免影响长度；可依据已列题目写评语。）"
                )
            break
        trimmed_bl.append(blk)
        used += nl
    return "\n\n".join(trimmed_bl)


# 中文配置 matplotlib：避免饼图标签乱码
plt.rcParams["font.sans-serif"] = ["Noto Sans CJK SC", "Noto Sans CJK JP", "Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False


# =====================================================================
# shared 隔离 helper：根据 params["student_idx"] 路由到子上下文
# =====================================================================
def _ctx(shared: dict, params: dict | None = None) -> dict:
    """获取/创建当前学生卷的子上下文

    单卷模式（params 无 student_idx）：返回 shared 自身
    批量模式（params 有 student_idx）：返回 shared["batch_results"][idx]
    """
    if params and "student_idx" in params:
        idx = params["student_idx"]
        return shared.setdefault("batch_results", {}).setdefault(idx, {})
    return shared


# =====================================================================
# 1. OCRNode (AsyncNode)
# =====================================================================
class OCRNode(AsyncNode):
    """读取图片/PDF 并调用 OCR；多页 PDF 会按顺序拼接

    输入路径优先级：params["input_path"]（批量模式）> shared["input_path"]（单卷模式）
    """

    def __init__(self) -> None:
        super().__init__(max_retries=2, wait=1)

    async def prep_async(self, shared: dict) -> str:
        # 单科批改链路墙钟计时起点（只做 setdefault，避免节点重试时覆盖起点）
        if self.params.get("_zhupi_log_grade_wall_time"):
            ctx = _ctx(shared, self.params)
            ctx.setdefault("_grade_flow_wall_start_mono", time.perf_counter())
        return self.params.get("input_path") or shared["input_path"]

    async def exec_async(self, input_path: str) -> str:
        # PDF 多页 → 多张图片；单图 → 单元素列表
        _t_all = time.perf_counter()
        _t_pdf = time.perf_counter()
        image_paths = pdf_loader.to_image_paths(input_path, output_dir=OUTPUT_DIR)
        logger.info(
            "[OCR] 转图完成 pages=%d 用时 %.2fs (%s)",
            len(image_paths),
            time.perf_counter() - _t_pdf,
            Path(input_path).name,
        )
        texts: list[str] = []
        for i, p in enumerate(image_paths):
            _t_page = time.perf_counter()
            texts.append(await call_ocr.arecognize(p))
            logger.info(
                "[OCR] 第 %d/%d 页识别 %.2fs (%s)",
                i + 1,
                len(image_paths),
                time.perf_counter() - _t_page,
                Path(p).name,
            )
        logger.info("[OCR] exec_async 合计 %.2fs", time.perf_counter() - _t_all)
        return "\n".join(texts)

    async def post_async(self, shared: dict, prep_res: str, exec_res: str) -> str | None:
        ctx = _ctx(shared, self.params)
        ctx["ocr_text"] = exec_res
        ctx["input_path"] = prep_res          # 后续节点可能要用
        logger.info("[OCR] 识别完成 (%s)，长度 %d, 内容为：%s", Path(prep_res).name, len(exec_res), exec_res)
        return None


# =====================================================================
# 2. ParseQuestionNode (AsyncNode) - 仅 Step 1 setup 用
# =====================================================================
class ParseQuestionNode(AsyncNode):
    """OCR 文本 -> 结构化题目数组

    set_params 可用参数：
    - mode:        "setup"    解析题面/答卷，student_answer 留空（默认）
                   "homework" 解析家庭作业卷，student_answer 从 OCR 文本中提取
    - prompt_name: 覆盖使用的 prompt 文件名（不含 .txt）；
                   默认按 mode 自动选择（setup→parse_question, homework→parse_question_homework）

    若同输入路径存在同名 .json，优先读取 sidecar 以保证演示稳定。
    """

    # mode -> 默认 prompt 文件名映射
    _MODE_PROMPTS: dict[str, str] = {
        "setup": "parse_question",
        "homework": "parse_question_homework",
    }

    def __init__(self) -> None:
        super().__init__(max_retries=2, wait=1)

    async def prep_async(self, shared: dict) -> dict:
        ctx = _ctx(shared, self.params)
        mode = self.params.get("mode", "setup")
        # prompt_name 可显式覆盖，否则按 mode 自动映射；兜底使用 parse_question
        prompt_name = self.params.get("prompt_name") or self._MODE_PROMPTS.get(mode, "parse_question")
        return {
            "ocr_text": ctx.get("ocr_text", ""),
            "input_path": ctx.get("input_path", ""),
            "mode": mode,
            "prompt_name": prompt_name,
        }

    async def exec_async(self, prep_res: dict) -> list[dict]:
        # 演示稳定优先：input 同目录同名 .json 存在 → 直接用
        input_path = Path(prep_res["input_path"])
        sidecar_json = input_path.with_suffix(".json")
        if sidecar_json.exists():
            data = json.loads(sidecar_json.read_text(encoding="utf-8"))
            questions = data.get("questions", [])
            if questions:
                logger.info("[Parse] 使用同名 json 标准答案：%s", sidecar_json.name)
                return questions

        # 否则交给 LLM，使用 prep 阶段确定的 prompt
        prompt = load_prompt(prep_res["prompt_name"]).format(ocr_text=prep_res["ocr_text"])
        result = await call_llm.acall_llm(
            prompt, json_mode=True, log_label=prep_res["prompt_name"]
        )
        logger.info(f"LLM 返回结果为：{result}")
        res = None
        if isinstance(result, dict) and "questions" in result:
            res = result["questions"]
        if isinstance(result, list):
            res =  result
        if res is not None:
            return res
        raise ValueError(f"LLM 返回结构不符合预期：{type(result)}")

    async def post_async(self, shared: dict, prep_res: dict, exec_res: list[dict]) -> str | None:
        ctx = _ctx(shared, self.params)
        ctx["questions"] = exec_res
        ctx["_router_idx"] = 0
        logger.info(
            "[Parse] 解析得到 %d 道题（mode=%s, prompt=%s）",
            len(exec_res), prep_res["mode"], prep_res.get("prompt_name", "?"),
        )
        return None


# =====================================================================
# 3. MatchStudentAnswerNode (AsyncNode) - Step 2 新增
# =====================================================================
class MatchStudentAnswerNode(AsyncNode):
    """已确认题目集 + 学生卷 OCR 文本 -> 按 qid 把学生作答填回 questions

    输入：
      - shared/ctx["ocr_text"]: 学生卷 OCR
      - shared["answers_template"]: 老师确认的题目集（包含题号/题型/题干/标准答案）
    输出：
      - ctx["questions"]: 填好 student_answer 的完整 questions
      - ctx["_router_idx"] = 0
    """

    def __init__(self) -> None:
        super().__init__(max_retries=2, wait=1)

    async def prep_async(self, shared: dict) -> dict:
        ctx = _ctx(shared, self.params)
        return {
            "ocr_text": ctx.get("ocr_text", ""),
            "template": shared.get("answers_template", []),
        }

    async def exec_async(self, prep_res: dict) -> list[dict]:
        template: list[dict] = prep_res["template"]
        if not template:
            raise ValueError("answers_template 为空，无法批改；请先完成 Step 1 准备答案")

        lines = prep_res["ocr_text"].lstrip("\ufeff").strip().splitlines()
        if lines and lines[0].startswith("MathReview/"):
            code = lines[0].split("/", 1)[1].strip()
            pairs = [line.partition(":") for line in lines[1:] if line.strip()]
            answers = {k.strip(): v.strip() for k, sep, v in pairs if sep}
            if (len(pairs) != len(template) or set(answers) != {str(q["qid"]) for q in template}
                    or any(not q["stem"].startswith(f"[{code}] ") for q in template)):
                raise ValueError("请使用同一套测试题和答卷，每题一行，保留题号及冒号。")
            return [dict(q, student_answer=answers[str(q["qid"])]) for q in template]

        # 构造题目简介（仅题号+题干），让 LLM 按题号抽取学生作答
        question_brief = "\n".join(
            f"Q{q.get('qid')}: {q.get('stem', '')}" for q in template
        )
        prompt = load_prompt("match_student_answer").format(
            question_brief=question_brief,
            ocr_text=prep_res["ocr_text"],
        )
        # 耗时主要在 LLM：整卷 OCR + 全题干 brief，prompt 往往很长
        logger.info(
            "[Match] 即将调用 LLM：question_brief_chars=%d ocr_chars=%d template_n=%d",
            len(question_brief),
            len(prep_res.get("ocr_text") or ""),
            len(template),
        )
        student_map = await call_llm.acall_llm(
            prompt, json_mode=True, log_label="match_student"
        )
        if not isinstance(student_map, dict):
            raise ValueError(f"LLM 抽取学生作答返回非 dict：{type(student_map)}")

        # 把学生作答按 qid 填回题目集；template 是只读的，深拷贝一份
        questions: list[dict] = []
        for q in template:
            new_q = dict(q)
            qid_key = str(q.get("qid"))
            new_q["student_answer"] = student_map.get(qid_key, "") or new_q.get("student_answer", "")
            questions.append(new_q)
        return questions

    async def post_async(self, shared: dict, prep_res: dict, exec_res: list[dict]) -> str | None:
        ctx = _ctx(shared, self.params)
        ctx["questions"] = exec_res
        ctx["_router_idx"] = 0
        logger.info("[Match] 已抽取 %d 道题的学生作答", len(exec_res))
        return None


# =====================================================================
# 4. RouterNode (sync Node) - 单题分流
# =====================================================================
class RouterNode(Node):
    """逐题取出，按题型路由到客观/主观批改；所有题处理完返回 'done'"""

    def prep(self, shared: dict) -> tuple[int, list[dict]]:
        ctx = _ctx(shared, self.params)
        idx = ctx.get("_router_idx", 0)
        questions = ctx.get("questions", [])
        return idx, questions

    def exec(self, prep_res: tuple[int, list[dict]]) -> tuple[int, list[dict]]:
        return prep_res

    def post(self, shared: dict, prep_res: Any, exec_res: tuple[int, list[dict]]) -> str:
        ctx = _ctx(shared, self.params)
        idx, questions = exec_res

        if idx >= len(questions):
            logger.info("[Router] 所有题目处理完毕，进入后处理阶段")
            return "done"

        current_q = questions[idx]
        ctx["_current_question"] = current_q
        ctx["_router_idx"] = idx + 1

        qtype = (current_q.get("type") or "").lower()
        if qtype in _OBJECTIVE_TYPES:
            logger.info("[Router] Q%s 客观题 (%s)", current_q.get("qid"), qtype)
            return "obj"
        if qtype in _SUBJECTIVE_TYPES:
            logger.info("[Router] Q%s 主观题 (%s)", current_q.get("qid"), qtype)
            return "subj"
        logger.warning("[Router] Q%s 题型未知 (%s)，按客观题兜底", current_q.get("qid"), qtype)
        return "obj"


# =====================================================================
# 5. ObjectiveGradeNode (AsyncNode) - 三级分流 + 无答案 LLM 兜底
# =====================================================================
class ObjectiveGradeNode(AsyncNode):
    """客观题：standard_answer 非空走三级分流；为空走 LLM 兜底

    异步化原因：兜底分支会调 LLM（IO），需要 await。
    三级分流路径是纯 CPU，但放在 async 节点内不影响事件循环（无 await，瞬间完成）。
    """

    async def prep_async(self, shared: dict) -> dict:
        ctx = _ctx(shared, self.params)
        return ctx.get("_current_question", {})

    async def exec_async(self, q: dict) -> dict:
        standard = (q.get("standard_answer") or "").strip()
        full_score = float(q.get("full_score", 5))

        if standard == "":
            # LLM 兜底；透传 subject 以匹配学科角色
            logger.info("[ObjGrade] Q%s 无标准答案，走 LLM 兜底", q.get("qid"))
            result = await agrade_with_llm(
                stem=q.get("stem", ""),
                qtype=q.get("type", ""),
                student_answer=q.get("student_answer", ""),
                full_score=full_score,
                subject=q.get("subject", "other"),
            )
        else:
            # 三级分流（同步）
            result = grade_objective(
                student_answer=q.get("student_answer", ""),
                standard_answer=standard,
                qtype=q.get("type", ""),
                full_score=full_score,
                stem=q.get("stem", ""),
            )
        return result.to_dict()

    @staticmethod
    def build_grade_record(prep_res: dict, exec_res: dict) -> dict:
        """由 exec_async 结果组装 grade_results 条目（Router 路径与卷内并发路径共用）"""
        return {
            "qid": prep_res.get("qid"),
            "type": prep_res.get("type"),
            "stem": prep_res.get("stem"),
            "student_answer": prep_res.get("student_answer"),
            "standard_answer": prep_res.get("standard_answer"),
            "subject": prep_res.get("subject") or "other",
            "category": "objective",
            **exec_res,
        }

    async def post_async(self, shared: dict, prep_res: dict, exec_res: dict) -> str:
        ctx = _ctx(shared, self.params)
        record = self.build_grade_record(prep_res, exec_res)
        ctx.setdefault("grade_results", []).append(record)
        return "next"


# =====================================================================
# 6. SubjectiveGradeNode (AsyncNode)
# =====================================================================
class SubjectiveGradeNode(AsyncNode):
    """主观题：math_solve / short_answer / essay 走不同 Prompt，输出结构化 JSON"""

    def __init__(self) -> None:
        super().__init__(max_retries=2, wait=1)

    async def prep_async(self, shared: dict) -> dict:
        ctx = _ctx(shared, self.params)
        return ctx.get("_current_question", {})

    async def exec_async(self, q: dict) -> dict:
        # 通过 prompt_builder 按 (type, subject) 动态选模板并注入参数
        try:
            prompt = build_subjective_prompt(q)
        except Exception as e:
            logger.error("[SubjGrade] build_subjective_prompt 失败 qid=%s type=%s subject=%s: %r",
                     q.get("qid"), q.get("type"), q.get("subject"), e, exc_info=True)
            raise
        logger.debug("[SubjGrade] prompt 长度 %d", len(prompt))
        result = await call_llm.acall_llm(
            prompt,
            json_mode=True,
            log_label=f"subjective_Q{q.get('qid')}",
        )
        if not isinstance(result, dict):
            raise ValueError(f"主观题 LLM 输出非 JSON 字典：{type(result)}")
        return result

    async def exec_fallback_async(self, prep_res: dict, exc: Exception) -> dict:
        """LLM 重试仍失败 → 返回低置信度占位结果，保证流水线不断"""
        logger.warning("[SubjGrade] LLM 兜底失败：%s", exc,exc_info=True)
        return {
            "total_score": 0,
            "full_score": prep_res.get("full_score", 10),
            "_llm_failed": True,
            "error": str(exc),
        }

    @staticmethod
    def build_grade_record(prep_res: dict, exec_res: dict) -> dict:
        """由 exec_async / exec_fallback 结果组装 grade_results 条目（与 Router 路径一致）"""
        confidence = 0.0 if exec_res.get("_llm_failed") else 0.7
        is_correct = exec_res.get("total_score", 0) >= exec_res.get("full_score", 0) * 0.6
        return {
            "qid": prep_res.get("qid"),
            "type": prep_res.get("type"),
            "stem": prep_res.get("stem"),
            "student_answer": prep_res.get("student_answer"),
            "standard_answer": prep_res.get("standard_answer"),
            "subject": prep_res.get("subject") or "other",
            "category": "subjective",
            "is_correct": is_correct,
            "score": exec_res.get("total_score", 0),
            "full_score": exec_res.get("full_score", prep_res.get("full_score", 10)),
            "confidence": confidence,
            "method": "llm",
            "detail": "",
            "subjective_payload": exec_res,
        }

    async def post_async(self, shared: dict, prep_res: dict, exec_res: dict) -> str:
        ctx = _ctx(shared, self.params)
        record = self.build_grade_record(prep_res, exec_res)
        ctx.setdefault("grade_results", []).append(record)
        return "next"


# =====================================================================
# 6b. ParallelGradeQuestionsNode (AsyncNode) - 卷内并发批改
# =====================================================================


async def _exec_subjective_with_router_retries(node: "SubjectiveGradeNode", q: dict) -> dict:
    """直接调用 exec_async 时无 PocketFlow 包线重试；此处对齐 __init__(max_retries=2, wait=1)。"""
    last_exc: Exception | None = None
    max_retries = 2
    wait_s = 1
    for attempt in range(max_retries + 1):
        try:
            return await node.exec_async(q)
        except Exception as e:
            last_exc = e
            if attempt < max_retries:
                await asyncio.sleep(wait_s)
    assert last_exc is not None
    return await node.exec_fallback_async(q, last_exc)


class ParallelGradeQuestionsNode(AsyncNode):
    """对 ctx['questions'] 整卷 asyncio.gather 并发批改，结果顺序与列表一致。

    题型路由与 RouterNode 一致；主观题使用与 PocketFlow 一致的三轮尝试 + fallback。
    """

    async def prep_async(self, shared: dict) -> list[dict]:
        ctx = _ctx(shared, self.params)
        return list(ctx.get("questions", []) or [])

    async def exec_async(self, questions: list[dict]) -> list[dict]:
        if not questions:
            return []

        async def grade_one(q: dict) -> dict:
            qtype = (q.get("type") or "").lower()
            if qtype in _SUBJECTIVE_TYPES:
                subj_node = SubjectiveGradeNode()
                exec_res = await _exec_subjective_with_router_retries(subj_node, q)
                return SubjectiveGradeNode.build_grade_record(q, exec_res)
            # 未知题型按客观兜底（与 RouterNode 一致）
            obj_node = ObjectiveGradeNode()
            exec_res = await obj_node.exec_async(q)
            return ObjectiveGradeNode.build_grade_record(q, exec_res)

        # asyncio.gather 保证返回顺序与 questions 一致
        return await asyncio.gather(*(grade_one(q) for q in questions))

    async def post_async(self, shared: dict, prep_res: list[dict], exec_res: list[dict]) -> str | None:
        ctx = _ctx(shared, self.params)
        ctx["grade_results"] = exec_res
        ctx["_router_idx"] = len(prep_res)
        logger.info("[ParallelGrade] 并发批改完成 %d 题", len(exec_res))
        return None


# =====================================================================
# 7. HITLNode (sync Node)
# =====================================================================
class HITLNode(Node):
    """非阻塞 HITL：扫描置信度 < 阈值的结果写入复核队列"""

    HITL_THRESHOLD = 0.7

    def prep(self, shared: dict) -> list[dict]:
        ctx = _ctx(shared, self.params)
        return ctx.get("grade_results", [])

    def exec(self, results: list[dict]) -> list[dict]:
        return [r for r in results if r.get("confidence", 1.0) < self.HITL_THRESHOLD]

    def post(self, shared: dict, prep_res: list[dict], exec_res: list[dict]) -> str | None:
        ctx = _ctx(shared, self.params)
        ctx["review_queue"] = exec_res
        if exec_res:
            qids = [r.get("qid") for r in exec_res]
            logger.info("[HITL] %d 道题进入复核队列：%s", len(exec_res), qids)
        else:
            logger.info("[HITL] 无低置信度结果")
        return None


# =====================================================================
# 8. CommentGenerationNode (AsyncNode)
# =====================================================================
class CommentGenerationNode(AsyncNode):
    """聚合得分 + 错题知识点汇总 + 主观按题块亮点/不足 + 客观摘要 → LLM 总体评语"""

    async def prep_async(self, shared: dict) -> dict:
        ctx = _ctx(shared, self.params)
        results = ctx.get("grade_results", [])
        total_score = sum(r.get("score", 0) for r in results)
        total_full = sum(r.get("full_score", 0) for r in results)
        correct_count = sum(1 for r in results if r.get("is_correct"))

        weak_tags: list[str] = []
        for r in results:
            payload = r.get("subjective_payload") or {}
            if not r.get("is_correct"):
                weak_tags.extend(payload.get("knowledge_tags", []) or [])

        subjective_dim_blocks = _subjective_dim_blocks_for_comment(results)
        objective_digest = _objective_digest_for_comment(results)

        return {
            "total_score": total_score,
            "total_full": total_full,
            "correct_count": correct_count,
            "total_count": len(results),
            "weak_tags": _join_comment_fragments(weak_tags, sep="、"),
            "subjective_dim_blocks": _brace_safe_for_prompt_format(subjective_dim_blocks),
            "objective_digest": _brace_safe_for_prompt_format(objective_digest),
        }

    async def exec_async(self, prep_res: dict) -> str:
        if call_llm.is_llm_mock():
            return (f"离线统计：答对 {prep_res['correct_count']}/{prep_res['total_count']} 题，"
                    f"得分 {prep_res['total_score']:g}/{prep_res['total_full']:g}。请对照逐题明细复核。")
        prompt = load_prompt("comment").format(**prep_res)
        return await call_llm.acall_llm(prompt, json_mode=False, log_label="comment")

    async def post_async(self, shared: dict, prep_res: dict, exec_res: str) -> str | None:
        ctx = _ctx(shared, self.params)
        ctx["overall_comment"] = exec_res
        logger.info("[Comment] 评语生成完成，长度 %d", len(exec_res))
        return None


# =====================================================================
# 9. KnowledgeTagNode (sync Node)
# =====================================================================
class KnowledgeTagNode(Node):
    """聚合所有题目的知识点标签；客观题用关键词字典补充"""

    _KEYWORD_TAGS: dict[str, list[str]] = {
        "方程": ["解方程"],
        "移项": ["移项"],
        "cm": ["单位换算"],
        "m =": ["单位换算"],
        "诗": ["古诗文知识点"],
        "作者": ["文学常识"],
    }

    def prep(self, shared: dict) -> list[dict]:
        ctx = _ctx(shared, self.params)
        return ctx.get("grade_results", [])

    def exec(self, results: list[dict]) -> dict:
        per_question_tags: list[dict] = []
        all_tags_counter: Counter[str] = Counter()
        wrong_tags_counter: Counter[str] = Counter()

        for r in results:
            tags: list[str] = []
            payload = r.get("subjective_payload") or {}
            tags.extend(payload.get("knowledge_tags", []) or [])

            stem = r.get("stem", "") or ""
            for kw, kw_tags in self._KEYWORD_TAGS.items():
                if kw in stem:
                    tags.extend(kw_tags)

            # LLM 常输出英文短语；在学情饼图入账前映射为简体中文（教辅常用说法）
            tags = canonicalize_chart_knowledge_tags_list(tags)
            tags = list(dict.fromkeys(tags))
            per_question_tags.append({"qid": r.get("qid"), "tags": tags})
            all_tags_counter.update(tags)
            if not r.get("is_correct"):
                wrong_tags_counter.update(tags)

        return {
            "per_question": per_question_tags,
            "all_tags": dict(all_tags_counter),
            "wrong_tags": dict(wrong_tags_counter),
        }

    def post(self, shared: dict, prep_res: list[dict], exec_res: dict) -> str | None:
        ctx = _ctx(shared, self.params)
        ctx["knowledge_tags"] = exec_res
        logger.info("[KnowledgeTag] 错题知识点：%s", exec_res["wrong_tags"])
        return None


# =====================================================================
# 10. LearningAnalysisNode (sync Node)
# =====================================================================
class LearningAnalysisNode(Node):
    """生成知识点错误分布饼图 + 题型正确率柱状图 + 各学科正确率/得分率柱状图

    批量模式下，每个学生卷输出独立的图（用 student_idx 命名），
    避免并发写入同一文件。
    """

    def prep(self, shared: dict) -> dict:
        ctx = _ctx(shared, self.params)
        return {
            "results": ctx.get("grade_results", []),
            "wrong_tags": (ctx.get("knowledge_tags") or {}).get("wrong_tags", {}),
            "student_idx": self.params.get("student_idx"),
        }

    def exec(self, prep_res: dict) -> dict:
        results = prep_res["results"]
        if not results:
            return {"summary": {}, "pie_path": None, "bar_path": None, "subject_bar_path": None}

        _t_exec = time.perf_counter()
        df = pd.DataFrame(results)

        total_full = float(df["full_score"].sum())
        total_score = float(df["score"].sum())
        accuracy = float(df["is_correct"].mean()) if len(df) else 0.0
        # 规范化学科键，供分组与概要
        subs = [(str(r.get("subject") or "other")).strip().lower() or "other" for r in results]
        df["_subject_norm"] = subs

        by_subject: dict[str, dict[str, float]] = {}
        for sk, grp in df.groupby("_subject_norm", dropna=False):
            fq = float(grp["full_score"].sum())
            sq = float(grp["score"].sum())
            by_subject[str(sk)] = {
                "accuracy": round(float(grp["is_correct"].mean()), 3) if len(grp) else 0.0,
                "score_rate": round(sq / fq, 3) if fq > 0 else 0.0,
            }

        summary = {
            "total_score": total_score,
            "total_full": total_full,
            "accuracy": round(accuracy, 3),
            "by_type": df.groupby("type")["is_correct"].mean().round(3).to_dict(),
            "by_subject": by_subject,
        }

        # 用 student_idx 给图命名以避免并发覆盖；单卷模式后缀为 "single"
        suffix = f"s{prep_res['student_idx']}" if prep_res["student_idx"] is not None else "single"

        pie_path: str | None = None
        wrong_tags = prep_res["wrong_tags"]
        if wrong_tags:
            fig1, ax1 = plt.subplots(figsize=(6, 6))
            ax1.pie(
                list(wrong_tags.values()),
                labels=list(wrong_tags.keys()),
                autopct="%1.1f%%",
                startangle=90,
            )
            ax1.set_title("错题知识点分布")
            pie_path = str(OUTPUT_DIR / f"knowledge_pie_{suffix}.png")
            fig1.savefig(pie_path, dpi=120, bbox_inches="tight")
            plt.close(fig1)

        type_acc = df.groupby("type")["is_correct"].mean()
        n_types = len(type_acc)
        # 动态宽度：每个题型至少 0.8 英寸，保底 6 英寸，上限 20 英寸
        fig_w = max(6, min(n_types * 0.8, 20))
        fig2, ax2 = plt.subplots(figsize=(fig_w, 4))
        x_idx = range(len(type_acc))
        ax2.bar(x_idx, type_acc.values)
        ax2.set_ylim(0, 1.15)   # 顶部留出空间显示百分比标签
        ax2.set_ylabel("正确率")
        ax2.set_title("各题型正确率")
        # 横轴展示中文题型（与 Gradio 表格一致）
        labels_zh = [question_type_display(str(t)) for t in type_acc.index]
        rotation = 45 if n_types > 6 else 0
        ha = "right" if rotation else "center"
        ax2.set_xticks(list(x_idx))
        ax2.set_xticklabels(labels_zh, rotation=rotation, ha=ha)
        for i, v in enumerate(type_acc.values):
            ax2.text(i, v + 0.02, f"{v:.0%}", ha="center", va="bottom")
        bar_path = str(OUTPUT_DIR / f"type_bar_{suffix}.png")
        fig2.savefig(bar_path, dpi=120, bbox_inches="tight")
        plt.close(fig2)

        # ---------- 各学科：题粒度正确率 + 满分加权得分率（并排柱） ----------
        subject_bar_path: str | None = None
        sub_acc = df.groupby("_subject_norm", dropna=False)["is_correct"].mean()
        full_by_sub = df.groupby("_subject_norm", dropna=False)["full_score"].sum()
        score_by_sub = df.groupby("_subject_norm", dropna=False)["score"].sum()
        all_sub_keys = sorted(set(sub_acc.index) | set(full_by_sub.index))
        if all_sub_keys:
            acc_vals = [
                float(sub_acc.loc[k]) if k in sub_acc.index else 0.0
                for k in all_sub_keys
            ]
            sr_vals = []
            for k in all_sub_keys:
                fq = float(full_by_sub.loc[k]) if k in full_by_sub.index else 0.0
                sq = float(score_by_sub.loc[k]) if k in score_by_sub.index else 0.0
                sr_vals.append(sq / fq if fq > 0 else 0.0)
            n_sub = len(all_sub_keys)
            fig_w = max(6, min(n_sub * 0.95, 20))
            fig3, ax3 = plt.subplots(figsize=(fig_w, 4.2))
            x_idx3 = np.arange(n_sub)
            w = min(0.35, 0.8 / max(n_sub, 1))
            ax3.bar(x_idx3 - w / 2, acc_vals, width=w, label="正确率（题）")
            ax3.bar(x_idx3 + w / 2, sr_vals, width=w, label="得分率（加权）")
            ax3.set_ylim(0, 1.15)
            ax3.set_ylabel("比例")
            ax3.set_title("各学科正确率与得分率")
            ax3.set_xticks(list(x_idx3))
            lbl3 = [subject_display(str(k)) for k in all_sub_keys]
            rot3 = 45 if n_sub > 6 else 0
            ha3 = "right" if rot3 else "center"
            ax3.set_xticklabels(lbl3, rotation=rot3, ha=ha3)
            ax3.legend(loc="upper right", fontsize="small")
            for i in range(n_sub):
                ax3.text(
                    float(x_idx3[i]) - w / 2,
                    acc_vals[i] + 0.02,
                    f"{acc_vals[i]:.0%}",
                    ha="center",
                    va="bottom",
                    fontsize="x-small",
                )
                ax3.text(
                    float(x_idx3[i]) + w / 2,
                    sr_vals[i] + 0.02,
                    f"{sr_vals[i]:.0%}",
                    ha="center",
                    va="bottom",
                    fontsize="x-small",
                )
            subject_bar_path = str(OUTPUT_DIR / f"subject_bar_{suffix}.png")
            fig3.savefig(subject_bar_path, dpi=120, bbox_inches="tight")
            plt.close(fig3)

        logger.info(
            "[LearningAnalysis] 绘图与统计 %.2fs (n=%d 题)",
            time.perf_counter() - _t_exec,
            len(results),
        )
        return {
            "summary": summary,
            "pie_path": pie_path,
            "bar_path": bar_path,
            "subject_bar_path": subject_bar_path,
        }

    def post(self, shared: dict, prep_res: dict, exec_res: dict) -> str | None:
        ctx = _ctx(shared, self.params)
        ctx["analysis_report"] = exec_res
        logger.info(
            "[LearningAnalysis] accuracy=%.2f, pie=%s subject_bar=%s",
            exec_res.get("summary", {}).get("accuracy", 0),
            exec_res.get("pie_path"),
            exec_res.get("subject_bar_path"),
        )
        return None


# =====================================================================
# 11. OutputNode (sync Node)
# =====================================================================
class OutputNode(Node):
    """把当前 ctx 的所有产出整理成对外的标准结构"""

    def prep(self, shared: dict) -> dict:
        return _ctx(shared, self.params)

    def exec(self, ctx: dict) -> dict:
        return {
            "ocr_text": ctx.get("ocr_text", ""),
            "questions": ctx.get("questions", []),
            "grade_results": ctx.get("grade_results", []),
            "review_queue": ctx.get("review_queue", []),
            "overall_comment": ctx.get("overall_comment", ""),
            "knowledge_tags": ctx.get("knowledge_tags", {}),
            "analysis_report": ctx.get("analysis_report", {}),
        }

    def post(self, shared: dict, prep_res: dict, exec_res: dict) -> str | None:
        ctx = _ctx(shared, self.params)
        # 单科流程：从 OCR prep 打点至此的总墙钟（含 OCR / LLM / 后处理）
        if self.params.get("_zhupi_log_grade_wall_time"):
            start = ctx.pop("_grade_flow_wall_start_mono", None)
            if start is not None:
                elapsed = time.perf_counter() - start
                idx = self.params.get("student_idx")
                path = prep_res.get("input_path") or ""
                fname = Path(path).name if path else ""
                logger.info(
                    "[GradeFlow] wall_time=%.2fs student_idx=%s file=%s",
                    elapsed,
                    idx if idx is not None else "single",
                    fname or "?",
                )
        ctx["final_output"] = exec_res
        return None


# ---batch mode---
class GradePapersBatchNode(AsyncNode):
    """
    批量批改节点（Batch风格）：
    1) prep_async: 组装每份试卷任务
    2) exec_async: 逐份运行单卷 grade flow（先串行，稳定后可并发）
    3) post_async: 汇总到 shared["batch_results"]
    """
    async def prep_async(self, shared: dict) -> list[dict]:
        # 输入：student_paths + answers_template
        student_paths = shared.get("student_paths", [])
        answers_template = shared.get("answers_template", [])
        if not answers_template:
            raise ValueError("answers_template 为空，无法批改")
        # 每个元素代表一个 batch 任务
        return [
            {"student_idx": idx, "input_path": str(path), "answers_template": answers_template}
            for idx, path in enumerate(student_paths)
        ]
    async def exec_async(self, batch_items: list[dict]) -> list[dict]:
        # 当前逐份串行：日志清晰、避免打爆上游 API；多卷总耗时可加总对比。
        # 优化方向：在 API 限额允许下用 asyncio.gather 并发多份 create_grade_flow()，
        # 或为「抽取作答」单独降 prompt 长度（截断题干）以缩短 match_student 耗时。
        results = []
        _t_batch = time.perf_counter()
        for item in batch_items:
            # 复用你已有单卷流程，避免重复实现 Router/打分/HITL/分析
            from flow import create_grade_flow

            _t_one = time.perf_counter()
            flow = create_grade_flow()
            one_shared = {
                "input_path": item["input_path"],
                "answers_template": item["answers_template"],
            }
            await flow.run_async(one_shared)
            logger.info(
                "[BatchGrade] student_idx=%s 单卷全流程 %.2fs (%s)",
                item["student_idx"],
                time.perf_counter() - _t_one,
                Path(item["input_path"]).name,
            )
            results.append({
                "student_idx": item["student_idx"],
                "input_path": item["input_path"],
                "final_output": one_shared.get("final_output", {}),
            })
        logger.info(
            "[BatchGrade] 本批共 %d 份，合计 %.2fs",
            len(batch_items),
            time.perf_counter() - _t_batch,
        )
        return results
    async def post_async(self, shared: dict, prep_res: list[dict], exec_res: list[dict]) -> str | None:
        # 汇总输出格式保持兼容，减少 app.py/main.py 改动
        batch_results = shared.setdefault("batch_results", {})
        for r in exec_res:
            idx = r["student_idx"]
            batch_results[idx] = {
                "input_path": r["input_path"],
                "final_output": r["final_output"],
            }
        return None