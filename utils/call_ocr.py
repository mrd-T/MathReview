"""OCR 调用抽象层（百度智能云手写识别 + mock fallback）

提供同步 `recognize` 与异步 `arecognize` 两套接口。

mock 策略：
- 同名 txt：image.png → image.txt 存在则直接读取（用于演示样例）
- 兜底：返回内置示例文本，确保流水线不会因 OCR 失败而中断
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
from pathlib import Path

import httpx
import requests

from utils.config import is_ocr_mock

logger = logging.getLogger(__name__)

# 百度 OCR 接口
_BAIDU_TOKEN_URL = "https://aip.baidubce.com/oauth/2.0/token"
# _BAIDU_HANDWRITING_URL = "https://aip.baidubce.com/rest/2.0/ocr/v1/accurate_basic"
_BAIDU_HANDWRITING_URL = "https://aip.baidubce.com/rest/2.0/ocr/v1/handwriting"
# _BAIDU_HANDWRITING_URL = "https://aip.baidubce.com/rest/2.0/ocr/v1/paddle-vl-parser"
# token 缓存：百度 access_token 30 天有效，进程内缓存即可
_token_cache: dict[str, str] = {}

# mock 兜底文本，仅当同名 txt 也找不到时使用
_DEFAULT_MOCK_TEXT = """1. 下列哪个选项是正确的？A. 1+1=2  B. 1+1=3  C. 1+1=11  D. 以上都不对
答：A

2. 300cm = ___ m
答：3m

3. 《静夜思》的作者是____
答：李百

4. 解方程：2x + 3 = 11
答：设未知数 x；2x+3=11；2x=8；x=4

