# security.py - 后端安全辅助：写接口鉴权、同源校验、安全响应头、MQTT 凭据读取（仅标准库）
#
# 配置令牌后所有 API 都必须持令牌；未配置时仅允许明确指向回环地址的直连。
# 反向代理部署必须配置令牌，不能依赖转发头判断代理身份。

import hmac
import ipaddress
import os
from urllib.parse import urlsplit

ADMIN_TOKEN_ENV = "UNIKNECT_ADMIN_TOKEN"
ADMIN_TOKEN_FILE_ENV = "UNIKNECT_ADMIN_TOKEN_FILE"
MQTT_USER_ENV = "UNIKNECT_MQTT_USER"
MQTT_PASSWORD_ENV = "UNIKNECT_MQTT_PASSWORD"
MIN_TOKEN_LEN = 16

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
        u = urlsplit(value)
        if (u.scheme not in ("http", "https") or not u.hostname or u.username or u.password
                or u.path or u.query or u.fragment or u.port == 0):
            return None
        return (u.scheme, u.hostname.lower(), u.port or (443 if u.scheme == "https" else 80))
    except ValueError:
        return None


def check_access(handler, admin_token, public_origin=None, write=False):
    """令牌或本机访问；浏览器请求额外验证来源，写入必须为非简单请求。"""
    if handler.headers.get("Sec-Fetch-Site", "").lower() in ("cross-site", "same-site"):
        return False, 403, "cross-origin request rejected"
    origin = handler.headers.get("Origin")
    if origin:
        # 代理转发头来自请求，不可用来推断可信 scheme 或 host。
        expected = public_origin if public_origin else (
            "http://" + handler.headers.get("Host", "") if not any(h in handler.headers for h in _PROXY_HEADERS) else ""
        )
        if not _origin(origin) or _origin(origin) != _origin(expected):
            return False, 403, "cross-origin request rejected"
    if write and handler.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
        return False, 415, "application/json required"
    if admin_token:
        if has_valid_token(handler, admin_token):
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
