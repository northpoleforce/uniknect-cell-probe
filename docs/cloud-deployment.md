# 自建云服务器、MQTTS 8883 与 Cloudflare 藏源部署指南

只在电脑上调试时，用 `./scripts/start_dashboard.sh --no-mqtt --serial` 就够了。如果要带着开发板出门、随时用手机看实时热力图，并正常调用 iOS/安卓浏览器的 GPS 定位按钮，就需要一台公网 Linux 主机配合 HTTPS 和加密认证的私有 MQTT Broker。

本文中的 `203.0.113.10`、`probe.example.com` 和 `mqtt-ingest.example.com` 均为 RFC 5737 / 示例占位地址，实际操作时请替换为你自己的服务器 IP 和域名。

## 1. 准备工作与云防火墙规划

1. 一台公网 Linux VPS（Debian 12/13 或 Ubuntu 22.04/24.04，1 核 1 GB 内存即够用）。
2. 云厂商防火墙仅放行必要端口，关闭一切冗余端口：
   - `22`（SSH 运维，建议禁用密码登录、仅允许公钥，并启用 `fail2ban`）
   - `80`（仅用于 HTTP 301 跳转 HTTPS 与 ACME 证书验证）
   - `443`（HTTPS 看板与 `/vec-ofm/` 矢量瓦片缓存）
   - `8883`（MQTTS TLS 1.2/1.3 加密上报；**不要把明文 1883 或匿名 WebSocket 暴露到公网**）
3. 准备两个独立的域名记录：
   - Web 看板域名：`probe.example.com`（若后续套 Cloudflare 藏源，开启代理小黄云）
   - 4G 设备 MQTTS 专用子域：建议使用高随机不可猜名称，如 `mqtt-ingest.example.com`（**保持仅 DNS 直连，不走 HTTP 代理**，确保 4G 模组连 `8883` 不中断）
4. 本机配好免密 SSH 登录别名（例如 `~/.ssh/config` 中配置 `my-vps`）。

## 2. 安装基础组件与配置 MQTTS 8883 双密码隔离

SSH 登录云服务器后安装基础组件：

```bash
apt update
apt install -y python3 nginx mosquitto certbot fail2ban unattended-upgrades
```

### 2.1 为设备域名和看板域名签发 Let's Encrypt 证书

```bash
mkdir -p /var/www/html
certbot certonly --webroot -w /var/www/html -d probe.example.com --non-interactive --agree-tos -m you@example.com
certbot certonly --webroot -w /var/www/html -d mqtt-ingest.example.com --non-interactive --agree-tos -m you@example.com
```

将设备子域的证书复制到 Mosquitto 专用目录，并创建 Certbot 续签 hook（`/etc/letsencrypt/renewal-hooks/deploy/01-mosquitto-probe-tls.sh`）以便 90 天自动续签后重载：

```bash
install -d -o mosquitto -g mosquitto -m 750 /etc/mosquitto/certs
cp /etc/letsencrypt/live/mqtt-ingest.example.com/fullchain.pem /etc/mosquitto/certs/fullchain.pem
cp /etc/letsencrypt/live/mqtt-ingest.example.com/privkey.pem /etc/mosquitto/certs/privkey.pem
chown mosquitto:mosquitto /etc/mosquitto/certs/*
chmod 644 /etc/mosquitto/certs/fullchain.pem
chmod 600 /etc/mosquitto/certs/privkey.pem
```

### 2.2 拆分公网设备密码与本机后端密码，配置最小主题 ACL

使用两个独立密码文件把公网 `8883` 与本机回环 `1884` 彻底隔开：公网 `8883` 只允许设备账号登录，本机 `1884` 只允许汇聚后端登录，互不越界。

```bash
# 分别生成设备账号 probe_01 与后端账号 probe_srv 的随机密码
mosquitto_passwd -c /etc/mosquitto/passwd_public probe_01
mosquitto_passwd -c /etc/mosquitto/passwd_local probe_srv
chown mosquitto:mosquitto /etc/mosquitto/passwd_public /etc/mosquitto/passwd_local
chmod 600 /etc/mosquitto/passwd_public /etc/mosquitto/passwd_local
```

写入 `/etc/mosquitto/acl`（`chmod 600`，属主 `mosquitto:mosquitto`）：