5. 以《我的暑假》为题写一篇作文（不少于 500 字）
答：今年暑假我去了乡下奶奶家……
"""


def _read_sidecar_text(image_path: str | Path) -> str | None:
    """读取同名 .txt 作为 mock 文本：image.png → image.txt"""
    p = Path(image_path)
    sidecar = p.with_suffix(".txt")
    if sidecar.exists():
        return sidecar.read_text(encoding="utf-8")
    return None


def _baidu_token_params() -> dict[str, str]:
    """百度 token 请求参数"""
    return {
        "grant_type": "client_credentials",
        "client_id": os.getenv("BAIDU_OCR_API_KEY", ""),
        "client_secret": os.getenv("BAIDU_OCR_SECRET_KEY", ""),
    }


def _cache_key() -> str:
    return f"{os.getenv('BAIDU_OCR_API_KEY', '')}:{os.getenv('BAIDU_OCR_SECRET_KEY', '')}"


def _parse_handwriting(body: dict) -> str:
    """统一解析百度手写识别响应"""
    if "error_code" in body:
        # 针对常见权限错误给出可读提示，便于快速排查云端配置
        if body.get("error_code") == 6:
            raise RuntimeError(
                "百度 OCR 权限不足（error_code=6: No permission to access data）。"
                "请在百度云控制台确认已开通并授权当前 OCR 能力。"
            )
        raise RuntimeError(f"百度 OCR 错误：{body}")
    lines = [item.get("words", "") for item in body.get("words_result", [])]
    return "\n".join(lines)


def _fallback_text_on_ocr_failure(image_path: str | Path, err: Exception) -> str:
    """真实 OCR 失败时回退文本，避免整条批改链路中断。

    回退优先级：
    1) 同名 sidecar 文本（便于对齐样例数据）
    2) 内置 mock 文本（保证最小可运行）
    """
    text = _read_sidecar_text(image_path)
    if text is not None:
        logger.warning(
            "[OCR fallback] 真实 OCR 调用失败，已回退同名 txt：%s；错误=%s",
            image_path,
            err,
        )
        return text
    logger.warning(
        "[OCR fallback] 真实 OCR 调用失败，且未找到同名 txt，改用内置 mock 文本：%s；错误=%s",
        image_path,
        err,
    )
    return _DEFAULT_MOCK_TEXT


# ---------- 同步实现 ----------

def _get_baidu_token_sync() -> str:
    if _cache_key() in _token_cache:
        return _token_cache[_cache_key()]
    resp = requests.post(_BAIDU_TOKEN_URL, params=_baidu_token_params(), timeout=10)
    resp.raise_for_status()
    token = resp.json()["access_token"]
    _token_cache[_cache_key()] = token
    return token


def _baidu_handwriting_sync(image_path: str | Path) -> str:
    image_b64 = base64.b64encode(Path(image_path).read_bytes()).decode("utf-8")
    resp = requests.post(
        _BAIDU_HANDWRITING_URL,
        params={"access_token": _get_baidu_token_sync()},
        data={"image": image_b64},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    resp.raise_for_status()
    return _parse_handwriting(resp.json())


def recognize(image_path: str | Path) -> str:
    """同步 OCR 入口

    路由优先级：
    1. 输入本身是 .txt（演示场景）→ 直接读取，不论是否配 OCR Key
    2. is_ocr_mock() 为真 → 找同名 .txt sidecar 兜底
    3. 真实模式 → 调用百度手写识别
    """
    image_path = str(image_path)

    # 路径 1：txt 直读（演示稳定，兼容 sample01_student.txt 这类纯文本输入）
    if image_path.lower().endswith(".txt") and Path(image_path).exists():
        return Path(image_path).read_text(encoding="utf-8")

    if is_ocr_mock():
        logger.debug("[recognize] 走 mock 分支")
        text = _read_sidecar_text(image_path)
        if text is not None:
            return text
        logger.warning(
            "[recognize] mock 模式下未找到同名 txt，使用内置兜底文本：%s", image_path
        )
        return _DEFAULT_MOCK_TEXT

    try:
        return _baidu_handwriting_sync(image_path)
    except Exception as e:
        # 兜底：把不可恢复的云端错误降级为本地 mock，保证 Demo 与评测流程可继续
        return _fallback_text_on_ocr_failure(image_path, e)


# ---------- 异步实现 ----------

async def _get_baidu_token_async(client: httpx.AsyncClient) -> str:
    if _cache_key() in _token_cache:
        return _token_cache[_cache_key()]
    resp = await client.post(_BAIDU_TOKEN_URL, params=_baidu_token_params(), timeout=10)
    resp.raise_for_status()
    token = resp.json()["access_token"]
    _token_cache[_cache_key()] = token
    return token


async def _baidu_handwriting_async(image_path: str | Path) -> str:
    image_b64 = base64.b64encode(Path(image_path).read_bytes()).decode("utf-8")
    async with httpx.AsyncClient(timeout=30) as client:
        token = await _get_baidu_token_async(client)
        resp = await client.post(
            _BAIDU_HANDWRITING_URL,
            params={"access_token": token},
            data={"image": image_b64},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    resp.raise_for_status()
    return _parse_handwriting(resp.json())


async def arecognize(image_path: str | Path) -> str:
    """异步 OCR 入口（AsyncNode 用）

    路由优先级与 recognize() 一致：txt 直读 → mock sidecar → 真实百度。
    """
    image_path = str(image_path)

    # 路径 1：txt 直读
    if image_path.lower().endswith(".txt") and Path(image_path).exists():
        await asyncio.sleep(0)
        return Path(image_path).read_text(encoding="utf-8")

    if is_ocr_mock():
        await asyncio.sleep(0)
        logger.debug("[arecognize] 走 mock 分支")
        text = _read_sidecar_text(image_path)
        if text is not None:
            return text
        logger.warning(
            "[arecognize] mock 模式下未找到同名 txt，使用内置兜底文本：%s", image_path
        )
        return _DEFAULT_MOCK_TEXT

    try:
        return await _baidu_handwriting_async(image_path)
    except Exception as e:
        # 异步链路同样兜底，避免 PocketFlow AsyncNode 因 OCR 报错直接终止
        await asyncio.sleep(0)
        return _fallback_text_on_ocr_failure(image_path, e)
