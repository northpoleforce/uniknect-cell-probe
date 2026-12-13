# security.py - 后端安全辅助：写接口鉴权、同源校验、安全响应头、MQTT 凭据读取（仅标准库）
#
# 配置令牌后所有 API 都必须持令牌；未配置时仅允许明确指向回环地址的直连。
# 反向代理部署必须配置令牌，不能依赖转发头判断代理身份。

import hmac
import ipaddress
import math
import os
import sys
from urllib.parse import urlsplit

_MP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "micropython", "cell_probe"))
if _MP_DIR not in sys.path:
    sys.path.insert(0, _MP_DIR)
from geo import wgs84_to_gcj02  # noqa: E402

ADMIN_TOKEN_ENV = "UNIKNECT_ADMIN_TOKEN"
ADMIN_TOKEN_FILE_ENV = "UNIKNECT_ADMIN_TOKEN_FILE"
MQTT_USER_ENV = "UNIKNECT_MQTT_USER"
MQTT_PASSWORD_ENV = "UNIKNECT_MQTT_PASSWORD"
PUBLIC_READONLY_ENV = "UNIKNECT_PUBLIC_READONLY"
PUBLIC_OFFSET_LAT_ENV = "UNIKNECT_PUBLIC_OFFSET_LAT"
PUBLIC_OFFSET_LON_ENV = "UNIKNECT_PUBLIC_OFFSET_LON"
MIN_TOKEN_LEN = 16

PUBLIC_READONLY_PATHS = frozenset({
    "/api/health",
    "/api/stats",
    "/api/recent",
    "/api/points",
    "/api/grid",
    "/api/alerts",
})

_CELL_SENSITIVE_FIELDS = ("cell_id", "pci", "earfcn", "band")

_PROXY_HEADERS = ("X-Forwarded-For", "X-Real-IP", "Forwarded", "X-Forwarded-Host")

# 页面使用内联脚本与样式，CSP 无法彻底禁用内联执行，但仍能阻断嵌套、外链表单、插件和 base 劫持。
CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' blob:; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https:; "
    "font-src 'self' data: https:; "
    "connect-src 'self' https: wss: ws:; "
    "worker-src 'self' blob:; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)

SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Permissions-Policy", "geolocation=(self), camera=(), microphone=(), payment=()"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Content-Security-Policy", CSP),
)


def load_admin_token(cli_value=None):
    """按 命令行 > 环境变量 > 令牌文件 的顺序读取管理令牌；未配置返回 None。"""
    token = cli_value or os.environ.get(ADMIN_TOKEN_ENV)
    if not token:
        path = os.environ.get(ADMIN_TOKEN_FILE_ENV)
        if path:
            with open(path, "r", encoding="utf-8") as f:
                token = f.read().strip()
    if not token:
        return None
    token = token.strip()
    if len(token) < MIN_TOKEN_LEN:
        raise ValueError(f"管理令牌至少需要 {MIN_TOKEN_LEN} 个字符")
    return token


def load_mqtt_credentials(cli_user=None, cli_password=None):
    """MQTT 账号密码优先取环境变量，避免出现在进程列表里。"""
    user = cli_user or os.environ.get(MQTT_USER_ENV) or None
    password = cli_password or os.environ.get(MQTT_PASSWORD_ENV) or None
    return user, password


def _is_loopback(addr):
    try:
        return ipaddress.ip_address(addr.split("%")[0]).is_loopback
    except ValueError:
        return False


def is_direct_local(handler):
    """仅本机连接、无代理头、且 Host 明确指向回环地址。"""
    if not _is_loopback(handler.client_address[0]) or any(h in handler.headers for h in _PROXY_HEADERS):
        return False
    try:
        host = urlsplit("//" + handler.headers.get("Host", ""))
        return (host.hostname == "localhost" or _is_loopback(host.hostname or "")) and not host.username and not host.password and host.port != 0
    except ValueError:
        return False


def _presented_token(handler):
    token = handler.headers.get("X-Admin-Token")
    if token:
        return token.strip()
    auth = handler.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def has_valid_token(handler, admin_token):
    if not admin_token:
        return False
    given = _presented_token(handler)
    if not given:
        return False
    return hmac.compare_digest(given.encode("utf-8"), admin_token.encode("utf-8"))


def _origin(value):
    """解析严格的 HTTP(S) origin，并规范化默认端口。"""
    try:
        u = urlsplit(value.strip())
        if (u.scheme not in ("http", "https") or not u.hostname or u.username or u.password
                or u.path or u.query or u.fragment or u.port == 0):
            return None
        return (u.scheme, u.hostname.lower(), u.port or (443 if u.scheme == "https" else 80))
    except ValueError:
        return None


def parse_allowed_origins(value):
    """支持单个或逗号分隔多个严格 HTTP(S) origin；若任一项非法返回 None。"""
    if not value:
        return set()
    parts = [p.strip() for p in str(value).split(",") if p.strip()]
    if not parts:
        return set()
    parsed = set()
    for part in parts:
        item = _origin(part)
        if not item:
            return None
        parsed.add(item)
    return parsed


