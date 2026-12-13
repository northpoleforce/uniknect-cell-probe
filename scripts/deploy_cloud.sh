#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REMOTE_HOST="${1:-${PROBE_SSH_HOST:-}}"
PUBLIC_IP="${2:-${PROBE_PUBLIC_IP:-}}"
HTTPS_DOMAIN="${3:-${PROBE_HTTPS_DOMAIN:-}}"
REMOTE_DIR="/opt/quectel-probe"

if [[ -z "$REMOTE_HOST" || -z "$PUBLIC_IP" ]]; then
  cat <<EOF
用法: $0 <ssh-host> <public-ip> [https-domain]

示例:
  $0 my-vps 203.0.113.10 203-0-113-10.sslip.io
  $0 root@203.0.113.10 203.0.113.10 probe.example.com

也可通过环境变量传入:
  PROBE_SSH_HOST=my-vps PROBE_PUBLIC_IP=203.0.113.10 PROBE_HTTPS_DOMAIN=probe.example.com $0
EOF
  exit 1
fi

if [[ -z "$HTTPS_DOMAIN" ]]; then
  HTTPS_DOMAIN="${PUBLIC_IP//./-}.sslip.io"
fi

echo "=== 一键部署基站信号巡检探针云端服务 -> ${REMOTE_HOST} (${PUBLIC_IP} / https://${HTTPS_DOMAIN}) ==="

python3 "$ROOT_DIR/tools/build_standalone_web.py"

CTRL_SOCK="/tmp/ssh-quectel-deploy-$$.sock"
SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=25 -o ServerAliveInterval=10 -o ServerAliveCountMax=3 -o ControlMaster=auto -o ControlPath=${CTRL_SOCK} -o ControlPersist=60"
cleanup_ssh() {
  ssh -o ControlPath="${CTRL_SOCK}" -O exit "$REMOTE_HOST" >/dev/null 2>&1 || true
  rm -f "$CTRL_SOCK"
}
trap cleanup_ssh EXIT

# 先建立单条复用控制通道（重试最多 3 次，抵御跨境网络偶发握手丢包）
for attempt in 1 2 3; do
  if ssh $SSH_OPTS "$REMOTE_HOST" "mkdir -p ${REMOTE_DIR}/data ${REMOTE_DIR}/server ${REMOTE_DIR}/web ${REMOTE_DIR}/micropython/cell_probe /var/cache/nginx/ofm /var/www/html"; then
    break
  fi
  if [ "$attempt" -eq 3 ]; then
    echo "[ERROR] SSH 连接 ${REMOTE_HOST} 连续 3 次失败" >&2
    exit 1
  fi
  echo "[WARN] 第 ${attempt} 次 SSH 握手超时，2 秒后重试..." >&2
  sleep 2
done

# 在同步文件或重启服务之前，按 systemd 的 EnvironmentFile 规则检查配置。
# 使用服务账号读取令牌文件，以提前发现权限问题；不执行环境文件中的 shell 代码。
ssh $SSH_OPTS "$REMOTE_HOST" bash -s <<'PREFLIGHT_EOF'
set -euo pipefail
id -u uniknect-probe >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin uniknect-probe
if [ ! -f /etc/uniknect/probe.env ]; then
  echo "[ERROR] 请先配置 /etc/uniknect/probe.env 中的管理令牌" >&2
  exit 1
fi
if ! systemd-run --quiet --wait --pipe --collect --uid=uniknect-probe \
  -p EnvironmentFile=/etc/uniknect/probe.env /usr/bin/python3 -c '
import os, sys
try:
    token = os.environ.get("UNIKNECT_ADMIN_TOKEN")
    if not token and os.environ.get("UNIKNECT_ADMIN_TOKEN_FILE"):
        with open(os.environ["UNIKNECT_ADMIN_TOKEN_FILE"], encoding="utf-8") as f:
            token = f.read().strip()
    token = (token or "").strip()
    encoded = token.encode("latin-1")
    if len(token) < 16 or any(c in encoded for c in (b"\r", b"\n", b"\x00")):
        raise ValueError()
except Exception:
    print("[ERROR] 管理令牌无效或服务账号无法读取令牌文件", file=sys.stderr)
    sys.exit(1)
'; then
  echo "[ERROR] 部署前令牌配置检查失败；请检查 /etc/uniknect/probe.env" >&2
  exit 1
fi
PREFLIGHT_EOF

rsync -az --delete -e "ssh $SSH_OPTS" \
  --exclude '*.db' --exclude '*.db-*' --exclude '__pycache__' \
  "$ROOT_DIR/server/" "${REMOTE_HOST}:${REMOTE_DIR}/server/"

rsync -az --delete -e "ssh $SSH_OPTS" \
  "$ROOT_DIR/web/" "${REMOTE_HOST}:${REMOTE_DIR}/web/"

rsync -az -e "ssh $SSH_OPTS" \
  "$ROOT_DIR/micropython/cell_probe/geo.py" "${REMOTE_HOST}:${REMOTE_DIR}/micropython/cell_probe/geo.py"

