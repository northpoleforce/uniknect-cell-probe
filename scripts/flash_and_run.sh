#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${1:-/dev/ttyACM0}"

echo "=== UniKnect 基站信号巡检探针 · 一键刷入并启动 ==="
echo "项目目录: $ROOT_DIR"
echo "目标串口: $PORT"

if [[ ! -e "$PORT" ]]; then
  echo "[ERR] 未检测到串口 $PORT，请确认已用 Micro-USB 连接 NUCLEO-F413ZH 的 CN1 口。"
  exit 1
fi

if [[ ! -r "$PORT" || ! -w "$PORT" ]]; then
  echo "[WARN] 当前用户对 $PORT 缺少读写权限，尝试使用 setfacl 授权..."
  sudo setfacl -m "u:${USER}:rw" "$PORT"
fi

# 支持透传额外参数，例如 --run-test 或 --no-wait-reset
shift || true
python3 -u "$ROOT_DIR/tools/deploy_probe.py" --port "$PORT" --reboot --monitor "$@"