def load_public_readonly_config(admin_token=None):
    """读取可选的公开只读展示与统一位置偏移配置；默认严格关闭。"""
    enabled = os.environ.get(PUBLIC_READONLY_ENV, "").strip() == "1"
    if not enabled:
        return False, (0.0, 0.0)
    if not admin_token:
        raise ValueError("启用 UNIKNECT_PUBLIC_READONLY=1 时必须同时配置管理令牌")
    raw_lat = os.environ.get(PUBLIC_OFFSET_LAT_ENV, "0").strip() or "0"
    raw_lon = os.environ.get(PUBLIC_OFFSET_LON_ENV, "0").strip() or "0"
    try:
        off_lat = float(raw_lat)
        off_lon = float(raw_lon)
    except ValueError as exc:
        raise ValueError("公开偏移量必须是有效数字") from exc
    if not (math.isfinite(off_lat) and math.isfinite(off_lon)) or abs(off_lat) > 60.0 or abs(off_lon) > 180.0:
        raise ValueError("公开偏移量超出合理范围 (|lat|<=60, |lon|<=180)")
    return True, (off_lat, off_lon)


def _shift_coords(lat, lon, offset_lat, offset_lon):
    if lat is None or lon is None:
        return None, None, None, None
    new_lat = round(max(-85.0, min(85.0, float(lat) + offset_lat)), 6)
    new_lon = round(((float(lon) + offset_lon + 180.0) % 360.0) - 180.0, 6)
    gcj_lat, gcj_lon = wgs84_to_gcj02(new_lat, new_lon)
    return new_lat, new_lon, round(gcj_lat, 6), round(gcj_lon, 6)


def mask_point_for_public(point, offset_lat, offset_lon):
    """对公开访客返回的样点施加统一坐标大偏移，并清零可反查地理位置的基站标识字段。"""
    if not isinstance(point, dict):
        return point
    out = dict(point)
    if offset_lat or offset_lon:
        lat, lon, gcj_lat, gcj_lon = _shift_coords(out.get("lat"), out.get("lon"), offset_lat, offset_lon)
        out["lat"] = lat
        out["lon"] = lon
        out["gcj_lat"] = gcj_lat
        out["gcj_lon"] = gcj_lon
    for key in _CELL_SENSITIVE_FIELDS:
        if key in out:
            out[key] = None
    out["masked"] = bool(offset_lat or offset_lon)
    return out


def mask_alert_for_public(alert, offset_lat, offset_lon):
    if not isinstance(alert, dict):
        return alert
    out = dict(alert)
    if offset_lat or offset_lon:
        lat, lon, gcj_lat, gcj_lon = _shift_coords(out.get("lat"), out.get("lon"), offset_lat, offset_lon)
        out["lat"] = lat
        out["lon"] = lon
        if "gcj_lat" in out:
            out["gcj_lat"] = gcj_lat
        if "gcj_lon" in out:
            out["gcj_lon"] = gcj_lon
    for key in _CELL_SENSITIVE_FIELDS:
        if key in out:
            out[key] = None
    return out


def mask_stats_for_public(stats, offset_lat, offset_lon):
    if not isinstance(stats, dict):
        return stats
    out = dict(stats)
    if isinstance(out.get("latest"), list):
        out["latest"] = [mask_point_for_public(item, offset_lat, offset_lon) for item in out["latest"]]
    if isinstance(out.get("real_latest"), dict):
        out["real_latest"] = mask_point_for_public(out["real_latest"], offset_lat, offset_lon)
    return out


def check_access(handler, admin_token, public_origin=None, write=False, public_readonly=False, path=""):
    """令牌或本机访问；浏览器请求额外验证来源，写入必须为非简单请求。公开只读模式仅放行脱敏只读展示路径。"""
    if handler.headers.get("Sec-Fetch-Site", "").lower() in ("cross-site", "same-site"):
        return False, 403, "cross-origin request rejected"
    origin = handler.headers.get("Origin")
    if origin:
        # 代理转发头来自请求，不可用来推断可信 scheme 或 host。
        if public_origin:
            allowed = parse_allowed_origins(public_origin) or set()
        elif not any(h in handler.headers for h in _PROXY_HEADERS):
            single = _origin("http://" + handler.headers.get("Host", ""))
            allowed = {single} if single else set()
        else:
            allowed = set()
        if not _origin(origin) or _origin(origin) not in allowed:
            return False, 403, "cross-origin request rejected"
    if write and handler.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
        return False, 415, "application/json required"
    if admin_token:
        if has_valid_token(handler, admin_token):
            return True, 200, ""
        # 公开只读模式：仅对未带令牌的只读白名单路径放行；若显式携带错误令牌仍返回 401。
        if not write and public_readonly and path in PUBLIC_READONLY_PATHS and not _presented_token(handler):
            return True, 200, ""
        return False, 401, "admin token required"
    if is_direct_local(handler):
        return True, 200, ""
    return False, 403, "access is limited to the local machine; configure UNIKNECT_ADMIN_TOKEN for remote access"


def can_see_internal_info(handler, admin_token):
    return has_valid_token(handler, admin_token) if admin_token else is_direct_local(handler)


def apply_security_headers(handler):
    for name, value in SECURITY_HEADERS:
        handler.send_header(name, value)
