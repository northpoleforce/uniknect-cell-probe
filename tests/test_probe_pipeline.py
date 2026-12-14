# test_probe_pipeline.py - 基站信号巡检探针全链路单元测试与端到端集成测试

import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "micropython", "cell_probe"))
sys.path.insert(0, os.path.join(ROOT, "server"))

import geo  # noqa: E402
import app  # noqa: E402
import mqtt_lite  # noqa: E402
import pytest  # noqa: E402
from probe_engine import ProbeStore, compute_grid, export_csv, export_geojson, parse_qeng_servingcell  # noqa: E402
from simulate_drive import build_simulated_route  # noqa: E402
from storage import ProbeStorage  # noqa: E402
from app import create_server  # noqa: E402


class _MemFileBackend:
    """内存模拟 FileBackend，用于验证 SD/UFS 降级、断网追加、批量补传与游标回退。"""

    def __init__(self, has_sd=False):
        self.has_sd = has_sd
        self.files = {}

    def probe_sd(self):
        return self.has_sd

    def exists(self, path):
        return path in self.files

    def file_size(self, path):
        return len(self.files.get(path, b""))

    def append_line(self, path, text):
        self.files[path] = self.files.get(path, b"") + text.encode("utf-8")

    def write_text(self, path, text):
        self.files[path] = text.encode("utf-8")

    def read_text(self, path):
        return self.files[path].decode("utf-8")

    def read_chunk(self, path, offset, size):
        data = self.files.get(path, b"")
        return data[offset : offset + size]

    def remove(self, path):
        self.files.pop(path, None)


def test_geo_conversions_and_gnss_time():
    # EC200U实测样本: raw=74 -> 74/2 - 23.5 = 13.5 dB
    assert geo.sinr_raw_to_db(74) == 13.5
    assert geo.sinr_raw_to_db(47) == 0.0
    assert geo.sinr_raw_to_db(255) is None
    assert geo.sinr_raw_to_db(-1) is None

    assert geo.rsrp_to_csq(-87) == 18
    assert geo.rsrp_to_csq(-60) == 31
    assert geo.rsrp_to_csq(-140) == 0
    assert geo.rsrp_to_csq(None) == 99

    assert geo.signal_grade(-80) == "EXCELLENT"
    assert geo.signal_grade(-92) == "GOOD"
    assert geo.signal_grade(-105) == "FAIR"
    assert geo.signal_grade(-115) == "POOR"

    # 上海坐标 WGS84 -> GCJ02 偏移应处于合理范围 (约 100~700m)
    glat, glon = geo.wgs84_to_gcj02(31.16842, 121.39912)
    dist = geo.haversine_m(31.16842, 121.39912, glat, glon)
    assert 100.0 < dist < 800.0

    # 国外坐标不做纠偏
    assert geo.wgs84_to_gcj02(37.7749, -122.4194) == (37.7749, -122.4194)

    dt = geo.parse_gnss_datetime("051226", "024836.50")
    assert dt == (2026, 12, 5, 2, 48, 36)
    assert geo.format_iso_utc(dt) == "2026-12-05T02:48:36Z"


def test_storage_sd_and_ufs_fallback_backfill():
    # 无 SD 卡时自动降级 UFS
    st = ProbeStorage(backend=_MemFileBackend(has_sd=False), ufs_limit=4096)
    assert st.media_name == "UFS"
    assert not st.has_pending()

    for i in range(1, 6):
        st.enqueue({"seq": i, "rsrp": -90 - i})
    assert st.has_pending()

    # 第一次只补传 2 条
    batch1, cur1 = st.read_batch(max_items=2)
    assert [x["seq"] for x in batch1] == [1, 2]
    st.commit(cur1)
    assert st.has_pending()

    # 第二次读取剩余 3 条并清空队列
    batch2, cur2 = st.read_batch(max_items=10)
    assert [x["seq"] for x in batch2] == [3, 4, 5]
    st.commit(cur2)
    assert not st.has_pending()

    # 插入 SD 卡时优先使用 SD: 前缀
    st_sd = ProbeStorage(backend=_MemFileBackend(has_sd=True), sd_limit=8192)
    assert st_sd.media_name == "SD"
    assert st_sd.data_file.startswith("SD:")


