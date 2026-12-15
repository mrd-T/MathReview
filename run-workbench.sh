#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
umask 077
PORT="${MATHREVIEW_WORKBENCH_PORT:-7865}"
echo "Starting MathReview 2.0 Teacher Workbench on http://127.0.0.1:${PORT}"
exec .venv/bin/python -m uvicorn workbench.server:app --host 127.0.0.1 --port "$PORT"
