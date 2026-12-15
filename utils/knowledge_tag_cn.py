"""学情错题饼图用到的知识点标签：批改 LLM 可能输出英文短语，在此处做映射与兜底。

与设计文档一致：`KnowledgeTagNode` 聚合 `subjective_payload.knowledge_tags`，
本模块在入账前将其规范为**可读中文**，避免 matplotlib 标签乱码与用户期望不符。
"""

from __future__ import annotations

import re
from typing import Any

# 常用英语语法 / 教辅术语 → 简体中文（全部小写键，比对前会先规范化空格与连字符）
_EN_TO_ZH_CHART_TAGS: dict[str, str] = {
    "subject-verb agreement": "主谓一致",
    "subject verb agreement": "主谓一致",
    "idiomatic expression": "习惯用语",
    "idiomatic expressions": "习惯用语",
    "word choice": "词汇选择",
    "collocation": "词语搭配",
    "article": "冠词用法",
    "articles": "冠词用法",
    "preposition": "介词",
    "prepositions": "介词",
    "pronoun": "代词",
    "pronouns": "代词",
    "singular and plural": "单复数",
    "singular plural": "单复数",
    "tense": "时态",
    "tenses": "时态",
    "past tense": "过去时态",
    "present tense": "现在时态",
    "future tense": "将来时态",
    "past perfect": "过去完成时",
    "present perfect": "现在完成时",
    "passive voice": "被动语态",
    "active voice": "主动语态",
    "clause": "从句",
    "subordinate clause": "从句",
    "noun clause": "名词性从句",
    "relative clause": "定语从句",
    "adverbial clause": "状语从句",
    "gerund": "动名词",
    "infinitive": "动词不定式",
    "modal verb": "情态动词",
    "comparison": "比较级与原级",
    "comparative": "比较结构",
    "superlative": "最高级",
    "word order": "语序",
    "syntax": "句法结构",
    "spelling": "拼写规范",
    "punctuation": "标点规范",
    "capitalization": "大小写规范",
    "register": "语体与正式度",
    "coherence": "篇章连贯",
    "cohesion": "衔接手法",
}


def tag_has_cjk(s: str) -> bool:
    """是否包含中日韩统一表意文字（题干类标签若为中文则不强行映射）。"""
    return bool(re.search(r"[\u4e00-\u9fff]", s))


def canonicalize_chart_knowledge_tag(raw: Any) -> str:
    """将单条知识点标签规范为便于饼图展示的字符串；已为中文则原样 trimmed。"""
    if raw is None:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    s_plain = " ".join(s.replace("_", "-").split())
    s_plain = s_plain.replace("\u2019", "'").replace("\u2018", "'")
    if tag_has_cjk(s_plain):
        return s_plain

    key = re.sub(r"\s+", " ", s_plain.lower().strip())

    candidates = (
        key,
        key.strip(".,;: "),
        key.replace("-", " "),
        key.replace("-", " ").strip(".,;: "),
    )

    for c in candidates:
        if c in _EN_TO_ZH_CHART_TAGS:
            return _EN_TO_ZH_CHART_TAGS[c]

    return s_plain


def canonicalize_chart_knowledge_tags_list(raw_list: list[Any]) -> list[str]:
    """批量规范化并保持顺序去重。"""
    if not raw_list:
        return []
    out: list[str] = []
    for item in raw_list:
        cn = canonicalize_chart_knowledge_tag(item)
        if cn:
            out.append(cn)
    return list(dict.fromkeys(out))
