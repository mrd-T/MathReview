"""LLM 调用抽象层（豆包 / 火山方舟 + mock fallback）

提供同步与异步两套接口：
- `call_llm`：同步，CLI 简单场景与单元测试用
- `acall_llm`：异步（进程内复用 `httpx.AsyncClient` + 全局 Semaphore 限流），便于多卷与卷内并发

设计目标：
- 真实模式：豆包 OpenAI 兼容协议；同步用 requests，异步用 httpx
- mock 模式：按 prompt 关键字识别业务场景（题型解析 / 抽取学生作答 / 数学批改 /
  作文批改 / 无标准答案兜底 / 评语），返回贴合真实结构的 JSON
- json_mode：开启后强制返回 dict / list；解析失败抛 ValueError，由 PocketFlow 重试机制兜底
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from typing import Any

import httpx
import requests

from utils.config import (
    get_llm_http_retries,
    get_llm_http_timeout,
    get_llm_max_concurrent,
    is_llm_mock,
)

logger = logging.getLogger(__name__)

# ---------- 同步：Session 复用 keep-alive ----------
_sync_session: requests.Session | None = None

# ---------- 异步：单例 Client + 全局限流 ----------
_async_client: httpx.AsyncClient | None = None
_async_client_lock = asyncio.Lock()
_llm_semaphore: asyncio.Semaphore | None = None
_llm_sem_lock = asyncio.Lock()


def _get_sync_session() -> requests.Session:
    """惰性创建同步 HTTP Session，重试循环内复用。"""
    global _sync_session
    if _sync_session is None:
        _sync_session = requests.Session()
    return _sync_session


async def _ensure_async_client() -> httpx.AsyncClient:
    """惰性创建异步 Client；连接池略大于并发上限，减少排队断连。"""
    global _async_client
    async with _async_client_lock:
        if _async_client is None:
            n = get_llm_max_concurrent()
            pool = max(n + 8, 16)
            limits = httpx.Limits(
                max_connections=pool,
                max_keepalive_connections=pool,
            )
            _async_client = httpx.AsyncClient(limits=limits)
        return _async_client


async def _get_llm_semaphore() -> asyncio.Semaphore:
    """全局限流：所有走 acall_llm 的真实请求共享（mock 路径不加锁）。"""
    global _llm_semaphore
    async with _llm_sem_lock:
        if _llm_semaphore is None:
            _llm_semaphore = asyncio.Semaphore(get_llm_max_concurrent())
        return _llm_semaphore


async def close_llm_http_client() -> None:
    """关闭异步 Client 并清空限流器；供测试或进程收尾（主流程可不调用）。"""
    global _async_client, _llm_semaphore
    async with _async_client_lock:
        if _async_client is not None:
            await _async_client.aclose()
            _async_client = None
    async with _llm_sem_lock:
        _llm_semaphore = None


# ---------- mock 数据：覆盖五类业务场景 ----------

_MOCK_PARSE_QUESTIONS = [
    {
        "qid": 1,
        "type": "choice",
        "stem": "下列哪个选项是正确的？A. 1+1=2  B. 1+1=3  C. 1+1=11  D. 以上都不对",
        "student_answer": "",
        "standard_answer": "A",
        "full_score": 5,
        "subject": "math",
    },
    {
        "qid": 2,
        "type": "fill_number",
        "stem": "300cm = ___ m",
        "student_answer": "",
        "standard_answer": "3",
        "full_score": 5,
        "subject": "math",
    },
    {
        "qid": 3,
        "type": "fill_text",
        "stem": "《静夜思》的作者是____",
        "student_answer": "",
        "standard_answer": "李白",
        "full_score": 5,
        "subject": "chinese",
    },
    {
        "qid": 4,
        "type": "math_solve",
        "stem": "解方程：2x + 3 = 11",
        "student_answer": "",
        "standard_answer": "x=4，标准步骤：移项、合并、求解",
        "full_score": 10,
        "subject": "math",
    },
    {
        "qid": 5,
        "type": "essay",
        "stem": "以《我的暑假》为题写一篇作文",
        "student_answer": "",
        "standard_answer": "评分维度：主旨 15 / 结构 15 / 语言 15 / 字数 5",
        "full_score": 50,
        "subject": "chinese",
    },
]

# mock 抽取学生作答：以题号字符串为 key
_MOCK_STUDENT_ANSWERS = {
    "1": "A",
    "2": "3m",
    "3": "李百",
    "4": "设未知数 x；2x+3=11；2x=8；x=4",
    "5": "今年暑假我去了乡下奶奶家，看到了金黄的稻田……（约 520 字）",
}


def _mock_grade_math(_prompt: str) -> dict[str, Any]:
    """数学解答题 mock 评分"""
    return {
        "total_score": 8,
        "full_score": 10,
        "steps": [
            {"step": "设未知数", "score": 2, "full": 2, "comment": "正确"},
            {"step": "列方程", "score": 3, "full": 3, "comment": "方程列式正确"},
            {"step": "移项求解", "score": 2, "full": 3, "comment": "求解过程基本正确，符号细节略有疏忽"},
            {"step": "结论", "score": 1, "full": 2, "comment": "结论缺少单位说明"},
        ],
        "knowledge_tags": ["一元一次方程", "移项"],
        "suggestion": "注意书写结论时带上单位；移项时仔细检查符号变化。",
    }


def _mock_grade_essay(_prompt: str) -> dict[str, Any]:
    """语文作文 mock 评分"""
    return {
        "total_score": 38,
        "full_score": 50,
        "dimensions": {
            "主旨": {"score": 10, "full": 15, "comment": "立意尚可但不够深刻"},
            "结构": {"score": 12, "full": 15, "comment": "层次清晰，过渡自然"},
            "语言": {"score": 11, "full": 15, "comment": "词汇较丰富，有两处病句"},
            "字数": {"score": 5, "full": 5, "comment": "符合要求"},
        },
        "highlights": ["比喻用得生动", "开头吸引人"],
        "weaknesses": ["结尾仓促", "第二段论据不够充分"],
        "knowledge_tags": ["议论文结构", "论据选择"],
        "personalized_comment": "整体不错，建议在论据丰富度和结尾呼应上再做提升。",
    }


def _mock_grade_no_standard(_prompt: str) -> dict[str, Any]:
    """无标准答案 LLM 兜底 mock：返回中等置信度的判分结构"""
    return {
        "is_correct": True,
        "score": 4,
        "full_score": 5,
        "confidence": 0.6,
        "reasoning": "（mock）基于学科常识自行判断，未提供标准答案因此置信度偏低。",
    }


def _mock_comment(_prompt: str) -> str:
    """评语 mock：返回纯文本"""
    return (
        "本次作业整体表现良好。客观题正确率较高，体现了基础知识扎实；"
        "主观题中数学解答步骤清晰，但需注意结论书写规范；"
        "作文立意需进一步深化。建议复习单位换算与移项规则，并加强作文论据训练。"
    )


def _mock_dispatch(prompt: str, json_mode: bool) -> Any:
    """根据 prompt 关键字分发 mock 响应

    顺序至关重要：从最具体的关键字开始匹配，避免误判。
    """
    if "总体评语" in prompt[:100]:
        return "【演示评语】" + _mock_comment(prompt)
    # 1. 抽取学生作答（最特征化的关键字组合，优先匹配）
    if "按题号抽取" in prompt or ("题目集" in prompt and "学生卷" in prompt):
        return _MOCK_STUDENT_ANSWERS if json_mode else json.dumps(
            _MOCK_STUDENT_ANSWERS, ensure_ascii=False
        )

    # 2. 无标准答案兜底（grade_no_standard.txt 专属关键字组合）
    if "没有提供标准答案" in prompt and "自行判断" in prompt:
        data = _mock_grade_no_standard(prompt)
        return data if json_mode else json.dumps(data, ensure_ascii=False)

    # 3. 题型解析（含 ParseQuestionNode）
    if "题型" in prompt or "解析题目" in prompt or "题目结构化" in prompt:
        return _MOCK_PARSE_QUESTIONS if json_mode else json.dumps(
            _MOCK_PARSE_QUESTIONS, ensure_ascii=False
        )

    # 4. 作文（优先级高于数学，作文 prompt 通常含"主旨"）
    if "作文" in prompt or "essay" in prompt.lower() or "主旨" in prompt:
        data = _mock_grade_essay(prompt)
        return data if json_mode else json.dumps(data, ensure_ascii=False)

    # 5. 数学解答题
    if "数学" in prompt or "解方程" in prompt or "步骤" in prompt or "math_solve" in prompt:
        data = _mock_grade_math(prompt)
        return data if json_mode else json.dumps(data, ensure_ascii=False)

    # 6. 评语生成
    if "评语" in prompt or "comment" in prompt.lower():
        return _mock_comment(prompt)

    # 7. 题干提取完整性评估（tests/test_extraction_eval_pipeline.py + prompts/eval_stem_match.txt）
    if "【题干完整性评估】" in prompt:
        m = re.search(r"题号:\s*(\d+)", prompt)
        qid = int(m.group(1)) if m else 0
        return {
            "qid": qid,
            "is_complete": True,
            "confidence": 0.88,
            "reason": "（mock）占位：未接真实模型时默认认为提取完整。",
        }

    # 兜底：返回简短中性回答
    fallback = "（mock）已收到 prompt，无对应业务场景，返回占位文本。"
    return fallback


def _extract_json(text: str) -> Any:
    """从 LLM 响应中宽松提取 JSON：支持 ```json ... ``` 代码块或纯 JSON"""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    return json.loads(text)


def _build_payload(prompt: str, json_mode: bool, temperature: float) -> tuple[str, dict, dict]:
    """DeepSeek uses a fixed host; never reuse its key for a custom endpoint."""
    if os.getenv("DEEPSEEK_API_KEY"):
        return (
            "https://api.deepseek.com/chat/completions",
            {"Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"],
             "Content-Type": "application/json"},
            {"model": os.getenv("DEEPSEEK_MODEL") or "deepseek-flash",
             "messages": [{"role": "user", "content": prompt}],
             "thinking": {"type": "disabled"}},
        )
    api_key = os.getenv("DOUBAO_API_KEY", "")
    model = os.getenv("DOUBAO_MODEL", "doubao-pro-4k")
    base_url = os.getenv("DOUBAO_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3")
    url = f"{base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
    }
    # if json_mode:
        # 多数兼容 OpenAI 协议的服务支持 response_format
        # payload["response_format"] = {"type": "json_object"}
    return url, headers, payload


# ---------- 同步入口 ----------

def call_llm(
    prompt: str,
    json_mode: bool = False,
    temperature: float = 0.3,
    *,
    log_label: str = "",
) -> Any:
    """同步 LLM 调用入口

    Args:
        prompt: 用户提示词
        json_mode: True 时强制返回 dict / list；解析失败抛异常
        temperature: 采样温度
        log_label: 可选，写入日志便于区分调用场景（如 parse_question）
    Returns:
        json_mode=False → str；json_mode=True → dict | list
    """
    if is_llm_mock():
        logger.debug("[call_llm] 走 mock 分支")
        return _mock_dispatch(prompt, json_mode)

    url, headers, payload = _build_payload(prompt, json_mode, temperature)
    _t = get_llm_http_timeout()
    _retries = get_llm_http_retries()
    _tag = f" [{log_label}]" if log_label else ""
    session = _get_sync_session()
    for attempt in range(_retries + 1):
        try:
            # (connect, read) 读阶段往往最久
            _t0 = time.perf_counter()
            resp = session.post(url, headers=headers, json=payload, timeout=(30.0, _t))
            if resp.status_code >= 400:
                logger.error(
                    "[call_llm]%s HTTP %s body=%s",
                    _tag,
                    resp.status_code,
                    "[redacted]",
                )
            resp.raise_for_status()
            content: str = resp.json()["choices"][0]["message"]["content"]
            logger.info(
                "[call_llm]%s prompt_chars=%d json_mode=%s wall_time=%.2fs attempt=%d/%d",
                _tag,
                len(prompt),
                json_mode,
                time.perf_counter() - _t0,
                attempt + 1,
                _retries + 1,
            )
            return _extract_json(content) if json_mode else content
        except (
            requests.exceptions.ReadTimeout,
            requests.exceptions.ConnectTimeout,
            requests.exceptions.ConnectionError,  # 连接层错误（代理/DNS/网络抖动）也应重试
        ) as e:
            if attempt >= _retries:
                raise
            _wait = 2**attempt
            logger.warning("[call_llm] 网络错误，%ss 后重试 (%d/%d): %s", _wait, attempt + 1, _retries + 1, e)
            time.sleep(_wait)
    raise RuntimeError("call_llm: 重试循环未返回也未抛错")  # pragma: no cover


# ---------- 异步入口 ----------

async def acall_llm(
    prompt: str,
    json_mode: bool = False,
    temperature: float = 0.3,
    *,
    log_label: str = "",
) -> Any:
    """异步 LLM 调用入口（AsyncNode 节点使用）

    与 call_llm 行为完全一致，但底层走 httpx.AsyncClient，
    便于在 AsyncParallelBatchFlow 中并发触发多份学生卷的 LLM 调用。

    Args:
        log_label: 可选，日志里标注调用场景，便于对照耗时（如 match_student）。
    """
    if is_llm_mock():
        # mock 分支也 await 一下，让出事件循环避免阻塞
        await asyncio.sleep(0)
        logger.debug("[acall_llm] 走 mock 分支")
        return _mock_dispatch(prompt, json_mode)

    url, headers, payload = _build_payload(prompt, json_mode, temperature)
    _t = get_llm_http_timeout()
    _retries = get_llm_http_retries()
    _timeout = httpx.Timeout(connect=30.0, read=_t, write=60.0, pool=10.0)
    _tag = f" [{log_label}]" if log_label else ""
    client = await _ensure_async_client()
    sem = await _get_llm_semaphore()
    for attempt in range(_retries + 1):
        try:
            _t0 = time.perf_counter()
            # 全局限流：与卷内 gather、多卷 BatchFlow 叠加时保护上游
            async with sem:
                resp = await client.post(
                    url,
                    headers=headers,
                    json=payload,
                    timeout=_timeout,
                )
            # 4xx/5xx 打出上游 body，便于排查模型名/鉴权等问题
            if resp.status_code >= 400:
                logger.error(
                    "[acall_llm]%s HTTP %s %s body=%s",
                    _tag,
                    resp.status_code,
                    resp.reason_phrase,
                    "[redacted]",
                )
            resp.raise_for_status()
            content: str = resp.json()["choices"][0]["message"]["content"]
            logger.info(
                "[acall_llm]%s prompt_chars=%d json_mode=%s wall_time=%.2fs attempt=%d/%d",
                _tag,
                len(prompt),
                json_mode,
                time.perf_counter() - _t0,
                attempt + 1,
                _retries + 1,
            )
            return _extract_json(content) if json_mode else content
        except (
            httpx.TimeoutException,
            httpx.ConnectError,  # 连接层错误（代理/DNS/网络抖动）也应重试
        ) as e:
            if attempt >= _retries:
                raise
            _wait = 2**attempt
            logger.warning(
                "[acall_llm] 网络错误，%ss 后重试 (%d/%d): %s",
                _wait,
                attempt + 1,
                _retries + 1,
                e,
            )
            await asyncio.sleep(_wait)
    raise RuntimeError("acall_llm: 重试循环未返回也未抛错")  # pragma: no cover