def test_mqtt_lite_packet_codec():
    pkt = mqtt_lite.encode_connect("probe_01", keepalive=45, username="u", password="p")
    assert pkt[0] == 0x10
    sub = mqtt_lite.encode_subscribe(12, [("uniknect/cell_probe/+/telemetry", 0)])
    assert sub[0] == 0x82

    pub = mqtt_lite.encode_publish("uniknect/cell_probe/p1/telemetry", '{"rsrp":-88}', qos=1, packet_id=7)
    # 跳过 fixed header 1B + remaining length 1B
    topic, payload, qos, pid = mqtt_lite.decode_publish_body(pub[0], pub[2:])
    assert topic == "uniknect/cell_probe/p1/telemetry"
    assert json.loads(payload.decode("utf-8")) == {"rsrp": -88}
    assert qos == 1
    assert pid == 7


def test_mqtt_device_identity_and_custom_subscription(monkeypatch, tmp_path):
    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def start_background(self, topics):
            self.topics = topics

    monkeypatch.setattr(app, "MQTTLiteClient", FakeClient)
    httpd, ctx = create_server(host="127.0.0.1", port=0, db_path=str(tmp_path / "mqtt.db"), mqtt_topic="#")
    try:
        assert ctx.mqtt_client.topics == ["#"]
        send = lambda topic, payload: ctx.mqtt_client.on_message(topic, json.dumps(payload).encode())
        topic = "uniknect/cell_probe/probe_a/telemetry"
        send(topic, {"dev": "probe_a", "seq": 1})
        for invalid in ({"dev": "probe_b"}, {}, {"dev": 123}, {"dev": " probe_a "}, []):
            send(topic, invalid)
        for dev in ("", " probe_a", "probe_a ", "x" * 65):
            send(f"uniknect/cell_probe/{dev}/telemetry", {"dev": dev})
        # 自定义订阅仍接受其他格式，同时标准主题无论订阅设置如何都要校验。
        send("custom/site/telemetry", {"dev": "custom_probe", "seq": 2})
        rows = ctx.store.query_recent()
        assert {(row["dev"], row["seq"]) for row in rows} == {("probe_a", 1), ("custom_probe", 2)}
    finally:
        httpd.server_close()
        ctx.store.close()


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for browser JavaScript tests")
@pytest.mark.parametrize("page", ["index.html", "mobile_standalone.html"])
def test_browser_mqtt_device_identity(page):
    with open(os.path.join(ROOT, "web", page), encoding="utf-8") as f:
        source = f.read()
    match = re.search(r"function isValidProbeMqttIdentity\(topic, payload\) \{.*?\n    \}", source, re.S)
    assert match is not None
    assert 'if (!isValidProbeMqttIdentity(topic, p)) return;' in source
    script = match.group() + """
const assert = require('assert');
for (const kind of ['telemetry', 'status']) {
  const topic = `uniknect/cell_probe/probe_a/${kind}`;
  assert(isValidProbeMqttIdentity(topic, {dev: 'probe_a'}));
  for (const payload of [{dev: 'probe_b'}, {}, {dev: 123}, null, []]) {
    assert(!isValidProbeMqttIdentity(topic, payload));
  }
  for (const dev of ['', ' probe_a', 'probe_a ', 'x'.repeat(65)]) {
    assert(!isValidProbeMqttIdentity(`uniknect/cell_probe/${dev}/${kind}`, {dev}));
  }
}
assert(!isValidProbeMqttIdentity('custom/site/probe_a/telemetry', {dev: 'probe_a'}));
"""
    subprocess.run(["node", "-e", script], check=True)


