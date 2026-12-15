#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
umask 077
export GRADIO_ANALYTICS_ENABLED=False

case "${1:-demo}" in
  demo) export ZHUPI_GRADIO_PORT="${ZHUPI_GRADIO_PORT:-7862}" ZHUPI_FORCE_MOCK=1 ;;
  live) export ZHUPI_GRADIO_PORT="${ZHUPI_GRADIO_PORT:-7863}" ZHUPI_FORCE_MOCK=0
    .venv/bin/python -c 'from utils.config import is_llm_mock,is_ocr_mock; import sys; sys.exit("请先在 .env 中配置 DeepSeek 或豆包，以及百度 OCR") if is_llm_mock() or is_ocr_mock() else None' ;;
  *) echo "Usage: ./run-wsl.sh [demo|live]"; exit 2 ;;
esac
exec .venv/bin/python -u app.py
