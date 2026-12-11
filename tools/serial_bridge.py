# serial_bridge.py - USB 串口直连桥接器（监听开发板 [PROBE_JSON] 与 +QENG 小区行，实时灌入后端看板）

import argparse
import ipaddress
import json
import os
import re
import sys
import time
import urllib.request
from urllib.parse import urlsplit
import serial

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server")))
from probe_engine import parse_qeng_servingcell  # noqa: E402
from security import load_admin_token  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def extract_json_object(text):
    """剥离 ANSI 颜色码并提取首段完整花括号 JSON 对象，防止底层 C 日志穿插导致解析失败。"""
    cleaned = ANSI_RE.sub("", text).strip()
    start = cleaned.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for idx in range(start, len(cleaned)):
        ch = cleaned[idx]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return json.loads(cleaned[start : idx + 1])
    return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def post_point(ingest_url, record, admin_token=None):
    parts = urlsplit(ingest_url)
    if admin_token and parts.scheme != "https":
        try:
            is_loopback = parts.scheme == "http" and ipaddress.ip_address(parts.hostname).is_loopback
        except ValueError:
            is_loopback = False
        if not is_loopback:
            raise ValueError("管理令牌只能通过 HTTPS 或本机回环地址发送")
    body = json.dumps(record, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if admin_token:
        headers["X-Admin-Token"] = admin_token
    req = urllib.request.Request(
        ingest_url,
        data=body,
        headers=headers,
        method="POST",
    )
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=4.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def run_bridge(port="/dev/ttyACM0", baud=115200, ingest_url="http://127.0.0.1:8088/api/ingest", admin_token=None):
    print(f"=== USB 串口桥接启动: {port} ({baud}) -> {ingest_url} ===")
    last_cell = {}

    while True:
        ser = None
        try:
            ser = serial.Serial(port, baud, timeout=0.5)
            # 丢弃打开串口瞬间的残缺半行，避免首帧 JSON 截断报错
            ser.reset_input_buffer()
            print(f"[BRIDGE] 已连接 {port}，等待开发板采样帧（不发送中断，支持热拔插/RESET）...")
            buf = b""
            first_line = True
            while True:
                chunk = ser.read(256)
                if not chunk:
                    continue
                buf += chunk
                while b"\n" in buf:
                    raw_line, buf = buf.split(b"\n", 1)
                    line = ANSI_RE.sub("", raw_line.decode("utf-8", errors="replace")).strip()
                    if not line:
                        continue
                    if first_line:
                        first_line = False
                        # 如果刚连上就截到半截 [PROBE_JSON]，仅在结构完整时才解析
                        if "[PROBE_JSON]" in line and not line.rstrip().endswith("}"):
                            continue

                    qeng = parse_qeng_servingcell(line)
                    if qeng:
                        last_cell = qeng
                        continue

                    if "[PROBE_JSON]" in line:
                        json_part = line.split("[PROBE_JSON]", 1)[1].strip()
                        try:
                            rec = extract_json_object(json_part)
                            if not isinstance(rec, dict):
                                continue
                            for k in ("cell_id", "pci", "earfcn", "band", "rsrq", "rssi"):
                                if rec.get(k) is None and last_cell.get(k) is not None:
                                    rec[k] = last_cell[k]
                            res = post_point(ingest_url, rec, admin_token=admin_token)
                            print(
                                f"[BRIDGE->] seq={rec.get('seq')} rsrp={rec.get('rsrp')} "
                                f"cell={rec.get('cell_id')} fix={rec.get('fix')} -> ok={res.get('ok')}"
                            )
                        except Exception as e:
                            print(f"[BRIDGE-WARN] 转发失败: {e}")
                    elif line.startswith("[") or line.startswith("==="):
                        print(line)
        except KeyboardInterrupt:
            print("\n[BRIDGE] 已手动停止。")
            break
        except Exception as e:
            print(f"[BRIDGE] 串口待机/重连中 ({e})，2 秒后重试...")
            time.sleep(2.0)
        finally:
            if ser is not None:
                try:
                    ser.close()
                except Exception:
                    pass


def main():
    parser = argparse.ArgumentParser(
        description="将开发板串口遥测实时桥接至本地/云端看板后端",
        epilog="远程写入可通过 UNIKNECT_ADMIN_TOKEN 或 UNIKNECT_ADMIN_TOKEN_FILE 配置管理令牌。",
    )
    parser.add_argument("--port", default="/dev/ttyACM0")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--url", default="http://127.0.0.1:8088/api/ingest")
    args = parser.parse_args()
    try:
        admin_token = load_admin_token()
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    run_bridge(port=args.port, baud=args.baud, ingest_url=args.url, admin_token=admin_token)


if __name__ == "__main__":
    main()
