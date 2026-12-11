# pull_board_trip.py - 外出纯板子路测返程后，一键从板载 SD:/UFS: 拉取 trip_log.jsonl 入库并导出 CSV/GeoJSON

import argparse
import base64
import json
import os
import sys
import time
import serial

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT_DIR, "tools"))
sys.path.insert(0, os.path.join(ROOT_DIR, "server"))

from deploy_probe import enter_raw_repl, exec_raw  # noqa: E402
from probe_engine import ProbeStore, export_csv, export_geojson  # noqa: E402

DEFAULT_DB = os.path.join(ROOT_DIR, "server", "probe_data.db")
EXPORTS_DIR = os.path.join(ROOT_DIR, "exports")


def pull_trip_from_board(ser, clear_after=False):
    detect_code = """
import binascii
from quectel import File
found = None
size = 0
for p in ('SD:trip_log.jsonl', 'trip_log.jsonl'):
    prefix = 'SD:*' if p.startswith('SD:') else '*'
    name = p[3:] if p.startswith('SD:') else p
    try:
        for info in File.listdir(prefix):
            if info.name() == name or info.name().endswith(':' + name):
                sz = info.size()
                if sz > 0:
                    found = p
                    size = sz
                    break
    except Exception:
        pass
    if found:
        break
print(found or '', size)
"""
    out = exec_raw(ser, detect_code, timeout=15.0).strip().splitlines()[-1]
    parts = out.split()
    if len(parts) < 2 or not parts[0] or int(parts[1]) <= 0:
        return None, b""
    path, total_size = parts[0], int(parts[1])
    print(f"[PULL] 检测到板载行程文件: {path} ({total_size} bytes)")

    raw = bytearray()
    offset = 0
    chunk_sz = 384
    while offset < total_size:
        code = f"""
import binascii
from quectel import File
f = File.open({path!r}, 'r')
f.seek({offset}, File.SEEK_SET)
d = f.read({chunk_sz})
f.close()
print(binascii.b2a_base64(d).decode().strip())
"""
        b64 = exec_raw(ser, code, timeout=15.0).strip().splitlines()[-1]
        if not b64:
            break
        piece = base64.b64decode(b64)
        if not piece:
            break
        raw += piece
        offset += len(piece)
        print(f"  ... 已读取 {offset}/{total_size} bytes ({offset * 100 // total_size}%)")

    if clear_after:
        exec_raw(ser, f"from quectel import File\nFile.remove({path!r})\nprint('CLEARED')", timeout=10.0)
        print(f"[PULL] 已清空板载行程文件: {path}")

    return path, bytes(raw)


def main():
    parser = argparse.ArgumentParser(description="从开发板 SD/UFS 一键导出独立路测行程至本地数据库与 CSV/GeoJSON")
    parser.add_argument("--port", default="/dev/ttyACM0")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--db", default=DEFAULT_DB)
    parser.add_argument("--clear-board", action="store_true", help="成功导出后清空板载 trip_log.jsonl")
    parser.add_argument("--reboot", action="store_true", help="导出完毕后软复位恢复板子自动运行")
    args = parser.parse_args()

    ser = serial.Serial(args.port, args.baud, timeout=0.25)
    try:
        enter_raw_repl(ser, auto_reset=True, wait_reset=True)
        try:
            exec_raw(ser, "from quectel import Log\nLog().set_level(Log.NONE)", timeout=5.0)
        except Exception:
            pass
        path, raw = pull_trip_from_board(ser, clear_after=args.clear_board)
        if args.reboot:
            ser.write(b"\x02")
            time.sleep(0.1)
            ser.write(b"\x04")
            print("[REBOOT] 开发板已软复位恢复独立运行。")
        else:
            ser.write(b"\x02")
    finally:
        ser.close()

    if not raw:
        print("[INFO] 板载 SD/UFS 暂无行程记录 (trip_log.jsonl)。")
        return

    records = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                records.append(obj)
        except Exception:
            pass

    store = ProbeStore(args.db)
    try:
        ingested = [store.ingest_point(r) for r in records]
    finally:
        store.close()

    os.makedirs(EXPORTS_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    csv_path = os.path.join(EXPORTS_DIR, f"board_trip_{stamp}.csv")
    geo_path = os.path.join(EXPORTS_DIR, f"board_trip_{stamp}.geojson")
    with open(csv_path, "w", encoding="utf-8-sig") as f:
        f.write(export_csv(ingested))
    with open(geo_path, "w", encoding="utf-8") as f:
        json.dump(export_geojson(ingested, coord="gcj02"), f, ensure_ascii=False, indent=2)

    print(f"[DONE] 已导入 {len(ingested)} 条板载行程记录至 {args.db}")
    print(f"  - CSV:     {csv_path}")
    print(f"  - GeoJSON: {geo_path}")


if __name__ == "__main__":
    main()
