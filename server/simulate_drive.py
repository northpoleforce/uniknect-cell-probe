# simulate_drive.py - 路测与断网补传高保真仿真器（支持直接写入或经 MQTT 发布）

import json
import math
import random
import time


def build_simulated_route(device_id="sim_probe_01", base_ts=None, start_lat=None, start_lon=None):
    """
    生成一条包含 4 个典型现场演示阶段的模拟路测轨迹：
    1. 室内起步（无 GNSS FIX，中等弱信号）
    2. 户外道路正常行驶（3D FIX，信号良好 -78~-90 dBm）
    3. 隧道/遮挡弱覆盖区域（连续低于 -105 dBm 触发告警 + 断网缓存 backfill=True）
    4. 驶出恢复注网 + 路口停留减速
    优先以传入的 start_lat / start_lon（真实设备或用户当前城市坐标）为起点，未指定时使用兜底演示坐标。
    """
    if base_ts is None:
        base_ts = int(time.time()) - 180

    lat0 = float(start_lat) if start_lat is not None else 31.16840
    lon0 = float(start_lon) if start_lon is not None else 121.39910
    records = []
    seq = 0
    ts = base_ts

    # 阶段 1：室内无 FIX 对照点（3 点）
    for _ in range(3):
        seq += 1
        ts += 5
        rsrp = random.randint(-104, -96)
        records.append(
            {
                "dev": device_id,
                "seq": seq,
                "ts": ts,
                "ts_ok": True,
                "lat": None,
                "lon": None,
                "alt": None,
                "spd": 0.0,
                "hdop": None,
                "sat": 1,
                "fix": "NONE",
                "rsrp": rsrp,
                "rsrq": -7,
                "rssi": rsrp + 25,
                "sinr_raw": 55,
                "cell_id": "95574D",
                "pci": 4,
                "earfcn": 38400,
                "band": 39,
                "motion": 0,
                "g_delta": 0.03,
                "temp": 25.4,
                "humi": 52.0,
                "lux_v": 0.65,
                "backfill": False,
            }
        )

    # 阶段 2~4：户外连续移动轨迹（36 点）
    total_pts = 36
    for i in range(total_pts):
        seq += 1
        ts += 3
        progress = i / float(total_pts - 1)
        # 构造一条弧形道路轨迹
        lat = lat0 + progress * 0.0085 + 0.0012 * math.sin(progress * math.pi * 1.5)
        lon = lon0 + progress * 0.0110 + 0.0008 * math.cos(progress * math.pi * 2.0)

        # 模拟第 14~21 点经过信号盲区/拔天线断网补传段
        in_hole = 14 <= i <= 21
        is_dwell = i >= 32
        if in_hole:
            rsrp = random.randint(-118, -107)
            sinr_raw = random.randint(36, 48)
            spd = 36.0
        elif is_dwell:
            rsrp = random.randint(-84, -76)
            sinr_raw = random.randint(80, 92)
            spd = 0.4
            # 停留点保持位置几乎不变
            lat = lat0 + 0.0082
            lon = lon0 + 0.0108
        else:
            rsrp = random.randint(-94, -74)
            sinr_raw = random.randint(68, 90)
            spd = round(28.0 + 12.0 * math.sin(i * 0.3), 1)

        records.append(
            {
                "dev": device_id,
                "seq": seq,
                "ts": ts,
                "ts_ok": True,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "alt": round(12.0 + math.sin(i * 0.2) * 2.5, 1),
                "spd": spd,
                "cog": round((45 + i * 3) % 360, 1),
                "hdop": round(random.uniform(0.8, 1.6), 2),
                "sat": random.randint(9, 14),
                "fix": "3D",
                "rsrp": rsrp,
                "rsrq": -14 if in_hole else -6,
                "rssi": rsrp + 24,
                "sinr_raw": sinr_raw,
                "cell_id": "95574D" if i < 18 else "95581A",
                "pci": 4 if i < 18 else 118,
                "earfcn": 38400 if i < 18 else 1650,
                "band": 39 if i < 18 else 3,
                "motion": 0 if is_dwell else 1,
                "g_delta": 0.04 if is_dwell else round(random.uniform(0.8, 1.9), 2),
                "temp": 26.2,
                "humi": 49.5,
                "lux_v": 2.45,
                "backfill": in_hole,
            }
        )
    return records


def run_mqtt_simulation(broker="broker.emqx.io", port=1883, device_id="sim_probe_01", delay_s=0.15):
    from mqtt_lite import MQTTLiteClient

    client = MQTTLiteClient(f"{device_id}_pub", broker, port)
    client.connect(timeout=10.0)
    topic = f"uniknect/cell_probe/{device_id}/telemetry"
    pts = build_simulated_route(device_id=device_id)
    try:
        for idx, rec in enumerate(pts, 1):
            client.publish(topic, json.dumps(rec))
            print(f"[SIM] ({idx}/{len(pts)}) seq={rec['seq']} rsrp={rec['rsrp']} backfill={rec['backfill']}")
            if delay_s > 0:
                time.sleep(delay_s)
    finally:
        client.stop()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Simulate UniKnect drive test over MQTT")
    parser.add_argument("--broker", default="broker.emqx.io")
    parser.add_argument("--port", type=int, default=1883)
    parser.add_argument("--dev", default="sim_probe_01")
    parser.add_argument("--delay", type=float, default=0.15)
    args = parser.parse_args()
    run_mqtt_simulation(args.broker, args.port, args.dev, args.delay)
