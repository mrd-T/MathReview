"""客观题三级分流 + 无标准答案 LLM 兜底（核心评分模块）

按题型路由：
- choice / judge       → 精确匹配（归一化大小写、全半角、空白）
- fill_number / formula → SymPy 表达式等价（含简单单位归一）
- fill_text             → rapidfuzz Levenshtein 比例
- 短答 / 不识别题型     → 交给 LLM（confidence 标记低）

新增（无标准答案场景）：
- agrade_with_llm()：standard_answer 为空时由 LLM 自行判分，与三级分流输出对齐

返回的 confidence ∈ [0, 1]：
- 精确匹配：1.0 / 0.0
- SymPy 分层：等价且格式满足≈0.98；不等价≈0.95；等价但格式不符≈0.55
- Levenshtein：直接用 ratio（0-1）
- LLM 兜底：由 LLM 输出（默认 0.5-0.8，不会高于 0.8）
"""

from __future__ import annotations

import logging
import math
import re
import unicodedata
from dataclasses import dataclass

from rapidfuzz import fuzz
from sympy import Rational, sympify, Integer, Float, Symbol, sqrt, pi
from sympy.core.sympify import SympifyError
from sympy.parsing.sympy_parser import (
    implicit_multiplication_application,
    parse_expr,
    standard_transformations,
)

from utils.call_llm import acall_llm
from utils.config import get_lev_thresholds, load_prompt
from utils.prompt_builder import build_objective_llm_prompt

logger = logging.getLogger(__name__)


# 长度单位归一表（基准 = 米）。覆盖 MVP 常见单位，更多单位后续按需扩展
_LENGTH_UNITS = {
    "mm": Rational(1, 1000),
    "cm": Rational(1, 100),
    "dm": Rational(1, 10),
    "m": Rational(1),
    "km": Rational(1000),
}
# 质量单位归一表（基准 = 克）
_MASS_UNITS = {
    "mg": Rational(1, 1000),
    "g": Rational(1),
    "kg": Rational(1000),
    "t": Rational(1_000_000),
}
_ALL_UNITS = {**_LENGTH_UNITS, **_MASS_UNITS}
_UNIT_DIMENSIONS = {
    **{u: "UNITLEN" for u in _LENGTH_UNITS},
    **{u: "UNITMASS" for u in _MASS_UNITS},
}
_DIM_SYMBOLS = {Symbol("UNITLEN"), Symbol("UNITMASS")}

# 支持隐式乘法的 SymPy 解析变换集（如 ab → a*b、2x → 2*x）
# 在 _normalize_units 处理完单位后使用，此时单位符号已替换为数值，不会误把 kg 拆成 k*g
_SYMPY_TRANSFORMATIONS = standard_transformations + (implicit_multiplication_application,)

