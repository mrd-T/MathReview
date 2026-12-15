"""题型 / 学科 / 判别方法：前端展示用中文映射（题目 JSON、grade_results 内部仍为英文枚举）"""

from __future__ import annotations

# 题型（与 nodes 路由、grading 分流中出现的取值对齐）
QUESTION_TYPE_LABEL_ZH: dict[str, str] = {
    "choice": "选择题",
    "single_choice": "单选题",
    "multi_choice": "多选题",
    "judge": "判断题",
    "true_false": "是非题",
    "fill_text": "文字填空",
    "fill_blank": "填空题",
    "fill_number": "数值填空",
    "formula": "公式题",
    "math_calc": "计算题",
    "math_solve": "解答题",
    "essay": "作文",
    "short_answer": "简答题",
    "translation": "翻译题",
    "code": "编程题",
}

# 学科（解析结果常见取值）
SUBJECT_LABEL_ZH: dict[str, str] = {
    "math": "数学",
    "chinese": "语文",
    "english": "英语",
    "physics": "物理",
    "chemistry": "化学",
    "biology": "生物",
    "history": "历史",
    "geography": "地理",
    "politics": "政治",
    "other": "其他",
}

# 客观题 GradeResult.method / 未知题型兜底
METHOD_LABEL_ZH: dict[str, str] = {
    "exact": "精确匹配",
    "sympy": "公式等价",
    "levenshtein": "文本相似度",
    "llm": "模型判别",
    "unknown": "未匹配规则",
}

# 主观题 category（表格若将来展示可用）
CATEGORY_LABEL_ZH: dict[str, str] = {
    "objective": "客观题",
    "subjective": "主观题",
}


def question_type_display(raw: str | None) -> str:
    """英文题型枚举 → 中文标签；未知或非枚举原文返回。"""
    if raw is None or str(raw).strip() == "":
        return ""
    key = str(raw).strip().lower()
    return QUESTION_TYPE_LABEL_ZH.get(key, str(raw).strip())


def subject_display(raw: str | None) -> str:
    """学科枚举 → 中文；未知保留原文。"""
    if raw is None or str(raw).strip() == "":
        return ""
    key = str(raw).strip().lower()
    return SUBJECT_LABEL_ZH.get(key, str(raw).strip())


def grading_method_display(raw: str | None) -> str:
    """判别方法（method）→ 中文；未知保留原文。"""
    if raw is None or str(raw).strip() == "":
        return ""
    key = str(raw).strip().lower()
    return METHOD_LABEL_ZH.get(key, str(raw).strip())


def parse_question_type_cell(cell) -> str:
    """Step1 表格「题型」列：中文标签或英文枚举 → 写入题目的内部 type（小写英文键）。

    无法识别时保留去除首尾空白后的字符串，兼容解析阶段可能出现的自定义取值。
    """
    raw = str(cell or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low in QUESTION_TYPE_LABEL_ZH:
        return low
    for en, zh in QUESTION_TYPE_LABEL_ZH.items():
        if zh == raw:
            return en
    return raw


def parse_subject_cell(cell) -> str:
    """Step1 表格「学科」列 → 内部 subject（小写英文键）。"""
    raw = str(cell or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low in SUBJECT_LABEL_ZH:
        return low
    for en, zh in SUBJECT_LABEL_ZH.items():
        if zh == raw:
            return en
    return raw