def test_probe_store_alerts_filtering_and_grid():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = os.path.join(tmp, "test.db")
        store = ProbeStore(db_path, rsrp_alert_dbm=-105, alert_consecutive_n=3)
        try:
            # 1) 室内无 FIX 点
            store.ingest_point({"dev": "p1", "seq": 1, "ts": 1796439600, "fix": "NONE", "rsrp": -95})
            # 2) 连续 3 个弱信号点触发 1 条告警，随后恢复
            store.ingest_point({"dev": "p1", "seq": 2, "ts": 1796439605, "fix": "3D", "lat": 31.1700, "lon": 121.4000, "spd": 20.0, "hdop": 1.1, "rsrp": -108})
            store.ingest_point({"dev": "p1", "seq": 3, "ts": 1796439610, "fix": "3D", "lat": 31.1701, "lon": 121.4001, "spd": 22.0, "hdop": 1.2, "rsrp": -110})
            store.ingest_point({"dev": "p1", "seq": 4, "ts": 1796439615, "fix": "3D", "lat": 31.1702, "lon": 121.4002, "spd": 18.0, "hdop": 1.0, "rsrp": -112, "backfill": True})
            # 3) 停留重复点 + 高 HDOP 漂移点
            store.ingest_point({"dev": "p1", "seq": 5, "ts": 1796439620, "fix": "3D", "lat": 31.170201, "lon": 121.400201, "spd": 0.3, "hdop": 1.0, "rsrp": -82})
            store.ingest_point({"dev": "p1", "seq": 6, "ts": 1796439625, "fix": "2D", "lat": 31.1800, "lon": 121.4100, "spd": 5.0, "hdop": 12.5, "rsrp": -85})

            alerts = store.query_alerts()
            assert len(alerts) == 1
            assert alerts[0]["streak"] == 3
            assert alerts[0]["rsrp"] == -112

            # only_fix=True & max_hdop=6.0 应过滤掉 seq=1(NONE) 和 seq=6(HDOP=12.5)
            pts_clean = store.query_points(only_fix=True, max_hdop=6.0, filter_dwell=False)
            assert [p["seq"] for p in pts_clean] == [2, 3, 4, 5]

            # filter_dwell=True 应再过滤掉 seq=5 停留点
            pts_nodwell = store.query_points(only_fix=True, max_hdop=6.0, filter_dwell=True)
            assert [p["seq"] for p in pts_nodwell] == [2, 3, 4]

            # 网格聚合
            cells = compute_grid(pts_nodwell, cell_size_m=200.0, coord="wgs84")
            assert len(cells) >= 1
            assert cells[0]["count"] == 3
            assert cells[0]["backfill_count"] == 1
            assert cells[0]["avg_rsrp"] == -110.0

            # CSV 与 GeoJSON 导出
            csv_txt = export_csv(pts_nodwell)
            assert "rsrp" in csv_txt and "-112" in csv_txt
            gj = export_geojson(pts_nodwell)
            assert gj["type"] == "FeatureCollection"
            assert len(gj["features"]) == 3
        finally:
            store.close()


