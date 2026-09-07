#!/usr/bin/env bash
set -euo pipefail

confirm_value='HUAI_ADMIN_DEMO_LOCAL_ONLY'
if [[ "${HUAI_ADMIN_DEMO_CONFIRM:-}" != "$confirm_value" ]]; then
  echo "Refusing to start. Set HUAI_ADMIN_DEMO_CONFIRM=$confirm_value for the local TEST_GENERATOR demo." >&2
  exit 2
fi
if [[ "${HUAI_ENV:-}" == "production" || "${HUAI_ENV:-}" == "prod" ]]; then
  echo "Refusing to start an admin demo in a production environment." >&2
  exit 2
fi

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ -n "${HUAI_ADMIN_DEMO_PYTHON:-}" ]]; then
  demo_python="$HUAI_ADMIN_DEMO_PYTHON"
elif [[ -x "$project_root/.venv/bin/python" ]]; then
  demo_python="$project_root/.venv/bin/python"
else
  demo_python="python3.12"
fi
if ! command -v "$demo_python" >/dev/null 2>&1; then
  echo "Refusing to start: $demo_python is unavailable. Set HUAI_ADMIN_DEMO_PYTHON to the project Python 3.11+ runtime." >&2
  exit 2
fi
if ! "$demo_python" -c 'import sys, fastapi, uvicorn; assert sys.version_info >= (3, 11)' >/dev/null 2>&1; then
  echo "Refusing to start: the selected Python must be 3.11+ with FastAPI and Uvicorn installed." >&2
  exit 2
fi
command -v curl >/dev/null 2>&1 || { echo "Refusing to start: curl is required for the API readiness check." >&2; exit 2; }
cleanup() {
  [[ -n "${api_pid:-}" ]] && kill "$api_pid" 2>/dev/null || true
  [[ -n "${vite_pid:-}" ]] && kill "$vite_pid" 2>/dev/null || true
  [[ -n "${api_pid:-}" ]] && wait "$api_pid" 2>/dev/null || true
  [[ -n "${vite_pid:-}" ]] && wait "$vite_pid" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

cd "$project_root"
PYTHONPATH="$project_root/src" HUAI_ADMIN_DEMO_CONFIRM="$confirm_value" "$demo_python" -m uvicorn \
  huahai_iot_admin.demo_app:create_admin_demo_app --factory --host 127.0.0.1 --port 8081 &
api_pid=$!

api_ready=0
for _attempt in $(seq 1 50); do
  if ! kill -0 "$api_pid" 2>/dev/null; then
    wait "$api_pid" || true
    echo "Refusing to start the frontend: the local admin API exited before becoming ready." >&2
    exit 3
  fi
  if curl --fail --silent http://127.0.0.1:8081/healthz >/dev/null 2>&1; then
    api_ready=1
    break
  fi
  sleep 0.1
done
[[ "$api_ready" -eq 1 ]] || { echo "Refusing to start the frontend: the local admin API readiness check timed out." >&2; exit 3; }

cd "$project_root/admin-web"
npm run dev:api -- --host 127.0.0.1 --port 4174 &
vite_pid=$!
wait "$vite_pid"
