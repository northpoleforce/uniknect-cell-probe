# 自建云服务器与 HTTPS 部署指南

如果只在电脑本地试跑，用 `./scripts/start_dashboard.sh` 就够了。但只要想带着板子出门、随时掏出手机看实时信号热力图，并正常调用手机的 GPS 定位按钮，就需要一台公网 Linux 主机配好 HTTPS 和私有 MQTT Broker。

iOS Safari 和安卓 Chrome 都会拦截非 HTTPS 网页的 Geolocation 定位请求，HTTPS 页面也无法连明文 `ws://`。因此下面这套部署方案直接把 Nginx 443 HTTPS、Mosquitto WSS 代理和 OpenFreeMap 真矢量瓦片 7 天本地缓存一次性配齐。

文中的 `203.0.113.10` 和 `203-0-113-10.sslip.io` 均为文档示例地址，实操时替换成你自己的公网 IP 或域名。

## 1. 准备工作

1. 一台公网 Linux VPS（Debian 12/13 或 Ubuntu 22.04/24.04，1 核 1 GB 内存即够用）。
2. 云厂商安全组放行端口：
   - `22`（SSH 运维）
   - `80`（HTTP 自动跳转 HTTPS 与 Let's Encrypt 证书续签验证）
   - `443`（HTTPS 看板与 WSS `/mqtt`）
   - `1883`（开发板 4G 直连私有 MQTT Broker；如计划启用账密认证，见第 6 节）
3. 本机已配置到服务器的免密 SSH 登录（例如在 `~/.ssh/config` 中配置别名 `my-vps`）：

```bash
ssh-copy-id root@203.0.113.10
```

如果手头没有已备案域名，可以直接用免配置的通配域名服务 `sslip.io`：把公网 IP 里的点换成短横线，比如 `203.0.113.10` 对应 `203-0-113-10.sslip.io`，它会自动解析回你的服务器 IP，且支持 Let's Encrypt 免费签发正式证书。

## 2. 服务器端安装基础组件

SSH 登录到云服务器后，安装 Python、Nginx、Mosquitto 和 Certbot：

```bash
apt update
apt install -y python3 nginx mosquitto certbot
```

配置 Mosquitto 同时监听 4G 设备用的 TCP `1883` 和供本机 Nginx 反代用的 WebSocket `127.0.0.1:8083`：

```bash
cat >/etc/mosquitto/conf.d/quectel-probe.conf <<'EOF'
listener 1883 0.0.0.0
allow_anonymous true

listener 8083 127.0.0.1
protocol websockets
allow_anonymous true
EOF

systemctl enable --now mosquitto
systemctl restart mosquitto
```

如果准备长期公网运行，建议在跑通后给 Mosquitto 配置用户名和密码（`mosquitto_passwd`），再同步填入板载 `micropython/cell_probe/config.py` 的 `MQTT_USER` 与 `MQTT_PASSWORD`。

## 3. 首次部署 HTTP 服务并申请 HTTPS 证书

先在本地电脑执行一次一键部署脚本（此时服务器上还没有证书，脚本会自动以 HTTP 80 端口启动服务）：

```bash
./scripts/deploy_cloud.sh my-vps 203.0.113.10 203-0-113-10.sslip.io
```

脚本会完成以下操作：
- 重新打包最新的 `web/mobile_standalone.html`
- 通过 `rsync` 同步 `server/`、`web/` 与 `micropython/cell_probe/geo.py` 到 `/opt/quectel-probe`
- 写入 `systemd` 服务 `quectel-probe.service`（开机自启，数据库持久化在 `/opt/quectel-probe/data/probe_data.db`）
- 写入 Nginx 配置并重载服务

接着在云服务器上用 Certbot 申请免费 Let's Encrypt 证书：

```bash
mkdir -p /var/www/html
certbot certonly --webroot -w /var/www/html \
  -d 203-0-113-10.sslip.io \
  --non-interactive --agree-tos -m you@example.com
```

证书签发成功后，回到本地再跑一遍同样的部署命令：

```bash
./scripts/deploy_cloud.sh my-vps 203.0.113.10 203-0-113-10.sslip.io
```

脚本检测到 `/etc/letsencrypt/live/<domain>/fullchain.pem` 已存在，就会自动切换到完整的 HTTPS 配置：
- 80 端口保留 `/.well-known/acme-challenge/` 供自动续签，其余请求 302 跳转 HTTPS
- 443 端口开启 TLS 1.2/1.3、HTTP/2 与 Gzip 压缩
- `/vendor/` 开启 30 天强缓存
- `/vec-ofm/` 反向代理 OpenFreeMap 真矢量瓦片并做 7 天磁盘缓存（`/var/cache/nginx/ofm`），同时改写样式 JSON 里的瓦片源地址，确保国内网络放大到 Z22 依然秒开
- `/mqtt` 升级 WebSocket 反代到 `127.0.0.1:8083`

## 4. 把开发板指向你的云服务器

打开 [micropython/cell_probe/config.py](../micropython/cell_probe/config.py)，修改 Broker 地址：

```python
MQTT_BROKER = "203.0.113.10"
MQTT_PORT = 1883
```

重新刷入开发板：

```bash
./scripts/flash_and_run.sh /dev/ttyACM0
```

如果你还想让下载到手机本地的 `web/mobile_standalone.html` 默认也直连你的服务器，可以在运行 `deploy_cloud.sh` 前，把 `web/index.html` 中 `const CLOUD_HTTPS_ORIGIN = "";` 改为你的域名（例如 `"https://203-0-113-10.sslip.io"`）。

## 5. 线上验收检查

在本地电脑或手机验证四个关键接口：

```bash
# 1. 检查 HTTP 自动跳转 HTTPS
curl -I http://203.0.113.10/

# 2. 检查 HTTPS 看板健康接口与 MQTT 连接状态
curl -fsS https://203-0-113-10.sslip.io/api/health

# 3. 检查真矢量样式代理缓存（连续请求两次，第二次 X-Cache-Status 应为 HIT）
curl -sI https://203-0-113-10.sslip.io/vec-ofm/styles/liberty | grep -i x-cache-status
```

用手机浏览器打开 `https://203-0-113-10.sslip.io`，点击地图右上角的定位按钮，确认能正常弹出定位授权提示并在地图上定位到当前位置。

## 6. 日常运维常用命令

```bash
# 查看后端运行日志
ssh my-vps "journalctl -u quectel-probe -f -n 100"

# 重启探针后端服务
ssh my-vps "systemctl restart quectel-probe"

# 检查证书自动续签定时器状态
ssh my-vps "systemctl list-timers | grep certbot"

# 备份云端 SQLite 数据库到本地（使用 sqlite3 .backup 避免锁冲突）
ssh my-vps "sqlite3 /opt/quectel-probe/data/probe_data.db '.backup /tmp/probe_backup.db'"
scp my-vps:/tmp/probe_backup.db ./probe_backup.db
```