def test_http_server_end_to_end_simulation():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = os.path.join(tmp, "e2e.db")
        httpd, ctx = create_server(host="127.0.0.1", port=0, db_path=db_path, enable_mqtt=False)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        try:
            base = f"http://127.0.0.1:{port}"
            req = urllib.request.Request(
                base + "/api/simulate",
                data=json.dumps({"dev": "e2e_probe"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                sim_res = json.loads(resp.read().decode("utf-8"))
                assert sim_res["ok"] is True
                assert sim_res["inserted"] == len(build_simulated_route("e2e_probe"))

            with urllib.request.urlopen(base + "/api/health", timeout=5) as resp:
                health = json.loads(resp.read().decode("utf-8"))
                assert health["stats"]["total_points"] == 39
                assert health["stats"]["backfill_points"] == 8
                assert health["stats"]["alert_count"] >= 1

            with urllib.request.urlopen(base + "/api/grid?cell_m=100&filter_dwell=1", timeout=5) as resp:
                grid = json.loads(resp.read().decode("utf-8"))
                assert grid["count"] > 0

            with urllib.request.urlopen(base + "/", timeout=5) as resp:
                html = resp.read().decode("utf-8")
                assert "基站信号巡检探针" in html
        finally:
            httpd.shutdown()
            httpd.server_close()
            ctx.store.close()


def test_mqtt_lite_real_tcp_broker_roundtrip():
    """在本地环回 TCP 启动极简 MQTT Broker，验证 MQTTLiteClient 订阅 + 发布 + 后端入库全链路。"""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    broker_port = srv.getsockname()[1]
    clients = []
    stop_flag = threading.Event()

    def handle_conn(conn):
        def read_n(n):
            buf = b""
            while len(buf) < n:
                chunk = conn.recv(n - len(buf))
                if not chunk:
                    return b""
                buf += chunk
            return buf

        try:
            while not stop_flag.is_set():
                hdr = read_n(1)
                if not hdr:
                    break
                rem_len = mqtt_lite._decode_remaining_length(read_n)
                body = read_n(rem_len) if rem_len > 0 else b""
                ptype = hdr[0] >> 4
                if ptype == 1:  # CONNECT -> CONNACK
                    conn.sendall(b"\x20\x02\x00\x00")
                elif ptype == 8:  # SUBSCRIBE -> SUBACK
                    pid = body[:2]
                    conn.sendall(b"\x90\x03" + pid + b"\x00")
                elif ptype == 3:  # PUBLISH -> forward to all subscribers
                    pkt = bytes([hdr[0]]) + mqtt_lite._encode_remaining_length(len(body)) + body
                    for c in list(clients):
                        try:
                            c.sendall(pkt)
                        except Exception:
                            pass
                elif ptype == 12:  # PINGREQ -> PINGRESP
                    conn.sendall(b"\xd0\x00")
        except Exception:
            pass

    def accept_loop():
        srv.settimeout(0.2)
        while not stop_flag.is_set():
            try:
                c, _ = srv.accept()
                clients.append(c)
                threading.Thread(target=handle_conn, args=(c,), daemon=True).start()
            except socket.timeout:
                continue
            except Exception:
                break

    threading.Thread(target=accept_loop, daemon=True).start()

    with tempfile.TemporaryDirectory() as tmp:
        db_path = os.path.join(tmp, "mqtt_rt.db")
        httpd, ctx = create_server(
            host="127.0.0.1",
            port=0,
            db_path=db_path,
            mqtt_broker="127.0.0.1",
            mqtt_port=broker_port,
            enable_mqtt=True,
        )
        http_port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        pub = mqtt_lite.MQTTLiteClient("test_pub", "127.0.0.1", broker_port)
        try:
            for _ in range(30):
                if ctx.mqtt_client.connected:
                    break
                time.sleep(0.05)
            assert ctx.mqtt_client.connected is True

            pub.connect(timeout=3.0)
            payload = {
                "dev": "probe_rt",
                "seq": 1,
                "ts": 1796439600,
                "ts_ok": True,
                "fix": "3D",
                "lat": 31.1705,
                "lon": 121.4012,
                "rsrp": -86,
                "sinr_raw": 74,
                "backfill": False,
            }
            pub.publish("uniknect/cell_probe/probe_rt/telemetry", json.dumps(payload))

            got = 0
            for _ in range(30):
                with urllib.request.urlopen(f"http://127.0.0.1:{http_port}/api/points?dev=probe_rt", timeout=3) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    got = data["count"]
                    if got >= 1:
                        assert data["points"][0]["rsrp"] == -86
                        assert data["points"][0]["sinr"] == 13.5
                        break
                time.sleep(0.05)
            assert got == 1
        finally:
            pub.stop()
            stop_flag.set()
            for c in clients:
                try:
                    c.close()
                except Exception:
                    pass
            srv.close()
            if ctx.mqtt_client:
                ctx.mqtt_client.stop()
            httpd.shutdown()
            httpd.server_close()
            ctx.store.close()


def test_qeng_servingcell_parser_and_dominant_cell():
    line = '2026-12-05 10:48:29 [DEBUG]  [at_utils.c] [at_print_raw_cmd():51][1752] recvline: +QENG: "servingcell","NOCONN","LTE","TDD",460,00,95574D,4,38400,39,5,5,2638,-88,-6,-63,74,31..'
    parsed = parse_qeng_servingcell(line)
    assert parsed is not None
    assert parsed["cell_id"] == "95574D"
    assert parsed["pci"] == 4
    assert parsed["earfcn"] == 38400
    assert parsed["band"] == 39
    assert parsed["rsrp"] == -88
    assert parsed["rsrq"] == -6
    assert parsed["rssi"] == -63
    assert parsed["sinr_raw"] == 74

    cells = compute_grid(
        [
            {"lat": 31.170, "lon": 121.400, "rsrp": -88, "sinr": 13.5, "csq": 18, "cell_id": "95574D"},
            {"lat": 31.1701, "lon": 121.4001, "rsrp": -90, "sinr": 12.0, "csq": 17, "cell_id": "95574D"},
        ],
        cell_size_m=100.0,
    )
    assert len(cells) == 1
    assert cells[0]["dominant_cell_id"] == "95574D"


def test_real_city_hdop_anchoring_and_dev_clear():
    """验证高 HDOP(12.4) 室内/窗边真实定位保留、仿真起点自动锚定实机城市、按设备清理与 /api/health pid 字段。"""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = os.path.join(tmp, "city_test.db")
        httpd, ctx = create_server(host="127.0.0.1", port=0, db_path=db_path, enable_mqtt=False)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{port}"
            real_pt = {
                "dev": "probe_01",
                "seq": 47,
                "ts": 1796652286,
                "ts_ok": True,
                "lat": 22.54310,
                "lon": 114.05790,
                "hdop": 12.4,
                "sat": 5,
                "fix": "3D",
                "rsrp": -91,
                "sinr_raw": 74,
            }
            req = urllib.request.Request(
                base + "/api/ingest",
                data=json.dumps(real_pt).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=5).read()

            # 默认不限 HDOP，应保留 hdop=27.7 等窗边真实定位点；显式指定 max_hdop=6 时滤掉
            real_pt_high = dict(real_pt, seq=98, lat=22.54325, lon=114.05795, hdop=27.7)
            req2 = urllib.request.Request(
                base + "/api/ingest",
                data=json.dumps(real_pt_high).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req2, timeout=5).read()

            pts_default = json.loads(urllib.request.urlopen(base + "/api/points?dev=probe_01", timeout=5).read().decode())
            assert pts_default["count"] == 2
            assert abs(pts_default["points"][0]["lat"] - 22.54310) < 1e-4

            # 严格 max_hdop=6 时滤掉，max_hdop=20 时保留 1 条，max_hdop=0 时放行全部
            pts_strict = json.loads(urllib.request.urlopen(base + "/api/points?dev=probe_01&max_hdop=6", timeout=5).read().decode())
            assert pts_strict["count"] == 0
            pts_mid = json.loads(urllib.request.urlopen(base + "/api/points?dev=probe_01&max_hdop=20", timeout=5).read().decode())
            assert pts_mid["count"] == 1
            pts_unlim = json.loads(urllib.request.urlopen(base + "/api/points?dev=probe_01&max_hdop=0", timeout=5).read().decode())
            assert pts_unlim["count"] == 2

            # /api/health 返回 pid 与 real_latest
            health = json.loads(urllib.request.urlopen(base + "/api/health", timeout=5).read().decode())
            assert health["pid"] == os.getpid()
            assert health["stats"]["real_latest"]["dev"] == "probe_01"

            # /api/simulate 未显式传坐标时，应自动锚定到实机所在城市（深圳示例坐标 ~22.54, 114.06），而非默认上海
            sim_req = urllib.request.Request(
                base + "/api/simulate",
                data=json.dumps({"dev": "sim_probe_01"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            sim_res = json.loads(urllib.request.urlopen(sim_req, timeout=5).read().decode())
            assert abs(sim_res["origin"]["lat"] - 22.54310) < 0.05
            assert abs(sim_res["origin"]["lon"] - 114.05790) < 0.05

            # 按设备清理 sim_probe_01 时，必须保留 probe_01 的 2 条真实记录
            clr_req = urllib.request.Request(
                base + "/api/clear",
                data=json.dumps({"dev": "sim_probe_01"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(clr_req, timeout=5).read()
            after = json.loads(urllib.request.urlopen(base + "/api/points", timeout=5).read().decode())
            assert after["count"] == 2
            assert all(p["dev"] == "probe_01" for p in after["points"])
        finally:
            httpd.shutdown()
            httpd.server_close()
            ctx.store.close()


def test_security_vendor_subnets_recent_and_serial_json_extractor():
    """验证本地 /vendor 静态托管防目录穿越、异常参数 400、NaN 坐标过滤、/api/recent、全子网地址枚举与串口 JSON 提取。"""
    import urllib.error

    sys.path.insert(0, os.path.join(ROOT, "tools"))
    from serial_bridge import extract_json_object

    # 1. 串口带 ANSI 颜色码与尾随脏日志时仍能精确提取 JSON
    dirty = '\x1b[0;37m{"seq": 12, "rsrp": -91, "fix": "NONE"}\x1b[0m trailing debug'
    rec = extract_json_object(dirty)
    assert rec == {"seq": 12, "rsrp": -91, "fix": "NONE"}
    assert extract_json_object('{"seq": 12, "rsrp": ') is None

    with tempfile.TemporaryDirectory() as tmp:
        db_path = os.path.join(tmp, "sec_test.db")
        httpd, ctx = create_server(host="0.0.0.0", port=0, db_path=db_path, enable_mqtt=False)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{port}"

            # 2. 本地静态库 /vendor/leaflet.min.js 可直接访问，路径穿越被拒
            with urllib.request.urlopen(base + "/vendor/leaflet.min.js", timeout=5) as r:
                assert r.status == 200
                assert len(r.read()) > 100000
            for bad_path in ("/vendor/../index.html", "/vendor/../../etc/passwd", "/vendor/not_exist.js"):
                try:
                    urllib.request.urlopen(base + bad_path, timeout=5)
                    assert False, f"Should reject {bad_path}"
                except urllib.error.HTTPError as e:
                    assert e.code in (400, 404)

            # 3. 畸形查询参数与非法 JSON 返回 400 而非 500
            try:
                urllib.request.urlopen(base + "/api/points?limit=notanint", timeout=5)
                assert False
            except urllib.error.HTTPError as e:
                assert e.code == 400

            bad_req = urllib.request.Request(
                base + "/api/simulate",
                data=b"{bad json",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                urllib.request.urlopen(bad_req, timeout=5)
                assert False
            except urllib.error.HTTPError as e:
                assert e.code == 400

            # 4. 越界/NaN 经纬度被安全清洗为 NONE，同时 /api/recent 保留室内无 FIX 射频采样
            weird_pt = {
                "dev": "<script>alert(1)</script>",
                "seq": 1,
                "lat": 999.0,
                "lon": -999.0,
                "fix": "3D",
                "rsrp": -92,
                "sinr_raw": 74,
            }
            req = urllib.request.Request(
                base + "/api/ingest",
                data=json.dumps(weird_pt).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            res = json.loads(urllib.request.urlopen(req, timeout=5).read().decode())
            assert res["point"]["lat"] is None
            assert res["point"]["fix"] == "NONE"

            recent = json.loads(urllib.request.urlopen(base + "/api/recent?limit=10", timeout=5).read().decode())
            assert recent["count"] == 1
            assert recent["samples"][0]["rsrp"] == -92

            # 5. /api/health 返回所有本地活跃子网访问地址（至少包含 127.0.0.1）
            health = json.loads(urllib.request.urlopen(base + "/api/health", timeout=5).read().decode())
            urls = health["access_urls"]
            assert any(u["ip"] == "127.0.0.1" and u["url"] == f"http://127.0.0.1:{port}" for u in urls)

            # 6. 手机单文件脱机版 /mobile_standalone.html 可直接下载且已内联 Leaflet 与 MQTT.js
            with urllib.request.urlopen(base + "/mobile_standalone.html", timeout=5) as r:
                assert r.status == 200
                body = r.read().decode("utf-8")
                assert len(body) > 400000
                assert "computeGridClient" in body
                assert "/vendor/leaflet.min.js" not in body
        finally:
            httpd.shutdown()
            httpd.server_close()
            ctx.store.close()


def test_board_trip_log_streaming_and_rotation():
    """验证板载独立行程记录器 TripLog 的追加、分片流式读取与超限轮转。"""
    from storage import TripLog

    backend = _MemFileBackend(has_sd=False)
    trip = TripLog(backend=backend, use_sd=False, ufs_limit=4096)
    for i in range(1, 8):
        trip.append({"dev": "probe_01", "seq": i, "rsrp": -88 - i, "lat": 22.543 + i * 0.0001, "lon": 114.058})
    assert trip.size_bytes() > 0

    b1, off1, total = trip.read_chunk_items(offset=0, max_items=3)
    assert [x["seq"] for x in b1] == [1, 2, 3]
    b2, off2, _ = trip.read_chunk_items(offset=off1, max_items=10)
    assert [x["seq"] for x in b2] == [4, 5, 6, 7]
    assert off2 == total

    trip.clear()
    assert trip.size_bytes() == 0


def test_write_api_access_control_and_headers():
    """写接口默认只认本机直连；带反代头的请求必须带令牌；跨站 Origin 被拒；响应带安全头且无 CORS。"""
    import urllib.error

    token = "t0ken-for-tests-0123456789"

    def call(base, path, method="GET", headers=None, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(base + path, data=data, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, dict(r.headers), json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), json.loads(e.read().decode() or "{}")

    with tempfile.TemporaryDirectory() as tmp:
        httpd, ctx = create_server(host="127.0.0.1", port=0, db_path=os.path.join(tmp, "sec.db"), enable_mqtt=False, admin_token=token)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"
        try:
            # 配置令牌后本机直连也必须携带令牌
            st, _, _ = call(base, "/api/clear", "POST", {"Content-Type": "application/json"}, {})
            assert st == 401
            st, hdr, _ = call(base, "/api/clear", "POST", {"Content-Type": "application/json", "X-Admin-Token": token}, {})
            assert st == 200
            for name in ("X-Content-Type-Options", "X-Frame-Options", "Content-Security-Policy", "Referrer-Policy"):
                assert name in hdr, name
            assert "Access-Control-Allow-Origin" not in hdr

            # 经反代（带 X-Forwarded-For）且没有令牌: 401
            proxied = {"Content-Type": "application/json", "X-Forwarded-For": "203.0.113.9"}
            st, _, _ = call(base, "/api/clear", "POST", proxied, {})
            assert st == 401
            st, _, _ = call(base, "/api/simulate", "POST", dict(proxied, **{"X-Admin-Token": "wrong-token-wrong-token"}), {})
            assert st == 401
            # 带正确令牌: 放行
            st, _, _ = call(base, "/api/clear", "POST", dict(proxied, **{"X-Admin-Token": token}), {})
            assert st == 200
            st, _, _ = call(base, "/api/clear", "POST", dict(proxied, **{"Authorization": "Bearer " + token}), {})
            assert st == 200

            # 跨站 Origin 即使在本机也被拒
            st, _, _ = call(base, "/api/clear", "POST", {"Content-Type": "application/json", "Origin": "https://evil.example"}, {})
            assert st == 403

            # 健康接口也包含位置统计，必须鉴权
            st, _, _ = call(base, "/api/health", headers={"X-Forwarded-For": "203.0.113.9"})
            assert st == 401
            st, _, loc = call(base, "/api/health", headers={"X-Admin-Token": token})
            assert "pid" in loc and len(loc["access_urls"]) >= 1

            # 预检请求不开放跨域
            st, hdr, _ = call(base, "/api/clear", "OPTIONS", {"Origin": "https://evil.example"})
            assert st == 405 and "Access-Control-Allow-Origin" not in hdr
        finally:
            httpd.shutdown()
            httpd.server_close()
            ctx.store.close()

    # 未配置令牌时，反代来的写请求一律 403
    with tempfile.TemporaryDirectory() as tmp:
        httpd, ctx = create_server(host="127.0.0.1", port=0, db_path=os.path.join(tmp, "sec2.db"), enable_mqtt=False)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            st, _, _ = call(f"http://127.0.0.1:{port}", "/api/clear", "POST", {"Content-Type": "application/json", "X-Real-IP": "203.0.113.9"}, {})
            assert st == 403
        finally:
            httpd.shutdown()
            httpd.server_close()
            ctx.store.close()


def test_http_date_parser_and_ufs_exact_lookup_and_cold_boot_order():
    from storage import _QuectelFileBackend, TripLog

    # 1. RFC 7231 HTTP Date 头解析（用于冷上电后 RTC 校时，避免 MQTTS 报证书在未来生效）
    assert geo.parse_http_date("Mon, 14 Dec 2026 08:45:22 GMT") == (2026, 12, 14, 8, 45, 22)
    assert geo.parse_http_date("14 Dec 2026 00:00:05 GMT") == (2026, 12, 14, 0, 0, 5)
    assert geo.parse_http_date("Thu, 01 Jan 2015 00:00:00 GMT") is None
    assert geo.parse_http_date("invalid") is None

    # 2. 复现 EC200U File.listdir('*') 超过 7 个文件时截断：精确路径查询必须仍能读到真实大小
    class _FakeInfo:
        def __init__(self, n, s):
            self._n = n
            self._s = s

        def name(self):
            return self._n

        def size(self):
            return self._s

    class _TruncatedQuectelFile:
        def __init__(self):
            self.files = {"UFS:f%d" % i: 100 for i in range(10)}
            self.files["UFS:trip_log.jsonl"] = 252529
            self.free = 4096

        def listdir(self, pat):
            if pat == "*":
                # 模拟固件只返回前 7 项，故意漏掉后面的 trip_log.jsonl
                return [_FakeInfo(k, v) for k, v in list(self.files.items())[:7]]
            key = pat if pat.startswith("UFS:") else "UFS:" + pat
            if key in self.files:
                return [_FakeInfo(key, self.files[key])]
            raise OSError("get file list failed")

        def statvfs(self, vol):
            return (1546508, self.free)

    fake_cls = _TruncatedQuectelFile()
    backend = _QuectelFileBackend(fake_cls)
    assert backend.exists("trip_log.jsonl") is True
    assert backend.file_size("trip_log.jsonl") == 252529
    assert backend.exists("nonexistent.jsonl") is False
    assert backend.free_bytes(False) == 4096

    # 3. 确认 UFS 剩余空间不足时 TripLog 会先轮转清理再写入，避免 can not open or create file
    mem = _MemFileBackend(has_sd=False)
    mem.free_bytes = lambda use_sd=False: 4096
    trip = TripLog(backend=mem, use_sd=False, ufs_limit=262144)
    trip.append({"seq": 1, "rsrp": -90})
    assert trip.size_bytes() > 0
    # 再次写入时因剩余空间 < 16 KB，会先清旧文件再写入单条，大小保持单行而非无限增长
    trip.append({"seq": 2, "rsrp": -88})
    items, _, _ = trip.read_chunk_items(0, 10)
    assert [x["seq"] for x in items] == [2]

    # 4. 确认 cell_probe.py 冷启动顺序：先初始化 LCD(ProbeSensors)，再 net.init() 与 HTTP 校时，最后初始化存储
    cp_src = open(os.path.join(ROOT, "micropython", "cell_probe", "cell_probe.py"), encoding="utf-8").read()
    init_body = cp_src.split("def __init__(self):", 1)[1].split("def _ensure_storage", 1)[0]
    assert "ProbeSensors(" in init_body
    assert "ProbeStorage(" not in init_body
    assert "_sync_rtc_via_http" in cp_src
