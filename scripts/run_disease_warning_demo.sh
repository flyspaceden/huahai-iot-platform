#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${HUAI_DISEASE_DEMO_PORT:-8769}"
PYTHON_BIN="${HUAI_DISEASE_DEMO_PYTHON:-}"

if [[ -z "$PYTHON_BIN" && -x "$PROJECT_DIR/.venv/bin/python" ]]; then
  PYTHON_BIN="$PROJECT_DIR/.venv/bin/python"
fi
if [[ -z "$PYTHON_BIN" && -x "$PROJECT_DIR/../huahai-iot-platform-base-screens/.venv/bin/python" ]]; then
  PYTHON_BIN="$PROJECT_DIR/../huahai-iot-platform-base-screens/.venv/bin/python"
fi
if [[ -z "$PYTHON_BIN" ]]; then
  PYTHON_BIN="$(command -v python3)"
fi

if ! "$PYTHON_BIN" -c 'import fastapi, uvicorn' >/dev/null 2>&1; then
  printf '%s\n' '缺少 FastAPI/uvicorn。请在当前 Python 环境安装项目 pyproject.toml 的运行依赖，或设置 HUAI_DISEASE_DEMO_PYTHON。' >&2
  exit 1
fi

printf '本地演示地址: http://127.0.0.1:%s/\n' "$PORT"
cd "$PROJECT_DIR"
exec "$PYTHON_BIN" -m uvicorn disease_warning_demo.server:app --host 127.0.0.1 --port "$PORT" --no-access-log
