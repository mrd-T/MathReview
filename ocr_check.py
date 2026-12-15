"""Upload one local image to Baidu handwriting OCR, without invoking an LLM."""
import argparse
import os
from pathlib import Path
from utils import call_ocr


def main():
    parser = argparse.ArgumentParser(description="将一张已脱敏的图片上传至百度手写识别，可能消耗额度。")
    parser.add_argument("image", type=Path)
    parser.add_argument("--send", action="store_true", help="确认上传这张图至百度 OCR")
    args = parser.parse_args()
    if not args.image.is_file() or args.image.suffix.lower() not in (".jpg", ".jpeg", ".png"):
        parser.error("请选择一张 PNG 或 JPEG 图片")
    if not args.send:
        parser.error("未上传。确认已脱敏后加 --send")
    if not all(os.environ.get(k) for k in ("BAIDU_OCR_API_KEY", "BAIDU_OCR_SECRET_KEY")):
        parser.error("请在 .env 配置百度 OCR")
    try:
        result = call_ocr._baidu_handwriting_sync(args.image)
    except Exception:
        parser.exit(1, "识别失败，请检查网络、凭据和百度手写识别额度。\n")
    print(result or "未识别到文字")


if __name__ == "__main__":
    main()
