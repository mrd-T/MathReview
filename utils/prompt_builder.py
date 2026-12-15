"""prompt_builder.py — 动态参数注入模块

职责：
  根据题目的 (type, subject) 组合，从配置表中查找对应的动态参数，
  再将参数注入通用模板，构建最终 prompt 字符串。

设计原则：
  - 配置表（数据）与模板（结构）分离；新增学科/题型只改本文件配置，不改模板和节点。
  - 查找时按 (qtype, subject) → (qtype, 相近学科) → 全局默认，三级降级。
  - 两种主观结构分别对应独立模板文件，避免强行合并导致输出 schema 混乱：
      * prompt_subjective_steps.txt  ← 步骤式（数学解答、编程、翻译等）
      * prompt_subjective_dims.txt   ← 维度式（分析/短答/作文等）
"""

from __future__ import annotations

from utils.config import load_prompt


# ── 学科 → 教师角色（用于模板 {subject_role} 占位符） ──────────────────────────
_SUBJECT_ROLE: dict[str, str] = {
    "math":    "数学教师",
    "chinese": "语文教师",
    "english": "英语教师",
    "physics": "物理教师",
    "other":   "学科教师",
}

# ── qtype → 题型补充说明行（注入客观题模板 {type_guidance}，空串表示无额外提示） ──
_OBJECTIVE_TYPE_GUIDANCE: dict[str, str] = {
    "choice":       "",
    "single_choice": "",
    "multi_choice": "\n注意：多选题，选项顺序不计，全部选对才得满分。",
    "judge":        "\n注意：判断题只需判断对/错（√/×均可）。",
    "true_false":   "\n注意：判断题只需判断对/错（√/×均可）。",
    "fill_text":    "",
    "fill_blank":   "",
    "fill_number":  "",
    "formula":      "\n注意：本题为公式/表达式填空，等价写法（如 ½ 与 0.5）均视为正确。",
    "math_calc":    "\n注意：本题为计算题，请逐步验算是否正确。",
}

# ── dimensions_schema_block 片段：各维度条目（注入 prompt_subjective_dims.txt） ──
# 值为多行字符串，包含真实 { } 字符，直接替换后 LLM 能看到正确 JSON 样例。
_DIM_SCHEMA: dict[str, str] = {
    "chinese_analysis": (
        '    "审题理解": {"score": <int>, "full": <int>, "comment": "<点评>"},\n'
        '    "文本依据": {"score": <int>, "full": <int>, "comment": "<点评>"},\n'
        '    "分析逻辑": {"score": <int>, "full": <int>, "comment": "<点评>"},\n'
        '    "表达规范": {"score": <int>, "full": <int>, "comment": "<点评>"}'
    ),
    "english_analysis": (
        '    "审题理解": {"score": <int>, "full": <int>, "comment": "<点评>"},\n'
        '    "内容要点": {"score": <int>, "full": <int>, "comment": "<点评>"},\n'
        '    "语言准确": {"score": <int>, "full": <int>, "comment": "<点评>"},\n'
        '    "表达流利": {"score": <int>, "full": <int>, "comment": "<点评>"}'
    ),
    "chinese_essay": (
        '    "主旨立意": {"score": <int>, "full": <int>, "comment": "<点评>"},\n'
        '    "结构布局": {"score": <int>, "full": <int>, "comment": "<点评>"},\n'
        '    "语言表达": {"score": <int>, "full": <int>, "comment": "<点评>"},\n'
        '    "字数规范": {"score": <int>, "full": <int>, "comment": "<点评>"}'
    ),
    "english_essay": (
        '    "主旨立意": {"score": <int>, "full": <int>, "comment": "<点评>"},\n'
        '    "结构布局": {"score": <int>, "full": <int>, "comment": "<点评>"},\n'
        '    "语言准确": {"score": <int>, "full": <int>, "comment": "<点评>"},\n'
        '    "词汇语法": {"score": <int>, "full": <int>, "comment": "<点评>"}'
    ),
    "general_dims": (
        '    "内容理解": {"score": <int>, "full": <int>, "comment": "<点评>"},\n'
        '    "分析逻辑": {"score": <int>, "full": <int>, "comment": "<点评>"},\n'
        '    "表达规范": {"score": <int>, "full": <int>, "comment": "<点评>"}'
    ),
}


