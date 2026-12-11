#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${1:-/dev/ttyACM0}"
shift || true

echo "=== 从开发板 SD/UFS 一键导出独立路测行程 ==="
python3 -u "$ROOT_DIR/tools/pull_board_trip.py" --port "$PORT" --reboot "$@"
