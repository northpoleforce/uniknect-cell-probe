# probe_engine.py - 基站路测数据入库、异常点过滤、网格热力聚合与连续告警引擎

import csv
import io
import json
import math
import os
import sqlite3
import sys
import threading
import time

# 复用设备端坐标纠偏与射频换算算法，保证前后端口径完全一致
_GEO_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "micropython", "cell_probe"))
if _GEO_DIR not in sys.path:
    sys.path.insert(0, _GEO_DIR)

import geo  # noqa: E402


def _clean_float(val, min_v=None, max_v=None):
    if val is None or val == "":
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    if min_v is not None and f < min_v:
        return None
    if max_v is not None and f > max_v:
        return None
    return f


def _clean_int(val, min_v=None, max_v=None):
    f = _clean_float(val, min_v=min_v, max_v=max_v)
    return int(round(f)) if f is not None else None


class ProbeStore:
    """线程安全的 SQLite 路测数据存储与空间网格聚合引擎。"""

    def __init__(self, db_path, rsrp_alert_dbm=-105, alert_consecutive_n=3):
        self.db_path = db_path
        self.rsrp_alert_dbm = rsrp_alert_dbm
        self.alert_consecutive_n = alert_consecutive_n
        self._lock = threading.Lock()
        self._weak_streaks = {}
        self._conn = sqlite3.connect(db_path, timeout=10.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
        except Exception:
            pass
        self._init_schema()

    def _init_schema(self):
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS points (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dev TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    ts INTEGER NOT NULL,
                    recv_ts INTEGER NOT NULL,
                    utc TEXT,
                    lat REAL,
                    lon REAL,
                    gcj_lat REAL,
                    gcj_lon REAL,
                    alt REAL,
                    spd REAL,
                    cog REAL,
                    hdop REAL,
                    sat INTEGER,
                    fix TEXT,
                    rsrp INTEGER,
                    rsrq INTEGER,
                    rssi INTEGER,
                    sinr_raw INTEGER,
                    sinr REAL,
                    csq INTEGER,
                    cell_id TEXT,
                    pci INTEGER,
                    earfcn INTEGER,
                    band INTEGER,
                    motion INTEGER,
                    g_delta REAL,
                    temp REAL,
                    humi REAL,
                    lux_v REAL,
                    backfill INTEGER DEFAULT 0,
                    alert INTEGER DEFAULT 0,
                    raw_json TEXT
                )
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_points_ts ON points(ts)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_points_dev_ts ON points(dev, ts)")
            # 兼容既有 probe_data.db 平滑迁移新增小区字段
            existing_cols = {r[1] for r in cur.execute("PRAGMA table_info(points)").fetchall()}
            for col_name, col_type in [
                ("rsrq", "INTEGER"),
                ("rssi", "INTEGER"),
                ("cell_id", "TEXT"),
                ("pci", "INTEGER"),
                ("earfcn", "INTEGER"),
                ("band", "INTEGER"),
            ]:
                if col_name not in existing_cols:
                    cur.execute(f"ALTER TABLE points ADD COLUMN {col_name} {col_type}")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dev TEXT NOT NULL,
                    ts INTEGER NOT NULL,
                    lat REAL,
                    lon REAL,
                    rsrp INTEGER,
                    sinr REAL,
                    csq INTEGER,
                    streak INTEGER NOT NULL,
                    msg TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                )
                """
            )
            self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    def clear_all(self, dev=None):
        with self._lock:
            if dev:
                self._weak_streaks.pop(dev, None)
                self._conn.execute("DELETE FROM points WHERE dev=?", (dev,))
                self._conn.execute("DELETE FROM alerts WHERE dev=?", (dev,))
            else:
                self._weak_streaks.clear()
                self._conn.execute("DELETE FROM points")
                self._conn.execute("DELETE FROM alerts")
            self._conn.commit()

    def get_latest_real_location(self):
        """返回最近一条真实设备（非 sim_ 前缀）且含有效经纬度的坐标记录。"""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM points
                WHERE dev NOT LIKE 'sim\\_%' ESCAPE '\\'
                  AND lat IS NOT NULL AND lon IS NOT NULL
                ORDER BY id DESC LIMIT 1
                """
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def ingest_point(self, payload):
        """解析并入库单条遥测数据，同时维护连续弱信号告警状态机。"""
        if not isinstance(payload, dict):
            raise ValueError("Payload must be a JSON object")
        now_unix = int(time.time())
        dev = str(payload.get("dev") or "unknown").strip()[:64] or "unknown"
        seq = _clean_int(payload.get("seq"), min_v=0) or 0

        raw_ts = _clean_int(payload.get("ts"))
        ts_ok = payload.get("ts_ok", True)
        if raw_ts is None or not ts_ok or raw_ts < 1700000000:
            ts = now_unix
        else:
            ts = raw_ts

        lat = _clean_float(payload.get("lat"), min_v=-90.0, max_v=90.0)
        lon = _clean_float(payload.get("lon"), min_v=-180.0, max_v=180.0)
        gcj_lat = _clean_float(payload.get("gcj_lat"), min_v=-90.0, max_v=90.0)
        gcj_lon = _clean_float(payload.get("gcj_lon"), min_v=-180.0, max_v=180.0)
        if lat is not None and lon is not None:
            if gcj_lat is None or gcj_lon is None:
                gcj_lat, gcj_lon = geo.wgs84_to_gcj02(lat, lon)
        else:
            lat = None
            lon = None
            gcj_lat = None
            gcj_lon = None

        rsrp = _clean_int(payload.get("rsrp"), min_v=-156, max_v=-20)
        rsrq = _clean_int(payload.get("rsrq"), min_v=-40, max_v=10)
        rssi = _clean_int(payload.get("rssi"), min_v=-140, max_v=0)
        sinr_raw = _clean_int(payload.get("sinr_raw"), min_v=0, max_v=255)
        sinr = _clean_float(payload.get("sinr"), min_v=-30.0, max_v=50.0)
        if sinr is None and sinr_raw is not None:
            sinr = geo.sinr_raw_to_db(sinr_raw)

        csq = _clean_int(payload.get("csq"), min_v=0, max_v=99)
        if csq is None and rsrp is not None:
            csq = geo.rsrp_to_csq(rsrp)

        alt = _clean_float(payload.get("alt"), min_v=-500.0, max_v=20000.0)
        spd = _clean_float(payload.get("spd"), min_v=0.0, max_v=500.0)
        cog = _clean_float(payload.get("cog"), min_v=0.0, max_v=360.0)
        hdop = _clean_float(payload.get("hdop"), min_v=0.0, max_v=99.9)
        sat = _clean_int(payload.get("sat"), min_v=0, max_v=99) or 0
        pci = _clean_int(payload.get("pci"), min_v=0, max_v=1007)
        earfcn = _clean_int(payload.get("earfcn"), min_v=0, max_v=262143)
        band = _clean_int(payload.get("band"), min_v=1, max_v=256)
        g_delta = _clean_float(payload.get("g_delta"), min_v=0.0, max_v=200.0)
        temp = _clean_float(payload.get("temp"), min_v=-60.0, max_v=125.0)
        humi = _clean_float(payload.get("humi"), min_v=0.0, max_v=100.0)
        lux_v = _clean_float(payload.get("lux_v"), min_v=0.0, max_v=10.0)
        cell_id_raw = payload.get("cell_id")
        cell_id = str(cell_id_raw).strip()[:32] if cell_id_raw not in (None, "") else None

        fix = str(payload.get("fix") or "NONE").strip()[:16] or "NONE"
        if lat is None or lon is None:
            fix = "NONE"
        backfill = 1 if payload.get("backfill") else 0
        dev_alert = 1 if payload.get("alert") else 0

        with self._lock:
            streak = self._weak_streaks.get(dev, 0)
            if rsrp is not None and rsrp < self.rsrp_alert_dbm:
                streak += 1
            else:
                streak = 0
            self._weak_streaks[dev] = streak

            triggered_alert = dev_alert or (streak >= self.alert_consecutive_n)
            cur = self._conn.cursor()
            cur.execute(
                """
                INSERT INTO points (
                    dev, seq, ts, recv_ts, utc, lat, lon, gcj_lat, gcj_lon,
                    alt, spd, cog, hdop, sat, fix, rsrp, rsrq, rssi, sinr_raw, sinr, csq,
                    cell_id, pci, earfcn, band,
                    motion, g_delta, temp, humi, lux_v, backfill, alert, raw_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    dev,
                    seq,
                    ts,
                    now_unix,
                    str(payload.get("utc") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)))[:40],
                    lat,
                    lon,
                    gcj_lat,
                    gcj_lon,
                    alt,
                    spd,
                    cog,
                    hdop,
                    sat,
                    fix,
                    rsrp,
                    rsrq,
                    rssi,
                    sinr_raw,
                    sinr,
                    csq,
                    cell_id,
                    pci,
                    earfcn,
                    band,
                    1 if payload.get("motion") else 0,
                    g_delta,
                    temp,
                    humi,
                    lux_v,
                    backfill,
                    1 if triggered_alert else 0,
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
            point_id = cur.lastrowid

            # 仅在刚好达到阈值或持续越限且首次触发时记一条结构化告警
            if streak == self.alert_consecutive_n or (dev_alert and streak == 0):
                eff_streak = streak if streak > 0 else self.alert_consecutive_n
                msg = (
                    f"设备 {dev} 连续 {eff_streak} 个采样点弱覆盖："
                    f"RSRP={rsrp} dBm (< {self.rsrp_alert_dbm} dBm)"
                )
                cur.execute(
                    """
                    INSERT INTO alerts (dev, ts, lat, lon, rsrp, sinr, csq, streak, msg, created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?)
                    """,
                    (dev, ts, lat, lon, rsrp, sinr, csq, eff_streak, msg, now_unix),
                )

            self._conn.commit()
            row = cur.execute("SELECT * FROM points WHERE id=?", (point_id,)).fetchone()
            return self._row_to_dict(row)

    @staticmethod
    def _row_to_dict(row):
        if row is None:
            return None
        d = dict(row)
        d.pop("raw_json", None)
        d["grade"] = geo.signal_grade(d.get("rsrp"))
        d["backfill"] = bool(d.get("backfill"))
        d["alert"] = bool(d.get("alert"))
        d["motion"] = bool(d.get("motion"))
        return d

    def query_points(
        self,
        dev=None,
        since_ts=None,
        until_ts=None,
        only_fix=True,
        max_hdop=None,
        filter_dwell=False,
        dwell_dist_m=5.0,
        dwell_speed_kmh=1.5,
        max_speed_kmh=220.0,
        limit=5000,
    ):
        sql = "SELECT * FROM points WHERE 1=1"
        params = []
        if dev:
            sql += " AND dev=?"
            params.append(dev)
        if since_ts is not None:
            sql += " AND ts>=?"
            params.append(int(since_ts))
        if until_ts is not None:
            sql += " AND ts<=?"
            params.append(int(until_ts))
        if only_fix:
            sql += " AND fix != 'NONE' AND lat IS NOT NULL AND lon IS NOT NULL"
        if max_hdop is not None and float(max_hdop) > 0 and only_fix:
            sql += " AND (hdop IS NULL OR hdop <= ?)"
            params.append(float(max_hdop))
        sql += " ORDER BY ts ASC, id ASC LIMIT ?"
        params.append(int(limit))

        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()

        points = [self._row_to_dict(r) for r in rows]

        # 速度异常跳点与停留聚集点过滤
        if not only_fix and not filter_dwell:
            return points

        filtered = []
        last_kept = None
        for p in points:
            spd = p.get("spd")
            if max_speed_kmh is not None and spd is not None and spd > max_speed_kmh:
                continue
            if filter_dwell and last_kept is not None and p["lat"] is not None and last_kept["lat"] is not None:
                dist = geo.haversine_m(last_kept["lat"], last_kept["lon"], p["lat"], p["lon"])
                if dist < dwell_dist_m and (spd is None or spd < dwell_speed_kmh):
                    continue
            filtered.append(p)
            if p["lat"] is not None and p["lon"] is not None:
                last_kept = p
        return filtered

    def query_alerts(self, dev=None, limit=100):
        sql = "SELECT * FROM alerts WHERE 1=1"
        params = []
        if dev:
            sql += " AND dev=?"
            params.append(dev)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def query_recent(self, dev=None, limit=40):
        """返回最近 N 条原始遥测（含室内无 FIX 样本），用于实时射频趋势与样本列表。"""
        limit = max(1, min(500, int(limit)))
        sql = "SELECT * FROM points"
        params = []
        if dev:
            sql += " WHERE dev=?"
            params.append(dev)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        items = [self._row_to_dict(r) for r in rows]
        items.reverse()
        return items

    def get_stats(self, dev=None):
        with self._lock:
            where = " WHERE dev=?" if dev else ""
            params = (dev,) if dev else ()
            total = self._conn.execute(f"SELECT COUNT(*) FROM points{where}", params).fetchone()[0]
            fix_where = " WHERE dev=? AND fix != 'NONE' AND lat IS NOT NULL" if dev else " WHERE fix != 'NONE' AND lat IS NOT NULL"
            fixed = self._conn.execute(f"SELECT COUNT(*) FROM points{fix_where}", params).fetchone()[0]
            bf_where = " WHERE dev=? AND backfill = 1" if dev else " WHERE backfill = 1"
            backfill = self._conn.execute(f"SELECT COUNT(*) FROM points{bf_where}", params).fetchone()[0]
            alerts = self._conn.execute(f"SELECT COUNT(*) FROM alerts{where}", params).fetchone()[0]
            devs = [
                r[0]
                for r in self._conn.execute("SELECT DISTINCT dev FROM points ORDER BY dev").fetchall()
            ]
            latest_rows = self._conn.execute(
                """
                SELECT p.* FROM points p
                INNER JOIN (
                    SELECT dev, MAX(id) AS max_id FROM points GROUP BY dev
                ) m ON p.id = m.max_id
                ORDER BY p.dev
                """
            ).fetchall()
        latest = [self._row_to_dict(r) for r in latest_rows]
        real_loc = self.get_latest_real_location()
        return {
            "total_points": total,
            "fixed_points": fixed,
            "backfill_points": backfill,
            "alert_count": alerts,
            "devices": devs,
            "latest": latest,
            "real_latest": real_loc,
        }


def compute_grid(points, cell_size_m=80.0, coord="wgs84"):
    """
    将离散路测样点按地理网格聚合为热力栅格：
    每个网格返回中心点、边界四角、样本数、平均/最小/最大 RSRP、平均 SINR、平均 CSQ、补传占比。
    """
    if not points:
        return []

    cell_size_m = max(5.0, float(cell_size_m))
    lat_step = cell_size_m / 111320.0

    # 使用中位纬度近似换算经度步长
    valid_pts = [p for p in points if p.get("lat") is not None and p.get("lon") is not None]
    if not valid_pts:
        return []

    lat_key = "gcj_lat" if coord == "gcj02" else "lat"
    lon_key = "gcj_lon" if coord == "gcj02" else "lon"
    mean_lat = sum(p[lat_key] for p in valid_pts) / len(valid_pts)
    cos_lat = max(0.2, math.cos(math.radians(mean_lat)))
    lon_step = cell_size_m / (111320.0 * cos_lat)

    buckets = {}
    for p in valid_pts:
        lat = p[lat_key]
        lon = p[lon_key]
        if lat is None or lon is None:
            continue
        gy = int(math.floor(lat / lat_step))
        gx = int(math.floor(lon / lon_step))
        key = (gx, gy)
        if key not in buckets:
            buckets[key] = []
        buckets[key].append(p)

    cells = []
    for (gx, gy), items in buckets.items():
        lat_min = gy * lat_step
        lat_max = (gy + 1) * lat_step
        lon_min = gx * lon_step
        lon_max = (gx + 1) * lon_step
        rsrps = [x["rsrp"] for x in items if x.get("rsrp") is not None]
        sinrs = [x["sinr"] for x in items if x.get("sinr") is not None]
        csqs = [x["csq"] for x in items if x.get("csq") is not None and x["csq"] != 99]
        avg_rsrp = round(sum(rsrps) / len(rsrps), 1) if rsrps else None
        avg_sinr = round(sum(sinrs) / len(sinrs), 1) if sinrs else None
        avg_csq = round(sum(csqs) / len(csqs), 1) if csqs else None
        backfills = sum(1 for x in items if x.get("backfill"))
        cell_counts = {}
        for x in items:
            cid = x.get("cell_id")
            if cid:
                cell_counts[cid] = cell_counts.get(cid, 0) + 1
        dominant_cell = max(cell_counts, key=cell_counts.get) if cell_counts else None
        cells.append(
            {
                "gx": gx,
                "gy": gy,
                "center_lat": round((lat_min + lat_max) / 2.0, 6),
                "center_lon": round((lon_min + lon_max) / 2.0, 6),
                "bounds": [
                    [round(lat_min, 6), round(lon_min, 6)],
                    [round(lat_max, 6), round(lon_max, 6)],
                ],
                "count": len(items),
                "backfill_count": backfills,
                "avg_rsrp": avg_rsrp,
                "min_rsrp": min(rsrps) if rsrps else None,
                "max_rsrp": max(rsrps) if rsrps else None,
                "avg_sinr": avg_sinr,
                "avg_csq": avg_csq,
                "dominant_cell_id": dominant_cell,
                "grade": geo.signal_grade(avg_rsrp),
            }
        )
    return cells


def parse_qeng_servingcell(line):
    """
    解析 EC200U AT+QENG="servingcell" LTE 响应行，提取小区与射频详情：
    +QENG: "servingcell","NOCONN","LTE","TDD",460,00,95574D,4,38400,39,5,5,2638,-88,-6,-63,74,31
    """
    marker = '+QENG: "servingcell",'
    idx = line.find(marker)
    if idx < 0:
        return None
    raw = line[idx + len('+QENG: '):].strip().rstrip(".")
    parts = [p.strip().strip('"') for p in raw.split(",")]
    if len(parts) < 17 or parts[2] != "LTE":
        return None
    try:
        return {
            "cell_id": parts[6] or None,
            "pci": int(parts[7]) if parts[7] not in ("", "-") else None,
            "earfcn": int(parts[8]) if parts[8] not in ("", "-") else None,
            "band": int(parts[9]) if parts[9] not in ("", "-") else None,
            "rsrp": int(parts[13]) if parts[13] not in ("", "-") else None,
            "rsrq": int(parts[14]) if parts[14] not in ("", "-") else None,
            "rssi": int(parts[15]) if parts[15] not in ("", "-") else None,
            "sinr_raw": int(parts[16]) if parts[16] not in ("", "-") else None,
        }
    except Exception:
        return None


def export_csv(points):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "id",
            "dev",
            "seq",
            "ts",
            "utc",
            "lat",
            "lon",
            "gcj_lat",
            "gcj_lon",
            "alt",
            "spd",
            "hdop",
            "sat",
            "fix",
            "rsrp",
            "rsrq",
            "rssi",
            "sinr",
            "csq",
            "cell_id",
            "pci",
            "earfcn",
            "band",
            "grade",
            "motion",
            "temp",
            "humi",
            "lux_v",
            "backfill",
            "alert",
        ]
    )
    for p in points:
        writer.writerow(
            [
                p.get("id"),
                p.get("dev"),
                p.get("seq"),
                p.get("ts"),
                p.get("utc"),
                p.get("lat"),
                p.get("lon"),
                p.get("gcj_lat"),
                p.get("gcj_lon"),
                p.get("alt"),
                p.get("spd"),
                p.get("hdop"),
                p.get("sat"),
                p.get("fix"),
                p.get("rsrp"),
                p.get("rsrq"),
                p.get("rssi"),
                p.get("sinr"),
                p.get("csq"),
                p.get("cell_id"),
                p.get("pci"),
                p.get("earfcn"),
                p.get("band"),
                p.get("grade"),
                int(bool(p.get("motion"))),
                p.get("temp"),
                p.get("humi"),
                p.get("lux_v"),
                int(bool(p.get("backfill"))),
                int(bool(p.get("alert"))),
            ]
        )
    return buf.getvalue()


def export_geojson(points, coord="wgs84"):
    lat_key = "gcj_lat" if coord == "gcj02" else "lat"
    lon_key = "gcj_lon" if coord == "gcj02" else "lon"
    features = []
    for p in points:
        lat = p.get(lat_key)
        lon = p.get(lon_key)
        if lat is None or lon is None:
            continue
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "properties": {
                    "dev": p.get("dev"),
                    "seq": p.get("seq"),
                    "ts": p.get("ts"),
                    "utc": p.get("utc"),
                    "rsrp": p.get("rsrp"),
                    "rsrq": p.get("rsrq"),
                    "rssi": p.get("rssi"),
                    "sinr": p.get("sinr"),
                    "csq": p.get("csq"),
                    "cell_id": p.get("cell_id"),
                    "band": p.get("band"),
                    "grade": p.get("grade"),
                    "spd": p.get("spd"),
                    "sat": p.get("sat"),
                    "fix": p.get("fix"),
                    "backfill": bool(p.get("backfill")),
                    "alert": bool(p.get("alert")),
                },
            }
        )
    return {"type": "FeatureCollection", "features": features}