# ── 主观题配置表：(qtype, subject) → 完整参数字典 ─────────────────────────────
# "template" 取值 "steps" 或 "dims"，对应不同模板文件。
_SUBJECTIVE_CONFIG: dict[tuple[str, str], dict] = {
    # ---- 数学解答题 ----
    ("math_solve", "math"): {
        "template": "steps",
        "subject_role": "数学教师",
        "rubric_block": (
            "要求：\n"
            "1. 按解题步骤逐步拆分，每步给出得分、满分和点评\n"
            "2. 标注涉及的核心知识点（knowledge_tags）\n"
            "3. 给出针对学生薄弱点的改进建议（suggestion）\n"
            "4. 若 standard_answer 为空，请基于数学知识自行评判"
        ),
    },
    # ---- 语文简答/阅读分析 ----
    ("short_answer", "chinese"): {
        "template": "dims",
        "subject_role": "语文教师",
        "rubric_block": (
            "要求：从「审题理解、文本依据、分析逻辑、表达规范」四个维度评分，"
            "给出亮点（highlights）与不足（weaknesses）、知识点标签及改进建议。\n"
            "若 standard_answer 为空，请基于语文学科知识自行评判。"
        ),
        "dimensions_schema_block": _DIM_SCHEMA["chinese_analysis"],
    },
    # ---- 英语简答 ----
    ("short_answer", "english"): {
        "template": "dims",
        "subject_role": "英语教师",
        "rubric_block": (
            "要求：从「审题理解、内容要点、语言准确、表达流利」四个维度评分，"
            "给出亮点（highlights）与不足（weaknesses）、知识点标签及改进建议。\n"
            "若 standard_answer 为空，请基于英语学科知识自行评判。"
        ),
        "dimensions_schema_block": _DIM_SCHEMA["english_analysis"],
    },
    # ---- 数学简答（有解题过程，复用步骤模板） ----
    ("short_answer", "math"): {
        "template": "steps",
        "subject_role": "数学教师",
        "rubric_block": (
            "要求：\n"
            "1. 按解题步骤逐步拆分，每步给出得分、满分和点评\n"
            "2. 标注涉及的核心知识点（knowledge_tags）\n"
            "3. 给出针对学生薄弱点的改进建议（suggestion）\n"
            "4. 若 standard_answer 为空，请基于数学知识自行评判"
        ),
    },
    # ---- 语文作文 ----
    ("essay", "chinese"): {
        "template": "dims",
        "subject_role": "语文教师",
        "rubric_block": (
            "要求：从「主旨立意、结构布局、语言表达、字数规范」四个维度评分，"
            "给出亮点（highlights）与不足（weaknesses）、知识点标签及个性化建议。\n"
            "若 standard_answer 为空，请基于作文评分标准自行评判。"
        ),
        "dimensions_schema_block": _DIM_SCHEMA["chinese_essay"],
    },
    # ---- 英语作文 ----
    ("essay", "english"): {
        "template": "dims",
        "subject_role": "英语教师",
        "rubric_block": (
            "要求：从「主旨立意、结构布局、语言准确、词汇语法」四个维度评分，"
            "给出亮点（highlights）与不足（weaknesses）、知识点标签及个性化建议。\n"
            "若 standard_answer 为空，请基于英语写作评分标准自行评判。"
        ),
        "dimensions_schema_block": _DIM_SCHEMA["english_essay"],
    },
    # ---- 英语翻译 ----
    ("translation", "english"): {
        "template": "steps",
        "subject_role": "英语教师",
        "rubric_block": (
            "要求：\n"
            "1. 按翻译要点（信达雅）逐步评分\n"
            "2. 标注涉及的核心语法/词汇知识点（knowledge_tags）\n"
            "3. 给出针对学生翻译薄弱点的改进建议（suggestion）\n"
            "4. 若 standard_answer 为空，请基于英语翻译标准自行评判"
        ),
    },
    # ---- 编程题 ----
    ("code", "other"): {
        "template": "steps",
        "subject_role": "信息技术教师",
        "rubric_block": (
            "要求：\n"
            "1. 按代码逻辑（功能正确性、代码规范、边界处理）逐步评分\n"
            "2. 标注涉及的核心编程知识点（knowledge_tags）\n"
            "3. 给出针对学生代码薄弱点的改进建议（suggestion）\n"
            "4. 若 standard_answer 为空，请基于编程规范自行评判"
        ),
    },
}

