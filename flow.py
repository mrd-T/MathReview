"""朱批 ZhuPi · Flow 装配（异步版本）

提供五个工厂函数：
- create_setup_flow()       Step 1：单份题面/答卷 → 题目集
- create_grade_flow()       Step 2：单份学生卷 → 完整批改产出
- create_batch_grade_flow() Step 2 批量：多份学生卷并发批改
- create_homework_flow()    家庭作业单卷端到端：OCR → 一步提取题目+作答 → LLM 判题
- create_flow()             旧端到端：兼容旧测试 / CLI 一步到位 demo

所有 flow 均为 AsyncFlow / AsyncParallelBatchFlow，需要通过
`asyncio.run(flow.run_async(shared))` 调用。
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from pocketflow import AsyncFlow, AsyncParallelBatchFlow

_log = logging.getLogger(__name__)

from nodes import (
    CommentGenerationNode,
    HITLNode,
    KnowledgeTagNode,
    LearningAnalysisNode,
    MatchStudentAnswerNode,
    OCRNode,
    OutputNode,
    ParallelGradeQuestionsNode,
    ParseQuestionNode,
)


def _build_post_chain():
    """批改完成后的公共后处理链路（HITL → Comment → Tag → Analysis → Output）

    返回链路头节点（HITL），调用方将该头接在批改尾节点之后即可。
    """
    hitl = HITLNode()
    comment = CommentGenerationNode()
    tag = KnowledgeTagNode()
    analysis = LearningAnalysisNode()
    output = OutputNode()
    hitl >> comment >> tag >> analysis >> output
    return hitl


# ---------- Step 1: 准备答案 ----------

def create_setup_flow() -> AsyncFlow:
    """Step 1：上传题面/答卷 → OCR → LLM 解析为题目集

    输入：shared["input_path"]
    输出：shared["questions"]（含老师可编辑的标准答案）
    """
    ocr = OCRNode()
    parse = ParseQuestionNode()

    ocr >> parse
    return AsyncFlow(start=ocr)


# ---------- Step 2: 单份学生卷批改 ----------

def create_grade_flow() -> AsyncFlow:
    """Step 2 单份：用确认后的答案模板批改一份学生卷

    输入：
      - shared["input_path"]（或 params["input_path"]，批量模式下由 BatchFlow 注入）
      - shared["answers_template"]（老师确认的题目集）
    输出：
      - 单卷模式：shared["final_output"] 等顶层字段
      - 批量模式：shared["batch_results"][student_idx] 内的同名字段
    """
    ocr = OCRNode()
    match = MatchStudentAnswerNode()
    parallel_grade = ParallelGradeQuestionsNode()

    ocr >> match >> parallel_grade >> _build_post_chain()

    flow = AsyncFlow(start=ocr)
    # 批改全流程墙钟日志：OCR 首节点打点 → Output 收尾（与 Step1 setup 区分）
    flow.set_params({"_zhupi_log_grade_wall_time": True})
    return flow


# ---------- Step 2 批量：多份学生卷并发 ----------

class StudentBatchFlow(AsyncParallelBatchFlow):
    """N 份学生卷并发批改

    输入：shared["student_paths"]（list[str]）
    输出：shared["batch_results"][idx] 各自隔离；
    `run_async` 结束后写入 `_zhupi_batch_wall_secs`（整批秒数）便于导出与审计日志。
    """

    async def run_async(self, shared: dict):  # noqa: ANN001 — 与父类返回值一致
        """打点：单次「答案模板批量批改」端到端墙钟（含并发子 flow）。"""
        paths = shared.get("student_paths", []) or []
        n = len(paths)
        preview = ",".join(Path(str(p)).name for p in paths[:12])
        if n > 12:
            preview += f"|+{n - 12}more"

        wall0 = time.perf_counter()
        try:
            out = await super().run_async(shared)
        except BaseException:
            invoke = shared.get("_zhupi_batch_log_source", "?")
            _log.info(
                "[BatchGrade] invoke=%s mode=answers_template status=FAIL wall_s=%.2fs papers=%d sample=[%s]",
                invoke,
                time.perf_counter() - wall0,
                n,
                preview,
            )
            raise

        elapsed = time.perf_counter() - wall0
        shared["_zhupi_batch_wall_secs"] = round(elapsed, 3)
        invoke = shared.get("_zhupi_batch_log_source", "?")
        _log.info(
            "[BatchGrade] invoke=%s mode=answers_template status=OK wall_s=%.2fs papers=%d avg_s=%.2fs sample=[%s]",
            invoke,
            elapsed,
            n,
            elapsed / n if n else 0.0,
            preview,
        )
        return out

    async def prep_async(self, shared: dict) -> list[dict]:
        paths = shared.get("student_paths", [])
        return [
            {"student_idx": i, "input_path": str(p)}
            for i, p in enumerate(paths)
        ]


def create_batch_grade_flow() -> StudentBatchFlow:
    """构造批量批改 Flow

    内部用 create_grade_flow() 装配的子流程为基础，BatchFlow 通过 prep_async
    展开 N 份学生卷为 asyncio.gather 并发执行。
    """
    inner = create_grade_flow()
    batch = StudentBatchFlow(start=inner.start_node)
    # 必须把内层 Flow 的 params 合并到 BatchFlow：否则仅复用 start_node 会丢失计时等开关
    batch.set_params(dict(inner.params))
    return batch

# def create_batch_grade_flow() -> AsyncFlow:
#     batch_node = GradePapersBatchNode()
#     return AsyncFlow(start=batch_node)


# ---------- 家庭作业端到端（无标准答案，单卷） ----------

def create_homework_flow() -> AsyncFlow:
    """家庭作业单卷流水线：OCR → Parse(homework) → 卷内并发批改 → Output

    适用场景：未经过 Step 1 题面提取与审核，直接上传学生作业卷。
    ParseQuestionNode 使用 parse_question_homework 提示词，
    同时从 OCR 文本中提取题目结构与学生作答（standard_answer 留空由 LLM 兜底判题）。

    注意：PocketFlow 的 _orch_async 会在每个节点执行前调用 curr.set_params(flow_params)，
    把 Flow 自身的 params 传播给所有子节点。因此必须把 mode 设在 Flow 对象上，
    而非提前 set_params 在 ParseQuestionNode 上（后者会被 Flow runner 覆盖）。
    """
    ocr = OCRNode()
    parse = ParseQuestionNode()
    parallel_grade = ParallelGradeQuestionsNode()

    ocr >> parse >> parallel_grade >> _build_post_chain()

    flow = AsyncFlow(start=ocr)
    # 把 mode 设在 Flow 上，_orch_async 会将其传播到每个子节点的 set_params
    flow.set_params({"mode": "homework", "_zhupi_log_grade_wall_time": True})
    return flow


# ---------- 旧端到端（兼容） ----------

def create_flow() -> AsyncFlow:
    """旧端到端单卷流水线：OCR → Parse → 卷内并发批改 → Output

    依赖输入文件存在同名 .json sidecar 提供完整题目集（含 student_answer），
    跳过 MatchStudentAnswerNode；用于 CLI 快速 demo / 旧测试兼容。
    """
    ocr = OCRNode()
    parse = ParseQuestionNode()
    parallel_grade = ParallelGradeQuestionsNode()

    ocr >> parse >> parallel_grade >> _build_post_chain()

    flow = AsyncFlow(start=ocr)
    flow.set_params({"_zhupi_log_grade_wall_time": True})
    return flow