# 单位归一正则：抓「数字 + 单位」结构，例如 "300cm"、"3 m"、"1.5kg"
_UNIT_PATTERN = re.compile(
    r"(\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?)\s*(" + "|".join(sorted(_ALL_UNITS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)

# SymPy 分层置信度（把“是否正确”与“判定确定性”解耦）
# - 完全等价且满足业务格式约束：高置信正确
# - 数学不等价：高置信错误（通常无需人工纠结）
# - 数学等价但不满足化简分数字面要求：低置信错误（建议人工复核）
_SYMPY_CONF_EQ = 0.98
_SYMPY_CONF_NOT_EQ = 0.95
_SYMPY_CONF_EQ_BUT_FORMAT_FAIL = 0.55


@dataclass
class GradeResult:
    """客观题批改结果"""
    is_correct: bool
    score: float
    full_score: float
    confidence: float       # 0-1，置信度
    method: str             # 'exact' / 'sympy' / 'levenshtein' / 'llm' / 'unknown'
    detail: str = ""        # 调试/展示信息（如 ratio 值、LLM reasoning）

    def to_dict(self) -> dict:
        return {
            "is_correct": self.is_correct,
            "score": self.score,
            "full_score": self.full_score,
            "confidence": round(self.confidence, 3),
            "method": self.method,
            "detail": self.detail,
        }


# ---------- 1. 精确匹配（选择 / 判断） ----------

def _normalize_text(s: str) -> str:
    """统一归一：去空白、全半角统一、大小写统一、常见分隔符归一"""
    if s is None:
        return ""
    # NFKC 把全角字符（Ａ）转半角（A）、全角空格转半角空格
    s = unicodedata.normalize("NFKC", str(s))
    # 多空题常见分隔符统一：顿号/中英文逗号/分号都归一为英文逗号
    s = re.sub(r"[、，,；;]", ",", s)
    s = re.sub(r"\s+", "", s)
    # 避免连续分隔符导致编辑差异（如 "A，，B"）
    s = re.sub(r",+", ",", s)
    s = s.strip(",")
    return s.strip().upper()


def _grade_exact(student: str, standard: str, full_score: float) -> GradeResult:
    eq = _normalize_text(student) == _normalize_text(standard)
    return GradeResult(
        is_correct=eq,
        score=full_score if eq else 0.0,
        full_score=full_score,
        confidence=1.0,
        method="exact",
    )


def _truth_bucket_judge_answer(s: str) -> bool | None:
    """判断题语义归一：`错`/`错误`、`对`/`正确` 等映射到布尔真值。

    无法识别（非典型判断用语）返回 None，由调用方回退精确匹配。
    """
    raw = unicodedata.normalize("NFKC", str(s or "")).strip()
    compact = re.sub(r"\s+", "", raw)

    ascii_u = compact.upper()
    # 英文字母类（常用于判断）
    if ascii_u in frozenset({"T", "TRUE", "1", "Y", "YES", "√", "[√]"}):
        return True
    if ascii_u in frozenset({"F", "FALSE", "0", "N", "NO", "X", "[X]", "×", "✗"}):
        return False

    # 中文与白名单短语（仅完整匹配，避免误伤含「对/错」的其他表述）
    cn_true = frozenset({"正确", "对", "是", "√", "[√]"})
    cn_false = frozenset({"错误", "不正确", "不对", "错", "否", "×", "[X]"})
    if compact in cn_true:
        return True
    if compact in cn_false:
        return False
    return None


def _grade_judge_synonyms(student: str, standard: str, full_score: float) -> GradeResult:
    """判断 / 是非题：同义表述判对（如 标准「错」↔ 学生「错误」）。"""
    bs = _truth_bucket_judge_answer(student)
    bt = _truth_bucket_judge_answer(standard)
    if bs is not None and bt is not None:
        eq = bs == bt
        return GradeResult(
            is_correct=eq,
            score=full_score if eq else 0.0,
            full_score=full_score,
            confidence=1.0,
            method="exact",
            detail="judge synonym bucket match" if eq else "judge synonym bucket mismatch",
        )
    return _grade_exact(student, standard, full_score)


# ---------- 2. SymPy 等价（数字 / 公式 / 单位） ----------

def _normalize_units(expr: str) -> str:
    """把 '300cm' 这类带单位写法转成带量纲符号的等价表达式（长度=UNITLEN、质量=UNITMASS）。

    保留量纲符号后，300cm == 3m、1.2kg == 1200g 仍等价，而 2.5g != 2.5m、1m != 1g、2.5 != 2.5m。
    """
    def _replace(match: re.Match) -> str:
        number_str, unit = match.group(1), match.group(2).lower()
        factor = _ALL_UNITS[unit]
        dim = _UNIT_DIMENSIONS[unit]
        try:
            num = Rational(number_str)
        except (SympifyError, SyntaxError, TypeError, ValueError, ZeroDivisionError):
            return match.group(0)
        return f"({num * factor})*{dim}"

    return _UNIT_PATTERN.sub(_replace, expr)


def _is_simplify_required(stem: str) -> bool:
    """根据题干关键词判断是否要求“化简/约分到最简形式”。

    这是最小改造版本：仅做关键词触发，不引入额外题型体系。
    """
    text = str(stem or "")
    return any(k in text for k in ("化简", "约分", "最简"))


def _stem_requires_expanded_polynomial(stem: str) -> bool:
    """题干要求「化为展开式」（含符号的代数式）；与分数字面规则独立。

    避免：数学上与标准等价但保留因式写法（如 a*(b+c)）在「展开」题下仍被判对。
    """
    text = str(stem or "")
    triggers = ("展开", "去括号", "化为和的形式", "写成和的形式", "积化为和")
    return any(k in text for k in triggers)


def _stem_requires_factored_polynomial(stem: str) -> bool:
    """题干明确要求因式分解/乘积形式（优先级高于展开类关键词）。"""
    text = str(stem or "")
    triggers = ("因式分解", "分解因式", "写成乘积", "分解为这些因式", "化为乘积")
    return any(k in text for k in triggers)


def _is_irreducible_fraction_literal(ans: str) -> bool:
    """判断答案是否是“最简分数字面量”。

    仅接受 a/b 形式（a,b 为整数，b != 0），并用 gcd 判断是否最简。
    说明：像 0.5、(2+2)/8 这类写法在“化简题严格模式”下都视为不满足分数字面要求。
    """
    m = re.fullmatch(r"\s*([+-]?\d+)\s*/\s*([+-]?\d+)\s*", str(ans or ""))
    if not m:
        return False
    num = int(m.group(1))
    den = int(m.group(2))
    if den == 0:
        return False
    return math.gcd(abs(num), abs(den)) == 1


def _parse_math(text):
    """Accept short arithmetic, variables and square roots from OCR."""
    text = re.sub(r"√(\d+)", r"sqrt(\1)", text.replace("√(", "sqrt("))
    text = text.replace("^", "**").replace("×", "*").replace("÷", "/").replace("π", "pi")
    if len(text) > 128 or not re.fullmatch(r"[a-zA-Z0-9+*/(). -]+", text):
        raise ValueError("Unsupported formula")
    if re.search(r"(?<![0-9])\.|\.(?![0-9])|\d{12}|\d[eE]|//", text):
        raise ValueError("Unsupported number")
    if "**" in text and (text.count("**") > 1 or not re.search(r"\*\*[ ]*[0-9](?![0-9.])", text)):
        raise ValueError("Unsupported exponent")
    scope = {"__builtins__": {}, "Integer": Integer, "Float": Float,
             "Symbol": Symbol, "sqrt": sqrt, "pi": pi}
    return parse_expr(text, global_dict=scope, transformations=_SYMPY_TRANSFORMATIONS)


def _grade_sympy(
    student: str,
    standard: str,
    full_score: float,
    stem: str = "",
    qtype: str = "",
) -> GradeResult:
    """SymPy 表达式等价：½ == 0.5、300cm == 3m、x+1 == 1+x、ab == a*b

    使用 implicit_multiplication_application 变换，支持中学数学常见的隐式乘法写法，
    如 ab+ac 与 a*b+a*c 被视为等价。
    单位归一（_normalize_units）先于隐式乘法处理，避免 kg → k*g 的误拆。

    当题干含“化简/约分/最简”关键词 **且标准答案为最简分数字面量（如 3/5）** 时：
    - 数学等价通过后，还须学生答案为最简分数的 a/b 字面形式（gcd=1）。

    题干含展开/因式分解类关键词时，在数学等价前提下增加「书写形态」约束：
    - 「展开」须 s_expr 与 expand(s) 结构一致（不能仍保留可展开因式）；
    - 「因式分解」须 s_expr 已为 factor 的典型乘积形态。

    Args:
        qtype: fill_number / formula / math_calc；写入 detail 溯源，核心仍看题干关键词。
    """
    qt = (qtype or "").lower().strip()
    s_text = _normalize_units(str(student).strip())
    t_text = _normalize_units(str(standard).strip())
    try:
        # parse_expr + 隐式乘法变换：ab → a*b，2x → 2*x
        s_expr = _parse_math(s_text)
        t_expr = _parse_math(t_text)

        # 展开多项式 + 化简为统一形式，再做数学等价判断
        s_norm = s_expr.expand().simplify()
        t_norm = t_expr.expand().simplify()

        # sympy 内置方法：严格判断【数学等价】，无视书写格式差异
        eq = s_norm.equals(t_norm)
    except (SympifyError, SyntaxError, TypeError, ValueError, NameError, AttributeError, ArithmeticError, IndexError):
        return GradeResult(False, 0.0, full_score, 0.0, "unknown", "无法解析数学表达式，需人工复核")

    # 化简题 + 标准是「最简分数」字面量（如 a/b）：才要求学生也写成最简分数字面。
    # 避免代数化简题（如 a(b+c) 展开为标准 ab+ac vs 学生 a*b+a*c）误被分数字面规则打死。
    if _is_simplify_required(stem) and _is_irreducible_fraction_literal(standard):
        if not eq:
            return GradeResult(
                is_correct=False,
                score=0.0,
                full_score=full_score,
                confidence=_SYMPY_CONF_NOT_EQ,
                method="sympy",
                detail=f"simplify_fraction: not equivalent '{s_text}' vs '{t_text}'",
            )
        if not _is_irreducible_fraction_literal(student):
            return GradeResult(
                is_correct=False,
                score=0.0,
                full_score=full_score,
                confidence=_SYMPY_CONF_EQ_BUT_FORMAT_FAIL,
                method="sympy",
                detail="simplify_fraction: expect irreducible rational literal like 3/5",
            )

    # 代数书写形态：题干「因式分解」优先于「展开」；仅当数学等价且式子含符号变量时检查
    qt_note = f" qtype={qt}" if qt else ""
    if eq and (s_expr.free_symbols - _DIM_SYMBOLS):
        want_fac = _stem_requires_factored_polynomial(stem)
        want_exp = _stem_requires_expanded_polynomial(stem) and not want_fac
        if want_fac:
            factored = s_expr.factor()
            if s_expr != factored:
                return GradeResult(
                    is_correct=False,
                    score=0.0,
                    full_score=full_score,
                    confidence=_SYMPY_CONF_EQ_BUT_FORMAT_FAIL,
                    method="sympy",
                    detail=f"factored_form_required:{qt_note} '{s_text}'",
                )
        elif want_exp:
            expanded = s_expr.expand()
            if s_expr != expanded:
                return GradeResult(
                    is_correct=False,
                    score=0.0,
                    full_score=full_score,
                    confidence=_SYMPY_CONF_EQ_BUT_FORMAT_FAIL,
                    method="sympy",
                    detail=f"expanded_form_required:{qt_note} '{s_text}'",
                )

    return GradeResult(
        is_correct=eq,
        score=full_score if eq else 0.0,
        full_score=full_score,
        confidence=_SYMPY_CONF_EQ if eq else _SYMPY_CONF_NOT_EQ,
        method="sympy",
        detail=f"normalized: '{s_text}' vs '{t_text}'" + (f" ({qt})" if qt else ""),
    )


# ---------- 3. Levenshtein（文字填空） ----------

def _grade_levenshtein(student: str, standard: str, full_score: float) -> GradeResult:
    """rapidfuzz.ratio 是 [0, 100]，归一到 [0, 1]"""
    high, low = get_lev_thresholds()
    s_norm = _normalize_text(student)
    t_norm = _normalize_text(standard)

    if s_norm == t_norm:
        return GradeResult(True, full_score, full_score, 1.0, "levenshtein", "exact match after normalize")

    ratio = fuzz.ratio(s_norm, t_norm) / 100.0

    if ratio >= high:
        return GradeResult(True, full_score, full_score, ratio, "levenshtein", f"ratio={ratio:.3f} >= {high}")
    if ratio < low:
        return GradeResult(False, 0.0, full_score, 1.0 - ratio, "levenshtein", f"ratio={ratio:.3f} < {low}")
    # 中间区间：判错但置信度低，进 HITL
    return GradeResult(False, 0.0, full_score, ratio, "levenshtein", f"ratio={ratio:.3f} in [{low}, {high})")


# ---------- 4. LLM 兜底（无标准答案） ----------

async def agrade_with_llm(
    stem: str,
    qtype: str,
    student_answer: str,
    full_score: float,
    subject: str = "other",
) -> GradeResult:
    """无标准答案时由 LLM 直接判分

    subject 来自题目解析结果，用于注入学科角色（如"数学教师"/"语文教师"）。
    输出对齐 GradeResult，method="llm"；
    LLM 自报 confidence 通常 0.5-0.8，会落入 HITL 阈值（默认 0.7）以下，自动入复核队列。
    """
    prompt = build_objective_llm_prompt(
        stem=stem,
        qtype=qtype,
        student_answer=student_answer,
        full_score=full_score,
        subject=subject,
    )
    try:
        payload = await acall_llm(
            prompt,
            json_mode=True,
            log_label=f"objective_no_std_{qtype}",
        )
        if not isinstance(payload, dict):
            raise ValueError(f"LLM 输出非 JSON 字典：{type(payload)}")
        return GradeResult(
            is_correct=bool(payload.get("is_correct", False)),
            score=float(payload.get("score", 0)),
            full_score=full_score,
            confidence=float(payload.get("confidence", 0.6)),
            method="llm",
            detail=str(payload.get("reasoning", ""))[:200],
        )
    except Exception as e:
        # LLM 失败 → 0 分 + 0 置信度，自动入 HITL
        logger.warning("[agrade_with_llm] LLM 兜底失败：%s", e)
        return GradeResult(
            is_correct=False,
            score=0.0,
            full_score=full_score,
            confidence=0.0,
            method="llm",
            detail=f"LLM error: {e}",
        )


# ---------- 总入口：题型分流 ----------

# 题型 → 评分函数路由表
_NUM_LIKE = {"fill_number", "formula", "math_calc"}
_TEXT_LIKE = {"fill_text", "fill_blank"}


def grade_objective(
    student_answer: str,
    standard_answer: str,
    qtype: str,
    full_score: float = 5.0,
    stem: str = "",
) -> GradeResult:
    """客观题统一评分入口（**有标准答案** 走此函数；无标准答案场景请用 agrade_with_llm）

    Args:
        student_answer: 学生作答
        standard_answer: 标准答案（非空）
        qtype: 题型字符串
        full_score: 满分
    """
    qt = (qtype or "").lower().strip()

    if qt in {"choice", "single_choice"}:
        return _grade_exact(student_answer, standard_answer, full_score)
    if qt in {"judge", "true_false"}:
        # 对错同义词映射；语义不明时回退原精确匹配（选项字母仍可走 exact）
        return _grade_judge_synonyms(student_answer, standard_answer, full_score)
    if qt == "multi_choice":
        # Sort and clean multi_choice answers e.g. "a, c, d" -> "acd" -> "ACD"
        import re
        s_clean = ''.join(sorted(re.sub(r'[^a-zA-Z]', '', student_answer).upper()))
        t_clean = ''.join(sorted(re.sub(r'[^a-zA-Z]', '', standard_answer).upper()))
        return _grade_exact(s_clean, t_clean, full_score)
    if qt in _NUM_LIKE:
        return _grade_sympy(student_answer, standard_answer, full_score, stem=stem, qtype=qt)
    if qt in _TEXT_LIKE:
        return _grade_levenshtein(student_answer, standard_answer, full_score)

    # 未知题型：低置信度，进 HITL
    return GradeResult(
        is_correct=False,
        score=0.0,
        full_score=full_score,
        confidence=0.0,
        method="unknown",
        detail=f"unknown qtype={qtype}",
    )
