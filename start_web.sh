#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

PORT="${PORT:-7860}"
HOST="${HOST:-127.0.0.1}"

echo "=================================================================="
echo " QuantDesk Pro · 本地美股 K 线与 AI Agent 看盘工作台"
echo " 访问地址: http://${HOST}:${PORT}"
echo " 按 Ctrl+C 停止服务"
echo "=================================================================="

if [[ -x ".venv/bin/tvdot" ]]; then
  exec .venv/bin/tvdot web --host "${HOST}" --port "${PORT}" "$@"
elif command -v uv >/dev/null 2>&1; then
  exec uv run tvdot web --host "${HOST}" --port "${PORT}" "$@"
elif [[ -x ".venv/bin/python" ]]; then
  # Installing requirements.txt provides dependencies but no tvdot executable.
  exec .venv/bin/python -m tvdot.cli web --host "${HOST}" --port "${PORT}" "$@"
else
  exec python3 -m tvdot.cli web --host "${HOST}" --port "${PORT}" "$@"
fi
