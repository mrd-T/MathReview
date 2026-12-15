"""全局配置与 mock 开关

约定：任何外部 API 模块都优先调用本模块判断是否走 mock，
保证「.env 没填 Key 也能端到端跑通」。
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# 项目根目录：utils/config.py 的上两级
ROOT_DIR: Path = Path(__file__).resolve().parent.parent
SAMPLES_DIR: Path = ROOT_DIR / "data" / "samples"
OUTPUT_DIR: Path = ROOT_DIR / "data" / "output"
PROMPTS_DIR: Path = ROOT_DIR / "prompts"

# 启动时加载 .env（缺失时静默跳过）
load_dotenv(ROOT_DIR / ".env", override=False)

# 确保运行时目录存在
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def _truthy(v: str | None) -> bool:
    """字符串到布尔的宽松转换，用于解析 ZHUPI_FORCE_MOCK 等开关"""
    return bool(v) and v.strip().lower() not in ("0", "false", "no", "")


def force_mock() -> bool:
    """全局 mock 强制开关；未设置时返回 False，由各模块自行判断 Key 是否齐全"""
    return _truthy(os.getenv("ZHUPI_FORCE_MOCK"))


def is_ocr_mock() -> bool:
    """OCR 是否走 mock：强制开关打开 或 任一 Key 缺失"""
    if force_mock():
        return True
    return is_llm_mock() or not (os.getenv("BAIDU_OCR_API_KEY") and os.getenv("BAIDU_OCR_SECRET_KEY"))


def is_llm_mock() -> bool:
    """LLM 是否走 mock：强制开关打开 或两个模型服务均未配置"""
    if force_mock():
        return True
    return not (os.getenv("DEEPSEEK_API_KEY") or os.getenv("DOUBAO_API_KEY"))


def get_lev_thresholds() -> tuple[float, float]:
    """Levenshtein 双阈值：(高阈值=判对, 低阈值=判错)"""
    high = float(os.getenv("ZHUPI_LEV_HIGH", "0.85"))
    low = float(os.getenv("ZHUPI_LEV_LOW", "0.6"))
    return high, low


def get_llm_http_timeout() -> float:
    """豆包等 LLM HTTP 读超时（秒）。
    
    实测正常响应最慢 ~78s（整卷解析），默认 120s：
    - 保留足够余量不误杀合法慢响应
    - 挂死请求从等待 300s 缩短到 120s，再配合 2 次重试
    - 可通过 ZHUPI_LLM_HTTP_TIMEOUT 环境变量覆盖
    """
    return float(os.getenv("ZHUPI_LLM_HTTP_TIMEOUT", "120"))


def get_llm_http_retries() -> int:
    """读超时等可恢复错误时的额外重试次数（不含首次），默认 2（共最多 3 次请求）。"""
    return max(0, int(os.getenv("ZHUPI_LLM_HTTP_RETRIES", "2")))


def get_llm_max_concurrent() -> int:
    """全局 LLM 异步 HTTP 并发上限（asyncio.Semaphore）；与卷内并发、多卷 BatchFlow 叠加时仍可控。

    默认 8，可通过 ZHUPI_LLM_MAX_CONCURRENT 覆盖；至少为 1。
    """
    return max(1, int(os.getenv("ZHUPI_LLM_MAX_CONCURRENT", "8")))


def load_prompt(name: str) -> str:
    """读取 prompts/<name>.txt 文本，方便 Prompt 与代码分离迭代"""
    path = PROMPTS_DIR / f"{name}.txt"
    return path.read_text(encoding="utf-8")
