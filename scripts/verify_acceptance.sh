#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
echo "=============================================="
echo "  UniKnect 基站信号巡检探针 · 一键自动化验收"
echo "=============================================="

echo ""
echo "[1/4] 静态语法校验 (Python py_compile + 前端 JS node --check)..."
python3 -m py_compile \
  "$ROOT_DIR"/micropython/cell_probe/*.py \
  "$ROOT_DIR"/server/*.py \
  "$ROOT_DIR"/tools/*.py \
  "$ROOT_DIR"/tests/*.py
echo "  -> Python 语法校验 PASS"
bash -n "$ROOT_DIR"/scripts/*.sh
echo "  -> Shell 脚本语法校验 PASS"

if command -v node >/dev/null 2>&1; then
  python3 -c "
import re, subprocess, tempfile, os
html = open('$ROOT_DIR/web/index.html', encoding='utf-8').read()
blocks = re.findall(r'<script>([\s\S]*?)</script>', html)
with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False) as tf:
    tf.write('\n'.join(blocks))
    path = tf.name
try:
    subprocess.run(['node', '--check', path], check=True)
finally:
    os.remove(path)
"
  echo "  -> Web 前端内联 JS 语法校验 PASS"
else
  echo "  -> 跳过 JS 校验（未检测到 node）"
fi

echo ""
echo "[2/4] 运行单元测试与安全集成测试 (pytest)..."
python3 -m pytest -v "$ROOT_DIR/tests"

echo ""
echo "[3/4] 临时后端服务全接口闭环验收..."
python3 - <<PY
import json, os, sys, tempfile, threading, urllib.request
sys.path.insert(0, os.path.join("$ROOT_DIR", "server"))
from app import create_server

with tempfile.TemporaryDirectory() as tmp:
    httpd, ctx = create_server(host="127.0.0.1", port=0, db_path=os.path.join(tmp, "acc.db"), enable_mqtt=False)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{port}"
        req = urllib.request.Request(
            base + "/api/simulate",
            data=json.dumps({"dev": "acc_probe"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=5).read()
        pts = json.loads(urllib.request.urlopen(base + "/api/points?only_fix=1").read().decode())
        grid = json.loads(urllib.request.urlopen(base + "/api/grid?cell_m=80").read().decode())
        alerts = json.loads(urllib.request.urlopen(base + "/api/alerts").read().decode())
        csv_txt = urllib.request.urlopen(base + "/api/export.csv").read().decode()
        gj = json.loads(urllib.request.urlopen(base + "/api/export.geojson").read().decode())
        assert pts["count"] > 0 and grid["count"] > 0 and alerts["count"] >= 1
        assert "cell_id" in csv_txt and len(gj["features"]) == pts["count"]
        print(f"  -> API 闭环 PASS (固定点={pts['count']}, 网格={grid['count']}, 告警={alerts['count']})")
    finally:
        httpd.shutdown()
        httpd.server_close()
        ctx.store.close()
PY

echo ""
echo "[4/4] 检查硬件串口与宿主机 MQTT 端口连通性..."
if [[ -e /dev/ttyACM0 ]]; then
  echo "  -> 已检测到 /dev/ttyACM0（刷入请运行: ./scripts/flash_and_run.sh）"
else
  echo "  -> 未检测到 /dev/ttyACM0（如仅验收后端/Web 可忽略）"
fi

python3 - <<PY
import sys
sys.path.insert(0, "$ROOT_DIR/server")
from mqtt_lite import MQTTLiteClient
c = MQTTLiteClient("acc_mqtt_chk", "broker.emqx.io", 1883)
try:
    c.connect(timeout=3.0)
    print("  -> 本机出站 MQTT (broker.emqx.io:1883) 握手 CONNACK PASS")
    c.stop()
except Exception as e:
    print(f"  -> 本机出站 MQTT 1883 握手受限 ({e})；建议使用 ./scripts/start_dashboard.sh --no-mqtt --serial 走串口直连或本地仿真")
PY

echo ""
echo "=== 自动化验收完成 ==="
