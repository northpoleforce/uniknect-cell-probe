#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="8088"
BROKER="broker.emqx.io"
NO_MQTT=0
WITH_SIM=0
WITH_SERIAL=0
KEEP_SIM=0
NO_REPLACE=0
SERIAL_PORT="/dev/ttyACM0"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) PORT="$2"; shift 2 ;;
    --broker) BROKER="$2"; shift 2 ;;
    --no-mqtt) NO_MQTT=1; shift ;;
    --sim) WITH_SIM=1; shift ;;
    --serial) WITH_SERIAL=1; shift ;;
    --serial-port) SERIAL_PORT="$2"; WITH_SERIAL=1; shift 2 ;;
    --keep-sim) KEEP_SIM=1; shift ;;
    --no-replace) NO_REPLACE=1; shift ;;
    -h|--help)
      cat <<EOF
用法: $0 [选项]
  --port <端口号>        Web 看板监听端口（默认 8088）
  --broker <主机>        MQTT Broker（默认 broker.emqx.io）
  --no-mqtt              关闭公网 MQTT 订阅（适合内网/离线/串口桥接模式）
  --sim                  启动后自动注入一组模拟路测与断网补传轨迹（优先锚定实机城市坐标）
  --serial               同时启动 USB 串口桥接器实时转发开发板数据到看板
  --serial-port <设备>   指定串口路径（默认 /dev/ttyACM0，隐含 --serial）
  --keep-sim             在 --serial 模式下保留既有 sim_probe_01 仿真数据（默认自动清理旧仿真点）
  --no-replace           目标端口被旧探针实例占用时不自动替换，直接报错退出
EOF
      exit 0
      ;;
    *) echo "未知参数: $1"; exit 1 ;;
  esac
done

port_is_listening() {
  local target_port="$1"
  if command -v ss >/dev/null 2>&1; then
    ss -tln "sport = :${target_port}" 2>/dev/null | grep -q LISTEN
  elif command -v lsof >/dev/null 2>&1; then
    lsof -tiTCP:"${target_port}" -sTCP:LISTEN >/dev/null 2>&1
  else
    return 1
  fi
}

find_port_pids() {
  local target_port="$1"
  if command -v ss >/dev/null 2>&1; then
    ss -tlnp "sport = :${target_port}" 2>/dev/null \
      | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u || true
  elif command -v lsof >/dev/null 2>&1; then
    lsof -tiTCP:"${target_port}" -sTCP:LISTEN 2>/dev/null | sort -u || true
  fi
}

check_and_prepare_port() {
  if ! port_is_listening "$PORT"; then
    return 0
  fi

  local pids
  pids="$(find_port_pids "$PORT")"
  if [[ -z "$pids" ]]; then
    echo "[ERR] 端口 ${PORT} 已被其他用户或系统进程占用，无法自动接管。"
    echo "请改用其他端口启动，例如: $0 --port $((PORT + 1)) --no-mqtt --serial"
    exit 98
  fi

  local foreign=0
  local own_pids=()
  for pid in $pids; do
    local cmd
    cmd="$(ps -p "$pid" -o args= 2>/dev/null || true)"
    if [[ "$cmd" == *"$ROOT_DIR/server/app.py"* || "$cmd" == *"server/app.py"* ]]; then
      own_pids+=("$pid")
    else
      echo "[ERR] 端口 ${PORT} 已被其他进程占用: PID=${pid} (${cmd:-unknown})"
      foreign=1
    fi
  done

  if [[ "$foreign" -eq 1 ]]; then
    echo "请改用其他端口启动，例如: $0 --port $((PORT + 1)) --no-mqtt --serial"
    exit 98
  fi

  if [[ "$NO_REPLACE" -eq 1 ]]; then
    echo "[ERR] 端口 ${PORT} 已被旧的探针后端占用 (PID=${own_pids[*]})，且指定了 --no-replace。"
    echo "请先停止旧实例，或改用 --port $((PORT + 1)) 启动。"
    exit 98
  fi

  echo "[INFO] 检测到端口 ${PORT} 上已有旧的探针后端进程 (PID=${own_pids[*]})，正在自动停止并重启替换..."
  for pid in "${own_pids[@]}"; do
    kill "$pid" 2>/dev/null || true
  done

  # 同时清理可能残留的同串口旧桥接器，避免串口争抢
  if [[ "$WITH_SERIAL" -eq 1 ]]; then
    pkill -f "tools/serial_bridge.py.*--port ${SERIAL_PORT}" 2>/dev/null || true
  fi

  for _ in $(seq 1 25); do
    if [[ -z "$(find_port_pids "$PORT")" ]]; then
      return 0
    fi
    sleep 0.2
  done

  for pid in "${own_pids[@]}"; do
    kill -9 "$pid" 2>/dev/null || true
  done
  sleep 0.3
  if [[ -n "$(find_port_pids "$PORT")" ]]; then
    echo "[ERR] 无法释放端口 ${PORT}，请手动检查后重试。"
    exit 98
  fi
}