```text
user probe_01
topic write uniknect/cell_probe/probe_01/telemetry
topic write uniknect/cell_probe/probe_01/status
topic read uniknect/cell_probe/probe_01/cmd

user probe_srv
topic read uniknect/cell_probe/+/telemetry
topic read uniknect/cell_probe/+/status
```

写入 `/etc/mosquitto/conf.d/quectel-probe.conf` 并重启 Mosquitto：

```text
per_listener_settings true
connection_messages true
log_timestamp true

# 公网唯一入口：MQTTS TLS 1.2/1.3 + 仅设备账号 + 最小主题 ACL
listener 8883 0.0.0.0
cafile /etc/ssl/certs/ca-certificates.crt
certfile /etc/mosquitto/certs/fullchain.pem
keyfile /etc/mosquitto/certs/privkey.pem
tls_version tlsv1.2
allow_anonymous false
password_file /etc/mosquitto/passwd_public
acl_file /etc/mosquitto/acl
max_connections 64
message_size_limit 16384
max_inflight_messages 20

# 本机探针后端专属认证回环口
listener 1884 127.0.0.1
allow_anonymous false
password_file /etc/mosquitto/passwd_local
acl_file /etc/mosquitto/acl
```

## 3. 配置后端环境文件（令牌、MQTT 凭据与可选公开大偏移）

在云服务器上以 root 身份创建 `/etc/uniknect/probe.env`（`chmod 600`，不要提交或分享），管理令牌建议用 `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'` 生成：

```text
UNIKNECT_ADMIN_TOKEN=替换为生成的32字节随机令牌
UNIKNECT_REQUIRE_TOKEN=1
UNIKNECT_PUBLIC_ORIGIN=https://probe.example.com
UNIKNECT_MQTT_USER=probe_srv
UNIKNECT_MQTT_PASSWORD=替换为上面生成的probe_srv密码
```

`UNIKNECT_PUBLIC_ORIGIN` 支持用英文逗号列出多个允许的严格 `http(s)` 来源（不含路径与末尾斜杠）。

### 可选：开启公开只读展示与统一坐标大偏移

如果想把看板链接放到技术文章或个人主页上供读者体验，可以在 `/etc/uniknect/probe.env` 中追加以下三行（必须同时配置 `UNIKNECT_ADMIN_TOKEN`，否则后端拒绝启动）：

```text
UNIKNECT_PUBLIC_READONLY=1
UNIKNECT_PUBLIC_OFFSET_LAT=5.5
UNIKNECT_PUBLIC_OFFSET_LON=-3.25
```

开启后服务端自动按身份返回不同数据：
- **匿名访客**：仅放行 `/api/health`、`/api/stats`、`/api/recent`、`/api/points`、`/api/grid`、`/api/alerts` 六个只读展示接口。所有 WGS-84 经纬度会叠加统一偏移并重算 GCJ-02 坐标，基站标识（`cell_id`、`pci`、`earfcn`、`band`）全部清零，同时隐藏 `pid`、网卡地址与 `mqtt_topic`。`/api/export.csv`、`/api/export.geojson` 及一切 `POST` 写接口仍返回 `401`。
- **管理员**：点击网页顶栏「管理员解锁」并在 HTTPS 下输入令牌，即可在当前标签页切回未偏移的真实坐标、查看基站详情并执行导出或清空操作。
- **隐私边界**：生产环境偏移常数等同于位置密钥，绝不要写进公开仓库或文档；纯平移会保留长距离道路折线的几何形状，因此外带长距离路测用于公开演示时，建议避开私密住宅或办公楼门口，在公园或公开道路起止。

## 4. 一键部署后端、低权限沙箱与 Nginx

在本地电脑执行一键部署脚本（通过 `PROBE_MQTT_PORT=1884` 指向认证回环口）：

```bash
PROBE_MQTT_PORT=1884 ./scripts/deploy_cloud.sh my-vps 203.0.113.10 probe.example.com
```

脚本会自动完成：
- 重新构建并校验 `web/mobile_standalone.html`
- 部署前验证 `/etc/uniknect/probe.env` 中的令牌有效且无非法换行
- 通过 `rsync` 同步 `server/`、`web/` 与 `micropython/cell_probe/geo.py` 到 `/opt/quectel-probe`
- 以低权限无登录账号 `uniknect-probe` 托管 `quectel-probe.service`，仅绑定 `127.0.0.1:8088`，启用 `UMask=0077`、`CapabilityBoundingSet=`、`PrivateUsers=yes`、`MemoryDenyWriteExecute=yes`、`SystemCallFilter=@system-service` 等全套 systemd 沙箱
- 写入加固版 Nginx 配置：裸 IP 与未知 SNI 在 443 直接 `ssl_reject_handshake on;`、80 返回 `444`；关闭 `/mqtt` 匿名 WebSocket；`/vendor/` 30 天强缓存；`/vec-ofm/` 矢量瓦片 7 天磁盘缓存且收紧单域 CORS 防第三方盗刷；附带接口速率限制与 1 年 HSTS