ssh $SSH_OPTS "$REMOTE_HOST" bash -s -- "$REMOTE_DIR" "$PUBLIC_IP" "$HTTPS_DOMAIN" <<'REMOTE_EOF'
set -euo pipefail
REMOTE_DIR="$1"
PUBLIC_IP="$2"
HTTPS_DOMAIN="$3"
CERT_DIR="/etc/letsencrypt/live/${HTTPS_DOMAIN}"
HAS_CERT=0
if [ -f "${CERT_DIR}/fullchain.pem" ] && [ -f "${CERT_DIR}/privkey.pem" ]; then
  HAS_CERT=1
fi

HTTPS_ARG=""
if [ "$HAS_CERT" -eq 1 ]; then
  HTTPS_ARG="--https-url https://${HTTPS_DOMAIN}"
fi
MQTT_LOCAL_PORT="${PROBE_MQTT_PORT:-1883}"

# 专用低权限账号运行后端，数据目录之外只读
id -u uniknect-probe >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin uniknect-probe
mkdir -p "${REMOTE_DIR}/data" /etc/uniknect
chown -R root:root "${REMOTE_DIR}/server" "${REMOTE_DIR}/web" "${REMOTE_DIR}/micropython"
chown -R uniknect-probe:uniknect-probe "${REMOTE_DIR}/data"
chmod 750 "${REMOTE_DIR}/data"
# 令牌与 MQTT 凭据由 systemd 从环境文件加载，不写进命令行。

cat >/etc/systemd/system/quectel-probe.service <<EOF
[Unit]
Description=UniKnect Cell Signal Probe Backend & Web Dashboard
After=network-online.target mosquitto.service
Wants=network-online.target mosquitto.service

[Service]
Type=simple
User=uniknect-probe
Group=uniknect-probe
WorkingDirectory=${REMOTE_DIR}/server
EnvironmentFile=-/etc/uniknect/probe.env
Environment=UNIKNECT_REQUIRE_TOKEN=1
ExecStart=/usr/bin/python3 -u ${REMOTE_DIR}/server/app.py --host 127.0.0.1 --port 8088 --broker 127.0.0.1 --mqtt-port ${MQTT_LOCAL_PORT} --db ${REMOTE_DIR}/data/probe_data.db --public-host ${HTTPS_DOMAIN} ${HTTPS_ARG}
Restart=always
RestartSec=3
UMask=0077
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
PrivateUsers=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
ProtectProc=invisible
ProcSubset=pid
LockPersonality=yes
MemoryDenyWriteExecute=yes
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@privileged @resources @mount @reboot @swap @clock @cpu-emulation @debug @module @obsolete @raw-io
ReadWritePaths=${REMOTE_DIR}/data
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

mkdir -p /var/cache/nginx/ofm
chown -R www-data:www-data /var/cache/nginx/ofm || true


cat >/etc/nginx/snippets/uniknect-probe-security.conf <<'EOF'
server_tokens off;
add_header X-Content-Type-Options "nosniff" always;
add_header X-Frame-Options "DENY" always;
add_header Referrer-Policy "no-referrer" always;
add_header Permissions-Policy "geolocation=(self), camera=(), microphone=()" always;
location ~ /\.(?!well-known/) { deny all; return 404; }
EOF

if [ "$HAS_CERT" -eq 1 ]; then
cat >/etc/nginx/sites-available/quectel-probe <<EOF
proxy_cache_path /var/cache/nginx/ofm levels=1:2 keys_zone=ofm_cache:32m max_size=512m inactive=7d use_temp_path=off;
limit_req_zone \$binary_remote_addr zone=uniknect_probe_api:10m rate=10r/s;
limit_req_zone \$binary_remote_addr zone=uniknect_probe_tile:10m rate=30r/s;
limit_conn_zone \$binary_remote_addr zone=uniknect_probe_conn:10m;

# 兜底黑洞：直接访问裸 IP 或未知 Host/SNI 时静默丢弃，避免证书与业务探测
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;

    location ^~ /.well-known/acme-challenge/ {
        root /var/www/html;
    }

    location / {
        return 444;
    }
}

server {
    listen 443 ssl default_server;
    listen [::]:443 ssl default_server;
    server_name _;
    ssl_reject_handshake on;
}

server {
    listen 80;
    listen [::]:80;
    server_name ${HTTPS_DOMAIN};

    location ^~ /.well-known/acme-challenge/ {
        root /var/www/html;
    }

    location / {
        return 301 https://${HTTPS_DOMAIN}\$request_uri;
    }
}