SERVER_PID=""
BRIDGE_PID=""
CLEANED=0
cleanup() {
  if [[ "$CLEANED" -eq 1 ]]; then
    return
  fi
  CLEANED=1
  echo ""
  echo "[STOP] 正在关闭后台服务..."
  [[ -n "$BRIDGE_PID" ]] && kill "$BRIDGE_PID" 2>/dev/null || true
  [[ -n "$SERVER_PID" ]] && kill "$SERVER_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

check_and_prepare_port

ARGS=(--host 0.0.0.0 --port "$PORT" --broker "$BROKER")
if [[ "$NO_MQTT" -eq 1 ]]; then
  ARGS+=(--no-mqtt)
fi

echo "=== 启动基站信号巡检探针后端与 Web 看板 ==="
python3 -u "$ROOT_DIR/server/app.py" "${ARGS[@]}" &
SERVER_PID=$!

# 从相同的环境变量/令牌文件读取认证，避免把令牌放到命令行参数中。
probe_request() {
  python3 - "$ROOT_DIR/server" "$PORT" "$@" <<'PYREQUEST'
import sys, urllib.request
sys.path.insert(0, sys.argv[1])
import security
port, path = sys.argv[2:4]
token = security.load_admin_token()
headers = {"X-Admin-Token": token} if token else {}
data = None
if len(sys.argv) > 4:
    data = sys.argv[4].encode()
    headers["Content-Type"] = "application/json"
req = urllib.request.Request("http://127.0.0.1:" + port + path, data=data, headers=headers)
with urllib.request.urlopen(req, timeout=2) as response:
    print(response.read().decode())
PYREQUEST
}

# 严格等待：确认新进程存活 AND /api/health 返回的 pid 精确匹配 SERVER_PID
READY=0
for _ in $(seq 1 35); do
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "[ERR] 后端进程提前退出，启动失败（请查看上方错误信息）。"
    exit 1
  fi
  HEALTH_JSON="$(probe_request /api/health 2>/dev/null || true)"
  if [[ -n "$HEALTH_JSON" ]] && python3 -c '
import json, sys
try:
    d = json.loads(sys.argv[1])
    sys.exit(0 if d.get("ok") and int(d.get("pid", -1)) == int(sys.argv[2]) else 1)
except Exception:
    sys.exit(1)
' "$HEALTH_JSON" "$SERVER_PID"; then
    READY=1
    break
  fi
  sleep 0.2
done

if [[ "$READY" -ne 1 ]]; then
  echo "[ERR] 后端在超时内未就绪，请检查端口 ${PORT} 或日志输出。"
  exit 1
fi

# 实机串口模式下默认清理遗留的上海/旧仿真轨迹，避免与真实设备城市混淆
if [[ "$WITH_SERIAL" -eq 1 && "$WITH_SIM" -eq 0 && "$KEEP_SIM" -eq 0 ]]; then
  probe_request /api/clear '{"dev":"sim_probe_01"}' >/dev/null 2>&1 || true
  echo "[INFO] 已自动清理旧仿真数据 (sim_probe_01)，仅保留真实设备记录（如需保留可加 --keep-sim）。"
fi

if [[ "$WITH_SIM" -eq 1 ]]; then
  probe_request /api/simulate '{"dev":"sim_probe_01"}' >/dev/null
  echo "[SIM] 已注入一组模拟路测与断网补传轨迹（已优先锚定实机所在城市）。"
fi

echo ""
echo "====================================================================="
echo "  Web 热力图看板已就绪（已绑定 0.0.0.0:${PORT}，远程 API 访问需要管理令牌）"
echo "---------------------------------------------------------------------"
python3 - "$PORT" "$HEALTH_JSON" <<'PY'
import json, sys
port = sys.argv[1]
try:
    urls = json.loads(sys.argv[2]).get("access_urls") or []
except Exception:
    urls = [{"iface": "lo", "cidr": "127.0.0.1/8", "url": f"http://127.0.0.1:{port}"}]
for item in urls:
    iface = item.get("iface", "-")
    cidr = item.get("cidr", "-")
    url = item.get("url", f"http://127.0.0.1:{port}")
    tag = "本机回环" if iface == "lo" else ("局域网/Wi-Fi" if iface.startswith(("wl", "en", "eth")) else "容器/虚拟子网")
    print(f"  [{tag:^8s}] {iface:16s} ({cidr:18s}) -> {url}")
PY
echo "---------------------------------------------------------------------"
echo "  按 Ctrl+C 停止看板服务"
echo "====================================================================="
echo ""

if [[ "$WITH_SERIAL" -eq 1 ]]; then
  if [[ -e "$SERIAL_PORT" ]]; then
    if [[ ! -r "$SERIAL_PORT" || ! -w "$SERIAL_PORT" ]]; then
      echo "[WARN] 当前用户对 $SERIAL_PORT 缺少读写权限，请执行: sudo setfacl -m u:${USER}:rw $SERIAL_PORT"
    fi
    python3 -u "$ROOT_DIR/tools/serial_bridge.py" --port "$SERIAL_PORT" --url "http://127.0.0.1:${PORT}/api/ingest" &
    BRIDGE_PID=$!
  else
    echo "[WARN] 未检测到串口 $SERIAL_PORT，跳过串口桥接。"
  fi
fi

if command -v xdg-open >/dev/null 2>&1 && [[ -n "${DISPLAY:-}" ]]; then
  xdg-open "http://127.0.0.1:${PORT}" >/dev/null 2>&1 || true
fi

wait "$SERVER_PID"