# 全局兜底参数（未命中任何配置时使用）
_DEFAULT_STEPS_PARAMS: dict = {
    "template": "steps",
    "subject_role": "学科教师",
    "rubric_block": (
        "要求：\n"
        "1. 按解题步骤逐步拆分，每步给出得分、满分和点评\n"
        "2. 标注涉及的核心知识点（knowledge_tags）\n"
        "3. 给出针对学生薄弱点的改进建议（suggestion）\n"
        "4. 若 standard_answer 为空，请基于学科知识自行评判"
    ),
}

_DEFAULT_DIMS_PARAMS: dict = {
    "template": "dims",
    "subject_role": "学科教师",
    "rubric_block": (
        "要求：从多个维度评分，给出亮点（highlights）与不足（weaknesses）、"
        "知识点标签及改进建议。\n若 standard_answer 为空，请基于学科知识自行评判。"
    ),
    "dimensions_schema_block": _DIM_SCHEMA["general_dims"],
}


# ── 内部：按三级降级策略查找主观题参数 ───────────────────────────────────────
def _get_subjective_params(qtype: str, subject: str) -> dict:
    """(qtype, subject) → 参数字典，三级降级：
    1. 精确匹配 (qtype, subject)
    2. 同 qtype 的近似学科（other / math / chinese 顺序）
    3. 题型全局默认（essay → dims，其余 → steps）
    """
    qt = (qtype or "").lower().strip()
    subj = (subject or "other").lower().strip()

    # 精确匹配
    params = _SUBJECTIVE_CONFIG.get((qt, subj))
    if params:
        return params

    # 同 qtype 降级：优先 other，再依次尝试其他通用学科
    for fallback_subj in ("other", "math", "chinese", "english"):
        params = _SUBJECTIVE_CONFIG.get((qt, fallback_subj))
        if params:
            return params

    # 全局默认：作文题用维度模板，其余用步骤模板
    return _DEFAULT_DIMS_PARAMS if qt == "essay" else _DEFAULT_STEPS_PARAMS


# ── 公开 API ──────────────────────────────────────────────────────────────────

def build_subjective_prompt(q: dict) -> str:
    """根据题目字典 q 构建主观题批改 prompt。

    q 至少需包含：type, subject, stem, standard_answer, student_answer, full_score
    """
    params = _get_subjective_params(q.get("type", ""), q.get("subject", "other"))
    template_name = f"prompt_subjective_{params['template']}"
    tpl = load_prompt(template_name)

    format_kwargs: dict = {
        "stem":            q.get("stem", ""),
        "standard_answer": q.get("standard_answer", ""),
        "student_answer":  q.get("student_answer", ""),
        "full_score":      q.get("full_score", 10),
        "subject_role":    params["subject_role"],
        "rubric_block":    params["rubric_block"],
    }
    # dims 模板额外需要维度 schema 片段
    if params["template"] == "dims":
        format_kwargs["dimensions_schema_block"] = params.get(
            "dimensions_schema_block",
            _DEFAULT_DIMS_PARAMS["dimensions_schema_block"],
        )
    return tpl.format(**format_kwargs)


def build_objective_llm_prompt(
    stem: str,
    qtype: str,
    student_answer: str,
    full_score: float,
    subject: str = "other",
) -> str:
    """构建客观题无标准答案 LLM 兜底 prompt。

    subject 来自 parse_question 解析结果，用于注入学科角色；
    type_guidance 按 qtype 给出额外提示（判断题/多选题等特殊说明）。
    """
    subject_role = _SUBJECT_ROLE.get((subject or "other").lower(), "学科教师")
    type_guidance = _OBJECTIVE_TYPE_GUIDANCE.get((qtype or "").lower(), "")
    tpl = load_prompt("prompt_objective_base")
    return tpl.format(
        subject_role=subject_role,
        type_guidance=type_guidance,
        stem=stem,
        type=qtype,
        student_answer=student_answer,
        full_score=int(full_score),
    )