server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;
    server_name ${HTTPS_DOMAIN};

    ssl_certificate ${CERT_DIR}/fullchain.pem;
    ssl_certificate_key ${CERT_DIR}/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_prefer_server_ciphers off;
    ssl_session_tickets off;
    ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305;
    ssl_session_cache shared:SSL:10m;
    ssl_session_timeout 1d;
    include /etc/nginx/snippets/uniknect-probe-security.conf;
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;

    client_max_body_size 1m;
    client_body_timeout 10s;
    client_header_timeout 10s;
    send_timeout 15s;
    limit_conn uniknect_probe_conn 30;
    limit_req_status 429;
    limit_conn_status 429;
    gzip on;
    gzip_comp_level 6;
    gzip_min_length 512;
    gzip_proxied any;
    gzip_vary on;
    gzip_types text/plain text/css application/javascript text/javascript application/json application/geo+json application/x-protobuf application/octet-stream image/svg+xml;

    location ^~ /.well-known/acme-challenge/ {
        root /var/www/html;
    }

    # 默认不对外暴露 WebSocket MQTT，避免绕过 HTTP 鉴权
    location ^~ /mqtt {
        return 404;
    }

    location /vendor/ {
        alias ${REMOTE_DIR}/web/vendor/;
        expires 30d;
        add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
        add_header X-Content-Type-Options "nosniff" always;
        add_header Cache-Control "public, immutable";
    }

    # 真矢量瓦片(OpenFreeMap) 反向代理与 7 天磁盘缓存（仅限同源读取，防第三方盗链）
    location /vec-ofm/ {
        limit_req zone=uniknect_probe_tile burst=60 nodelay;
        proxy_pass https://tiles.openfreemap.org/;
        proxy_ssl_server_name on;
        proxy_set_header Host tiles.openfreemap.org;
        proxy_set_header Accept-Encoding "";
        proxy_cache ofm_cache;
        proxy_cache_valid 200 7d;
        proxy_cache_valid 404 10m;
        proxy_cache_use_stale error timeout updating http_500 http_502 http_503 http_504;
        sub_filter_once off;
        sub_filter_types application/json text/plain;
        sub_filter "https://tiles.openfreemap.org" "\$scheme://\$host/vec-ofm";
        proxy_hide_header Access-Control-Allow-Origin;
        add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
        add_header Access-Control-Allow-Origin "https://${HTTPS_DOMAIN}" always;
        add_header X-Cache-Status \$upstream_cache_status;
        expires 7d;
    }

    location / {
        limit_req zone=uniknect_probe_api burst=25 nodelay;
        proxy_pass http://127.0.0.1:8088;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }
}
EOF
else
cat >/etc/nginx/sites-available/quectel-probe <<EOF
limit_req_zone \$binary_remote_addr zone=uniknect_probe_api:10m rate=10r/s;
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;
    include /etc/nginx/snippets/uniknect-probe-security.conf;

    client_max_body_size 1m;
    client_body_timeout 10s;
    client_header_timeout 10s;
    gzip on;
    gzip_comp_level 6;
    gzip_min_length 1024;
    gzip_proxied any;
    gzip_vary on;
    gzip_types text/plain text/css application/javascript text/javascript application/json application/geo+json;

    location ^~ /.well-known/acme-challenge/ {
        root /var/www/html;
    }

    location ^~ /mqtt {
        return 404;
    }

    location /vendor/ {
        alias ${REMOTE_DIR}/web/vendor/;
        expires 30d;
        add_header Cache-Control "public, immutable";
    }

    location / {
        limit_req zone=uniknect_probe_api burst=25 nodelay;
        proxy_pass http://127.0.0.1:8088;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    }
}
EOF
fi

rm -f /etc/nginx/sites-enabled/default
ln -sf /etc/nginx/sites-available/quectel-probe /etc/nginx/sites-enabled/quectel-probe

nginx -t
systemctl daemon-reload
systemctl enable --now mosquitto quectel-probe nginx
systemctl restart quectel-probe nginx

sleep 1.5
# 与服务使用相同的环境文件和运行账号；令牌只存在于进程内存中。
systemd-run --quiet --wait --pipe --collect --uid=uniknect-probe \
  -p EnvironmentFile=/etc/uniknect/probe.env /usr/bin/python3 -c '
import sys, urllib.request
sys.path.insert(0, sys.argv[1] + "/server")
try:
    import security
    token = security.load_admin_token()
    if not token:
        raise ValueError()
    request = urllib.request.Request("http://127.0.0.1:8088/api/health", headers={"X-Admin-Token": token})
    with urllib.request.urlopen(request, timeout=5) as response:
        print(response.read().decode("utf-8"))
except Exception:
    print("[ERROR] 后端健康检查失败，请检查服务状态与令牌配置", file=sys.stderr)
    sys.exit(1)
' "$REMOTE_DIR"
echo ""
ss -tlnp | grep -E ":80 |:443 |:8088 |:1883 |:8083 " || true
REMOTE_EOF

echo ""
echo "=== 云端部署完成 ==="
echo "  HTTPS 看板 (iOS/安卓定位推荐): https://${HTTPS_DOMAIN}"
echo "  HTTP 自动跳转入口:             http://${PUBLIC_IP}"
echo "  手机单文件离线版下载:          https://${HTTPS_DOMAIN}/mobile_standalone.html"
echo "  私有 MQTT Broker (开发板4G):   ${PUBLIC_IP}:1883"
echo "  MQTT WSS 安全直连:             wss://${HTTPS_DOMAIN}/mqtt"
