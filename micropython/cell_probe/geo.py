# geo.py - 坐标系纠偏、射频指标换算与 GNSS 时间工具（兼容 MicroPython 与 CPython）

import math

_PI = 3.1415926535897932384626
_A = 6378245.0
_EE = 0.00669342162296594323


def _out_of_china(lat, lon):
    return not (72.004 <= lon <= 137.8347 and 0.8293 <= lat <= 55.8271)


def _transform_lat(x, y):
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * _PI) + 20.0 * math.sin(2.0 * x * _PI)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * _PI) + 40.0 * math.sin(y / 3.0 * _PI)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * _PI) + 320.0 * math.sin(y * _PI / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lon(x, y):
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * _PI) + 20.0 * math.sin(2.0 * x * _PI)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * _PI) + 40.0 * math.sin(x / 3.0 * _PI)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * _PI) + 300.0 * math.sin(x / 30.0 * _PI)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(lat, lon):
    """将 GNSS WGS-84 坐标转换为国内地图常用 GCJ-02 坐标。"""
    if _out_of_china(lat, lon):
        return lat, lon
    dlat = _transform_lat(lon - 105.0, lat - 35.0)
    dlon = _transform_lon(lon - 105.0, lat - 35.0)
    radlat = lat / 180.0 * _PI
    magic = math.sin(radlat)
    magic = 1 - _EE * magic * magic
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_A * (1 - _EE)) / (magic * sqrtmagic) * _PI)
    dlon = (dlon * 180.0) / (_A / sqrtmagic * math.cos(radlat) * _PI)
    return round(lat + dlat, 6), round(lon + dlon, 6)


def haversine_m(lat1, lon1, lat2, lon2):
    """计算两经纬度坐标间的球面距离（米）。"""
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def sinr_raw_to_db(sinr_raw):
    """
    将 EC200U (Unisoc 平台) AT+QENG="servingcell" 的 raw SINR (典型 7..107)
    按官方公式换算为标准 dB (-20..+30): SINR_dB = X / 2 - 23.5。
    """
    if sinr_raw is None or sinr_raw == 255 or sinr_raw < 0 or sinr_raw > 120:
        return None
    return round(sinr_raw / 2.0 - 23.5, 1)


def mp_ts_to_unix(ts_val):
    """将 MicroPython (2000-01-01 纪元) 秒数转换为标准 Unix (1970-01-01) 时间戳。"""
    import time
    if time.gmtime(0)[0] == 2000:
        return int(ts_val) + 946684800
    return int(ts_val)


def rsrp_to_csq(rsrp_dbm):
    """
    将 LTE RSRP (dBm, 约 -140..-44) 估算映射为 0..31 兼容 CSQ 刻度，
    便于同时对接基于 CSQ 阈值的旧有看板或算法。
    """
    if rsrp_dbm is None or rsrp_dbm < -140 or rsrp_dbm > -30:
        return 99
    # 工程常见近似：RSRP 约比同信道宽带 RSSI 低 15~20 dB，这里将 -123..-61 dBm 线性映射至 0..31
    csq = int(round((rsrp_dbm + 123.0) / 2.0))
    if csq < 0:
        return 0
    if csq > 31:
        return 31
    return csq


def signal_grade(rsrp_dbm):
    """返回 RSRP 覆盖等级字符串与颜色建议。"""
    if rsrp_dbm is None:
        return "UNKNOWN"
    if rsrp_dbm >= -85:
        return "EXCELLENT"
    if rsrp_dbm >= -100:
        return "GOOD"
    if rsrp_dbm >= -110:
        return "FAIR"
    return "POOR"


def parse_gnss_datetime(date_str, utc_str):
    """
    解析 quectel.GNSS 返回的 date ('ddmmyy') 与 utc_time ('hhmmss.ss')。
    返回 (year, month, day, hour, minute, second) 或 None。
    """
    if not date_str or not utc_str or len(date_str) < 6 or len(utc_str) < 6:
        return None
    try:
        day = int(date_str[0:2])
        month = int(date_str[2:4])
        year = 2000 + int(date_str[4:6])
        hour = int(utc_str[0:2])
        minute = int(utc_str[2:4])
        second = int(float(utc_str[4:]))
        if not (1 <= month <= 12 and 1 <= day <= 31 and 0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
            return None
        return (year, month, day, hour, minute, second)
    except Exception:
        return None


def format_iso_utc(dt_tuple):
    """将时间元组格式化为 ISO-8601 UTC 字符串。"""
    y, m, d, hh, mm, ss = dt_tuple[:6]
    return "%04d-%02d-%02dT%02d:%02d:%02dZ" % (y, m, d, hh, mm, ss)


_HTTP_MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}


def parse_http_date(date_val):
    """解析 RFC 7231 HTTP Date 头，返回 UTC (year, month, day, hour, minute, second) 或 None。"""
    if not date_val:
        return None
    try:
        s = date_val.strip()
        if "," in s:
            s = s.split(",", 1)[1].strip()
        parts = s.split()
        if len(parts) < 4:
            return None
        day = int(parts[0])
        month = _HTTP_MONTHS.get(parts[1])
        year = int(parts[2])
        hms = parts[3].split(":")
        if len(hms) < 3:
            return None
        hour, minute, second = int(hms[0]), int(hms[1]), int(hms[2])
        if month is None:
            return None
        if not (2024 <= year <= 2099 and 1 <= day <= 31 and 0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
            return None
        return (year, month, day, hour, minute, second)
    except Exception:
        return None


def sync_clock_via_http(hosts=("www.baidu.com", "connect.rom.miui.com", "example.com"), timeout_s=5):
    """
    通过纯 ASCII HTTP HEAD 响应 Date 头获取当前 UTC 时间。
    用于在冷上电后（STM32 RTC 回到 2015 年且尚未 GNSS 定位时）立即校时，
    避免 MQTTS TLS 证书验签报 'The certificate validity starts in the future'。
    返回 (ok: bool, dt_tuple_or_None, source_or_err: str)。
    """
    try:
        import usocket as socket
    except ImportError:
        import socket

    last_err = "no hosts"
    for host in hosts:
        sock = None
        try:
            addr = socket.getaddrinfo(host, 80)[0][-1]
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout_s)
            sock.connect(addr)
            req = "HEAD / HTTP/1.0\r\nHost: %s\r\nConnection: close\r\n\r\n" % host
            sock.send(req.encode("ascii"))
            raw = sock.recv(512)
            txt = raw.decode("utf-8", "ignore") if isinstance(raw, (bytes, bytearray)) else str(raw)
            for line in txt.split("\r\n"):
                if line.lower().startswith("date:"):
                    dt = parse_http_date(line.split(":", 1)[1])
                    if dt is not None:
                        return True, dt, "http:" + host
            last_err = "no Date header from " + host
        except Exception as e:
            last_err = "%s:%s" % (host, e)
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
    return False, None, last_err
