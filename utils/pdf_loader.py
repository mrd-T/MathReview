"""PDF / 图片统一加载器

输入可能是图片或 PDF；本模块统一返回「图片路径列表」给 OCR 节点逐页识别。

依赖：pdf2image 需要系统安装 poppler；缺失或失败时优雅降级（返回 PDF 自身路径，
让上层选择改用 mock 同名 txt 或提示用户先转图片）。
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

# 支持的图片扩展名
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tiff"}


def _is_pdf(path: Path) -> bool:
    return path.suffix.lower() == ".pdf"


def _is_image(path: Path) -> bool:
    return path.suffix.lower() in _IMAGE_EXTS


def to_image_paths(input_path: str | Path, output_dir: str | Path | None = None) -> list[Path]:
    """将图片或 PDF 统一转换为图片路径列表

    Args:
        input_path: 输入文件路径
        output_dir: PDF 转图片后的保存目录；不传则使用输入文件同目录
    Returns:
        图片路径列表（PDF 多页 → 多个路径；单图 → 单元素列表）
    """
    p = Path(input_path)
    if not p.exists():
        raise FileNotFoundError(f"输入文件不存在：{p}")

    # 单图直接返回
    if _is_image(p):
        return [p]

    # PDF：尝试用 pdf2image 转换
    if _is_pdf(p):
        try:
            from pdf2image import convert_from_path
        except ImportError:
            logger.warning("[pdf_loader] pdf2image 未安装，PDF 输入将原样返回")
            return [p]

        out_dir = Path(output_dir) if output_dir else p.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            images = convert_from_path(str(p), dpi=200)
        except Exception as e:
            # 通常是 poppler 缺失；不让流水线挂掉，返回原 PDF 路径，上层会走 mock 兜底
            logger.warning("[pdf_loader] PDF 转图片失败（通常缺 poppler），原样返回：%s", e)
            return [p]

        paths: list[Path] = []
        for i, img in enumerate(images, start=1):
            out_path = out_dir / f"{p.stem}_page{i}.png"
            img.save(out_path, "PNG")
            paths.append(out_path)
        return paths

    # 其他类型：原样返回，让 OCR 模块去报错或 mock 兜底
    logger.warning("[pdf_loader] 未识别的文件类型：%s", p.suffix)
    return [p]