## 5. 可选进阶：前置 Cloudflare 藏源、WAF 与源站 mTLS 防绕过

如果希望进一步隐藏服务器源站 IP、获得免费无限量 L3/L4/L7 抗 DDoS 与边缘 WAF，可以把域名 NS 托管到 Cloudflare Free，并做好以下配置：

1. **DNS 代理分离**：`probe.example.com` 开启小黄云（Proxied）；开发板专用 `mqtt-ingest.example.com` 保持灰云（DNS Only）。
2. **Cloudflare 边缘安全**：SSL/TLS 选 `Full (strict)`，打开 `Always Use HTTPS`、`Min TLS 1.2`、`TLS 1.3`、`HSTS`、**`Authenticated Origin Pulls`（区域托管级 `tls_client_auth = on`）** 与 **DNSSEC**，按需配置边缘自定义 WAF（拦截 `/.env`、`/.git`、路径遍历、异常 HTTP 方法与隔离路径）和边缘 Rate Limiting。
3. **源站 Nginx 强制 mTLS 锁源（防绕过 CDN 直打源站 IP）**：
   - 下载官方 `https://developers.cloudflare.com/ssl/static/authenticated_origin_pull_ca.pem` 放到 `/etc/nginx/certs/cloudflare-origin-pull-ca.pem`；
   - 在 `probe.example.com` 的 443 块中加入 `ssl_client_certificate /etc/nginx/certs/cloudflare-origin-pull-ca.pem;`、`ssl_verify_client on;` 与 `ssl_verify_depth 2;`（Debian 13 + OpenSSL 3.5 请保持现代 AEAD `ssl_ciphers` 并设 `ssl_prefer_server_ciphers off; ssl_session_tickets off;`）；
   - 将 Cloudflare 官方 IPv4/IPv6 CIDR 写入 `/etc/nginx/conf.d/00-cloudflare-realip.conf`（`real_ip_header CF-Connecting-IP; real_ip_recursive on;`），确保限流与日志还原真实访客 IP，并把 Cloudflare 网段加入 `fail2ban` 的 `ignoreip` 白名单避免误封节点。

## 6. 配置开发板直连 MQTTS 8883

把仓库中的 [micropython/cell_probe/secrets_local.example.py](../micropython/cell_probe/secrets_local.example.py) 复制为 `micropython/cell_probe/secrets_local.py`（已被 `.gitignore` 忽略），填入你的设备专属子域和 `probe_01` 密码，然后刷入开发板：

```bash
./scripts/flash_and_run.sh /dev/ttyACM0
```

刷机工具会把 `secrets_local.py` 和内置的 Let's Encrypt 根证书 `isrg_ca.pem`（优先匹配轻量 ECDSA `ISRG Root X2`，兼顾 `ISRG Root X1`）一并校验写入 `/flash`。

## 7. 线上验收与日常运维

```bash
# 1. 检查公开健康状态或管理员认证接口
curl -fsS https://probe.example.com/api/health
curl -fsS -H "X-Admin-Token: $UNIKNECT_ADMIN_TOKEN" https://probe.example.com/api/health

# 2. 检查真矢量样式代理缓存与单域 CORS
curl -sI -A "Mozilla/5.0" https://probe.example.com/vec-ofm/styles/liberty | grep -iE "x-cache-status|access-control-allow-origin"

# 3. 检查裸 IP 直扫 443 拒握手（应报错而不返回证书）
openssl s_client -connect 203.0.113.10:443 </dev/null

# 4. 查看后端日志与备份数据库（使用 sqlite3 .backup 避免 WAL 锁冲突）
ssh my-vps "journalctl -u quectel-probe -f -n 100"
ssh my-vps "sqlite3 /opt/quectel-probe/data/probe_data.db '.backup /tmp/probe_backup.db'"
scp my-vps:/tmp/probe_backup.db ./probe_backup.db
```
