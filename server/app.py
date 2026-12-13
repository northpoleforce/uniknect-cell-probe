# app.py - 基站信号巡检探针后端服务（MQTT 订阅 + SQLite + 网格聚合 + Web 看板托管 + 全子网发现）

import argparse
import errno
import json
import math
import os
import re
import socket
import subprocess
import sys
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import security
from mqtt_lite import MQTTLiteClient
from probe_engine import ProbeStore, compute_grid, export_csv, export_geojson
from simulate_drive import build_simulated_route

WEB_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "web"))
VENDOR_DIR = os.path.join(WEB_DIR, "vendor")
DEFAULT_DB = os.path.abspath(os.path.join(os.path.dirname(__file__), "probe_data.db"))
MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB 请求体上限，防止恶意大包 OOM
MAX_INGEST_BATCH = 500             # 单次批量写入条数上限
REQUEST_TIMEOUT_S = 20             # 单个连接读写超时，抵御慢速连接占满线程

STATIC_MIME = {
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def get_local_access_urls(host, port, public_host=None, https_url=None):
    """
    枚举宿主机所有本地活跃 IPv4 子网接口并生成可访问地址列表；
    若指定 https_url / public_host（云服务器公网 HTTPS 域名或 IP），在首位列出公网访问地址。
    """
    port = int(port)
    results = []
    seen_urls = set()
    if https_url:
        u = https_url.rstrip("/")
        seen_urls.add(u)
        results.append({"iface": "https:443", "cidr": "TLS 1.3", "ip": public_host or u, "url": u})
    if public_host:
        for url, label in [
            (f"http://{public_host}", "public:80"),
        ]:
            if url not in seen_urls:
                seen_urls.add(url)
                results.append({"iface": label, "cidr": f"{public_host}/32", "ip": public_host, "url": url})

    if host and host not in ("0.0.0.0", "::", "*"):
        url = f"http://{host}:{port}"
        if url not in seen_urls:
            results.append({"iface": "bound", "cidr": f"{host}/32", "ip": host, "url": url})
        return results

    seen_ips = set()
    try:
        out = subprocess.check_output(["ip", "-4", "-o", "addr", "show"], text=True, timeout=3.0)
        for line in out.splitlines():
            m = re.match(r"^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)", line.strip())
            if not m:
                continue
            iface, ip, prefix = m.group(1), m.group(2), m.group(3)
            if ip in seen_ips:
                continue
            seen_ips.add(ip)
            results.append(
                {
                    "iface": iface,
                    "cidr": f"{ip}/{prefix}",
                    "ip": ip,
                    "url": f"http://{ip}:{port}",
                }
            )
    except Exception:
        pass

    if "127.0.0.1" not in seen_ips:
        results.insert(
            0,
            {"iface": "lo", "cidr": "127.0.0.1/8", "ip": "127.0.0.1", "url": f"http://127.0.0.1:{port}"},
        )
        seen_ips.add("127.0.0.1")

    if len(results) <= 1:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            lan_ip = s.getsockname()[0]
            s.close()
            if lan_ip and lan_ip not in seen_ips:
                results.append(
                    {"iface": "lan", "cidr": f"{lan_ip}/24", "ip": lan_ip, "url": f"http://{lan_ip}:{port}"}
                )
        except Exception:
            pass

    return results


class ProbeServerContext:
    def __init__(self, store, mqtt_client=None, mqtt_topic="uniknect/cell_probe/+/telemetry", host="0.0.0.0", port=8088, public_host=None, https_url=None, admin_token=None, public_origin=None, public_readonly=False, public_offset=(0.0, 0.0)):
        self.store = store
        self.mqtt_client = mqtt_client
        self.mqtt_topic = mqtt_topic
        self.mqtt_status = "disabled"
        self.last_mqtt_error = ""
        self.host = host
        self.port = port
        self.public_host = public_host
        self.https_url = https_url
        self.admin_token = admin_token
        self.public_origin = public_origin
        self.public_readonly = bool(public_readonly)
        self.public_offset = (float(public_offset[0]), float(public_offset[1]))


def make_handler(ctx):
    class Handler(BaseHTTPRequestHandler):
        timeout = REQUEST_TIMEOUT_S
        server_version = "UniKnectProbe"
        sys_version = ""

        def log_message(self, fmt, *args):
            # 保持控制台输出清爽，仅打印 API 异常
            pass

        def _safe_write(self, data):
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _send_json(self, obj, status=HTTPStatus.OK):
            body = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            security.apply_security_headers(self)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self._safe_write(body)

        def _send_bytes(self, data, content_type, status=HTTPStatus.OK, filename=None, cache_control=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            security.apply_security_headers(self)
            if cache_control:
                self.send_header("Cache-Control", cache_control)
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self._safe_write(data)

        def _read_json_body(self):
            raw_len = self.headers.get("Content-Length", "0") or "0"
            try:
                length = int(raw_len)
            except ValueError as e:
                raise ValueError("Invalid Content-Length header") from e
            if length < 0 or length > MAX_BODY_BYTES:
                raise ValueError(f"Payload too large (max {MAX_BODY_BYTES} bytes)")
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def _parse_filter_params(self, qs):
            def _b(key, default):
                val = qs.get(key, [None])[0]
                if val is None:
                    return default
                return val.lower() in ("1", "true", "yes", "on")

            def _f(key, default, min_v=None, max_v=None):
                val = qs.get(key, [None])[0]
                if val in (None, ""):
                    return default
                num = float(val)
                if not math.isfinite(num):
                    raise ValueError(f"Invalid float parameter: {key}")
                if min_v is not None and num < min_v:
                    num = min_v
                if max_v is not None and num > max_v:
                    num = max_v
                return num

            def _i(key, default, min_v=None, max_v=None):
                val = qs.get(key, [None])[0]
                if val in (None, ""):
                    return default
                num = int(val)
                if min_v is not None and num < min_v:
                    num = min_v
                if max_v is not None and num > max_v:
                    num = max_v
                return num

            return {
                "dev": qs.get("dev", [None])[0] or None,
                "since_ts": _i("since", None),
                "until_ts": _i("until", None),
                "only_fix": _b("only_fix", True),
                "max_hdop": _f("max_hdop", None, min_v=0.0, max_v=999.0),
                "filter_dwell": _b("filter_dwell", False),
                "limit": _i("limit", 5000, min_v=1, max_v=10000),
            }

        def _serve_vendor(self, path):
            rel = path[len("/vendor/"):]
            if not rel or "/" in rel or "\\" in rel or rel.startswith("."):
                self._send_json({"error": "Invalid asset path"}, HTTPStatus.BAD_REQUEST)
                return
            full = os.path.abspath(os.path.join(VENDOR_DIR, rel))
            if os.path.commonpath([VENDOR_DIR, full]) != VENDOR_DIR or not os.path.isfile(full):
                self._send_json({"error": "Asset not found"}, HTTPStatus.NOT_FOUND)
                return
            ext = os.path.splitext(full)[1].lower()
            ctype = STATIC_MIME.get(ext, "application/octet-stream")
            with open(full, "rb") as f:
                self._send_bytes(f.read(), ctype, cache_control="public, max-age=86400")

        def do_OPTIONS(self):
            # 不开放跨域：浏览器预检请求一律得到 405，只有同源页面能调用接口
            self.send_response(HTTPStatus.METHOD_NOT_ALLOWED)
            self.send_header("Allow", "GET, POST")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _require_access(self, write=False, path=""):
            ok, status, msg = security.check_access(
                self,
                ctx.admin_token,
                ctx.public_origin,
                write=write,
                public_readonly=ctx.public_readonly,
                path=path,
            )
            if not ok:
                self._send_json({"error": msg}, status)
            return ok

        def _is_public_visitor(self):
            return bool(ctx.public_readonly and ctx.admin_token and not security.has_valid_token(self, ctx.admin_token))

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                index_path = os.path.join(WEB_DIR, "index.html")
                if not os.path.isfile(index_path):
                    self._send_json({"error": "web/index.html not found"}, HTTPStatus.NOT_FOUND)
                    return
                with open(index_path, "rb") as f:
                    self._send_bytes(f.read(), "text/html; charset=utf-8", cache_control="no-cache")
                return

            if path in ("/mobile", "/mobile_standalone.html"):
                standalone_path = os.path.join(WEB_DIR, "mobile_standalone.html")
                if not os.path.isfile(standalone_path):
                    self._send_json({"error": "web/mobile_standalone.html not built yet"}, HTTPStatus.NOT_FOUND)
                    return
                with open(standalone_path, "rb") as f:
                    self._send_bytes(f.read(), "text/html; charset=utf-8", cache_control="no-cache")
                return

            if path.startswith("/vendor/"):
                self._serve_vendor(path)
                return

            if path == "/favicon.ico":
                self.send_response(HTTPStatus.NO_CONTENT)
                self.end_headers()
                return

            if path.startswith("/api/") and not self._require_access(write=False, path=path):
                return

            public_visitor = self._is_public_visitor()
            off_lat, off_lon = ctx.public_offset

            try:
                if path == "/api/health":
                    dev = qs.get("dev", [None])[0] or None
                    stats = ctx.store.get_stats(dev=dev)
                    if public_visitor:
                        stats = security.mask_stats_for_public(stats, off_lat, off_lon)
                    payload = {
                        "ok": True,
                        "server_ts": int(time.time()),
                        "mqtt_connected": bool(ctx.mqtt_client and ctx.mqtt_client.connected),
                        "mqtt_topic": "" if public_visitor else ctx.mqtt_topic,
                        "access_urls": [],
                        "stats": stats,
                        "public_readonly": ctx.public_readonly,
                        "public_masked": bool(public_visitor and (off_lat or off_lon)),
                        "is_admin": not public_visitor,
                    }
                    # 网卡地址、进程号、MQTT 内部状态只对本机或持令牌者开放
                    if security.can_see_internal_info(self, ctx.admin_token):
                        payload["pid"] = os.getpid()
                        payload["mqtt_status"] = ctx.mqtt_status
                        payload["access_urls"] = get_local_access_urls(
                            ctx.host, ctx.port, public_host=ctx.public_host, https_url=ctx.https_url
                        )
                    self._send_json(payload)
                    return

                if path == "/api/stats":
                    dev = qs.get("dev", [None])[0] or None
                    stats = ctx.store.get_stats(dev=dev)
                    if public_visitor:
                        stats = security.mask_stats_for_public(stats, off_lat, off_lon)
                    self._send_json(stats)
                    return

                if path == "/api/recent":
                    dev = qs.get("dev", [None])[0] or None
                    limit = max(1, min(200, int(qs.get("limit", ["30"])[0])))
                    items = ctx.store.query_recent(dev=dev, limit=limit)
                    if public_visitor:
                        items = [security.mask_point_for_public(p, off_lat, off_lon) for p in items]
                    self._send_json({"count": len(items), "samples": items})
                    return

                if path == "/api/points":
                    fp = self._parse_filter_params(qs)
                    pts = ctx.store.query_points(**fp)
                    if public_visitor:
                        pts = [security.mask_point_for_public(p, off_lat, off_lon) for p in pts]
                    self._send_json({"count": len(pts), "points": pts})
                    return

                if path == "/api/grid":
                    fp = self._parse_filter_params(qs)
                    cell_m = max(5.0, min(5000.0, float(qs.get("cell_m", ["80"])[0])))
                    coord = qs.get("coord", ["wgs84"])[0]
                    if coord not in ("wgs84", "gcj02"):
                        coord = "wgs84"
                    pts = ctx.store.query_points(**fp)
                    if public_visitor:
                        pts = [security.mask_point_for_public(p, off_lat, off_lon) for p in pts]
                    cells = compute_grid(pts, cell_size_m=cell_m, coord=coord)
                    self._send_json({"count": len(cells), "cell_m": cell_m, "coord": coord, "cells": cells})
                    return

                if path == "/api/alerts":
                    dev = qs.get("dev", [None])[0] or None
                    limit = max(1, min(500, int(qs.get("limit", ["100"])[0])))
                    alerts = ctx.store.query_alerts(dev=dev, limit=limit)
                    if public_visitor:
                        alerts = [security.mask_alert_for_public(a, off_lat, off_lon) for a in alerts]
                    self._send_json({"count": len(alerts), "alerts": alerts})
                    return

                if path == "/api/export.csv":
                    fp = self._parse_filter_params(qs)
                    pts = ctx.store.query_points(**fp)
                    csv_data = export_csv(pts).encode("utf-8-sig")
                    self._send_bytes(csv_data, "text/csv; charset=utf-8", filename="cell_probe_drive_test.csv", cache_control="no-store")
                    return

                if path == "/api/export.geojson":
                    fp = self._parse_filter_params(qs)
                    coord = qs.get("coord", ["wgs84"])[0]
                    if coord not in ("wgs84", "gcj02"):
                        coord = "wgs84"
                    pts = ctx.store.query_points(**fp)
                    gj = json.dumps(export_geojson(pts, coord=coord), ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
                    self._send_bytes(gj, "application/geo+json; charset=utf-8", filename="cell_probe_drive_test.geojson", cache_control="no-store")
                    return
            except ValueError as e:
                self._send_json({"error": f"Invalid parameter: {e}"}, HTTPStatus.BAD_REQUEST)
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self):
            parsed = urlparse(self.path)
            path = parsed.path

            if path in ("/api/ingest", "/api/simulate", "/api/clear") and not self._require_access(write=True, path=path):
                return

            if path == "/api/ingest":
                try:
                    body = self._read_json_body()
                except Exception as e:
                    self._send_json({"error": f"Invalid JSON: {e}"}, HTTPStatus.BAD_REQUEST)
                    return
                try:
                    if isinstance(body, list):
                        if len(body) > MAX_INGEST_BATCH:
                            self._send_json({"error": f"Batch too large (max {MAX_INGEST_BATCH})"}, HTTPStatus.BAD_REQUEST)
                            return
                        inserted = [ctx.store.ingest_point(item) for item in body]
                        self._send_json({"ok": True, "inserted": len(inserted)})
                    else:
                        row = ctx.store.ingest_point(body)
                        self._send_json({"ok": True, "point": row})
                except ValueError as e:
                    self._send_json({"error": str(e)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/simulate":
                try:
                    body = self._read_json_body()
                except Exception as e:
                    self._send_json({"error": f"Invalid JSON: {e}"}, HTTPStatus.BAD_REQUEST)
                    return
                if not isinstance(body, dict):
                    body = {}
                dev = str(body.get("dev") or "sim_probe_01").strip()[:64] or "sim_probe_01"
                start_lat = body.get("lat")
                start_lon = body.get("lon")
                try:
                    if start_lat is not None and start_lon is not None:
                        start_lat = float(start_lat)
                        start_lon = float(start_lon)
                        if not (math.isfinite(start_lat) and math.isfinite(start_lon) and -90 <= start_lat <= 90 and -180 <= start_lon <= 180):
                            raise ValueError("lat/lon out of range")
                    else:
                        real_loc = ctx.store.get_latest_real_location()
                        if real_loc:
                            start_lat = real_loc.get("lat")
                            start_lon = real_loc.get("lon")
                except (TypeError, ValueError) as e:
                    self._send_json({"error": f"Invalid coordinates: {e}"}, HTTPStatus.BAD_REQUEST)
                    return
                pts = build_simulated_route(device_id=dev, start_lat=start_lat, start_lon=start_lon)
                for p in pts:
                    ctx.store.ingest_point(p)
                self._send_json(
                    {
                        "ok": True,
                        "dev": dev,
                        "inserted": len(pts),
                        "origin": {"lat": pts[-1]["lat"], "lon": pts[-1]["lon"]},
                    }
                )
                return

            if path == "/api/clear":
                qs = parse_qs(parsed.query)
                try:
                    body = self._read_json_body()
                except Exception as e:
                    self._send_json({"error": f"Invalid JSON: {e}"}, HTTPStatus.BAD_REQUEST)
                    return
                if not isinstance(body, dict):
                    body = {}
                dev = body.get("dev") or qs.get("dev", [None])[0] or None
                ctx.store.clear_all(dev=dev)
                self._send_json({"ok": True, "cleared_dev": dev or "*"})
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    return Handler


def create_server(
    host="0.0.0.0",
    port=8088,
    db_path=DEFAULT_DB,
    mqtt_broker="broker.emqx.io",
    mqtt_port=1883,
    mqtt_topic="uniknect/cell_probe/+/telemetry",
    enable_mqtt=True,
    rsrp_alert_dbm=-105,
    alert_consecutive_n=3,
    public_host=None,
    https_url=None,
    admin_token=None,
    mqtt_user=None,
    mqtt_password=None,
    public_origin=None,
    public_readonly=False,
    public_offset=(0.0, 0.0),
):
    store = ProbeStore(db_path, rsrp_alert_dbm=rsrp_alert_dbm, alert_consecutive_n=alert_consecutive_n)
    ctx = ProbeServerContext(store=store, mqtt_topic=mqtt_topic, host=host, port=port, public_host=public_host, https_url=https_url, admin_token=admin_token, public_origin=public_origin, public_readonly=public_readonly, public_offset=public_offset)

    if enable_mqtt:
        client = MQTTLiteClient(
            client_id=f"uniknect_server_{int(time.time()) % 10000}",
            host=mqtt_broker,
            port=mqtt_port,
            username=mqtt_user,
            password=mqtt_password,
        )

        def on_msg(topic, payload):
            try:
                data = json.loads(payload.decode("utf-8"))
                parts = topic.split("/")
                if len(parts) == 4 and parts[:2] == ["uniknect", "cell_probe"] and parts[3] == "telemetry":
                    dev = parts[2]
                    if (not dev or len(dev) > 64 or dev != dev.strip()
                            or not isinstance(data, dict) or data.get("dev") != dev):
                        raise ValueError("MQTT topic and payload device identity mismatch or invalid")
                row = store.ingest_point(data)
                print(
                    f"[MQTT<-] topic={topic} dev={row['dev']} seq={row['seq']} "
                    f"rsrp={row['rsrp']} fix={row['fix']} backfill={row['backfill']}"
                )
            except Exception as e:
                print(f"[MQTT<-ERR] {e}")

        def on_status(connected, msg):
            ctx.mqtt_status = "connected" if connected else f"reconnecting: {msg}"
            print(f"[MQTT-STATE] {ctx.mqtt_status}")

        client.on_message = on_msg
        client.on_status = on_status
        ctx.mqtt_client = client
        ctx.mqtt_status = "connecting"
        client.start_background([mqtt_topic])

    httpd = ReusableThreadingHTTPServer((host, port), make_handler(ctx))
    ctx.port = httpd.server_address[1]
    return httpd, ctx


def main():
    parser = argparse.ArgumentParser(description="UniKnect Cell Probe Backend Server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--db", default=DEFAULT_DB)
    parser.add_argument("--broker", default="broker.emqx.io")
    parser.add_argument("--mqtt-port", type=int, default=1883)
    parser.add_argument("--topic", default="uniknect/cell_probe/+/telemetry")
    parser.add_argument("--no-mqtt", action="store_true")
    parser.add_argument("--public-host", default=None, help="云服务器公网 IP 或域名（可选，用于在看板与启动日志中展示公网地址）")
    parser.add_argument("--https-url", default=None, help="公网可信 HTTPS 访问地址（例如 https://probe.example.com）")
    parser.add_argument("--admin-token", default=None, help="写接口管理令牌（建议改用环境变量 UNIKNECT_ADMIN_TOKEN，避免出现在进程列表里）")
    parser.add_argument("--mqtt-user", default=None, help="MQTT 用户名（也可用环境变量 UNIKNECT_MQTT_USER）")
    parser.add_argument("--mqtt-password", default=None, help="MQTT 密码（建议改用环境变量 UNIKNECT_MQTT_PASSWORD）")
    args = parser.parse_args()

    admin_token = security.load_admin_token(args.admin_token)
    if os.environ.get("UNIKNECT_REQUIRE_TOKEN") == "1" and not admin_token:
        parser.error("UNIKNECT_REQUIRE_TOKEN=1 需要配置管理令牌")
    mqtt_user, mqtt_password = security.load_mqtt_credentials(args.mqtt_user, args.mqtt_password)
    public_origin = os.environ.get("UNIKNECT_PUBLIC_ORIGIN") or None
    if public_origin and security.parse_allowed_origins(public_origin) is None:
        parser.error("UNIKNECT_PUBLIC_ORIGIN 必须是完整的 http(s) origin（多个可用逗号分隔），例如 https://probe.example.com")
    try:
        public_readonly, public_offset = security.load_public_readonly_config(admin_token)
    except ValueError as exc:
        parser.error(str(exc))

    try:
        httpd, ctx = create_server(
            host=args.host,
            port=args.port,
            db_path=args.db,
            mqtt_broker=args.broker,
            mqtt_port=args.mqtt_port,
            mqtt_topic=args.topic,
            enable_mqtt=not args.no_mqtt,
            public_host=args.public_host,
            https_url=args.https_url,
            admin_token=admin_token,
            mqtt_user=mqtt_user,
            mqtt_password=mqtt_password,
            public_origin=public_origin,
            public_readonly=public_readonly,
            public_offset=public_offset,
        )
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            print(
                f"[ERR] 端口 {args.port} 已被占用（Address already in use）。"
                f"请先停止占用该端口的旧服务，或改用 --port {args.port + 1} 启动。",
                file=sys.stderr,
            )
            sys.exit(98)
        raise

    print(f"=== 基站信号巡检后端启动（监听 {args.host}:{ctx.port}）===")
    if admin_token:
        if public_readonly:
            print(f"[SEC] 已启用分级鉴权：公开访客只读脱敏展示（位置偏移已启用={any(public_offset)}，基站ID已隐藏）；写接口与导出需 X-Admin-Token")
        else:
            print("[SEC] 已启用管理令牌：所有 API 需携带 X-Admin-Token")
    else:
        print("[SEC] 未设置管理令牌：API 只接受来自本机的直连请求；反向代理部署必须配置令牌")
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("[SEC] 当前监听了非回环地址，请只在可信局域网使用；公网部署请改为 127.0.0.1 并放在 Nginx 之后")
    for entry in get_local_access_urls(args.host, ctx.port, public_host=args.public_host, https_url=args.https_url):
        print(f"  - [{entry['iface']:16s} | {entry['cidr']:18s}]  {entry['url']}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[EXIT] shutting down server...")
    finally:
        if ctx.mqtt_client:
            ctx.mqtt_client.stop()
        httpd.server_close()
        ctx.store.close()


if __name__ == "__main__":
    main()
