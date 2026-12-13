# 自建云服务器与 HTTPS 部署指南

> **安全风险：**采样、轨迹和导出等 API 包含敏感位置数据；反向代理或远程访问必须配置管理令牌和 HTTPS。默认公共 MQTT 使用明文连接，云部署中的匿名监听也可能让他人读取或伪造数据。请只在隔离环境中使用；部署前须为 MQTT 配置认证、主题权限和加密通道。

如果只在电脑本地试跑，用 `./scripts/start_dashboard.sh` 就够了。但只要想带着板子出门、随时掏出手机看实时信号热力图，并正常调用手机的 GPS 定位按钮，就需要一台公网 Linux 主机配好 HTTPS 和私有 MQTT Broker。

iOS Safari 和安卓 Chrome 都会拦截非 HTTPS 网页的 Geolocation 定位请求，HTTPS 页面也无法连明文 `ws://`。因此下面这套部署方案直接把 Nginx 443 HTTPS、Mosquitto WSS 代理和 OpenFreeMap 真矢量瓦片 7 天本地缓存一次性配齐。

文中的 `203.0.113.10` 和 `203-0-113-10.sslip.io` 均为文档示例地址，实操时替换成你自己的公网 IP 或域名。

## 1. 准备工作

1. 一台公网 Linux VPS（Debian 12/13 或 Ubuntu 22.04/24.04，1 核 1 GB 内存即够用）。
2. 云厂商安全组放行端口：
   - `22`（SSH 运维）
   - `80`（HTTP 自动跳转 HTTPS 与 Let's Encrypt 证书续签验证）
   - `443`（HTTPS 看板与 WSS `/mqtt`）
   - MQTT 端口仅向经过授权的设备网络开放；不要将匿名或明文监听直接暴露到公网。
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

为 MQTT 配置独立设备凭据、主题 ACL 和加密传输，浏览器访问也需要鉴权。现有设备端和部署脚本尚未提供经过验证的完整加密方案，不应直接接入公网；在完成适配和端到端验证前，仅在隔离测试网络使用模拟数据。不要运行尚未完成审查的 `scripts/harden_mosquitto.sh`。

## API 令牌与反向代理配置

在服务器以 root 身份先创建 `/etc/uniknect/probe.env`（systemd 读取；不要提交或分享），将示例值替换为用 `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'` 生成的随机值：

```text
UNIKNECT_ADMIN_TOKEN=替换为生成的随机令牌
UNIKNECT_PUBLIC_ORIGIN=https://203-0-113-10.sslip.io
```

执行 `chmod 600 /etc/uniknect/probe.env`，确保 URL 为浏览器使用的准确 scheme、主机和端口，不带路径或末尾斜杠。每次更改后重启服务。部署脚本启用 `UNIKNECT_REQUIRE_TOKEN=1`，缺少令牌时后端拒绝启动；通过其他方式部署反代时也应设置此项，并且只允许代理访问后端端口。不要依赖代理头判定客户端身份，也不要用 HTTP 传输真实令牌或数据。初次申请证书的 HTTP 阶段只用于 ACME，不要登录或传输敏感数据。

部署脚本会在同步文件和重启服务前检查令牌，并在重启后使用同一配置认证健康检查。如果使用 `UNIKNECT_ADMIN_TOKEN_FILE`，该文件还必须可由 `uniknect-probe` 服务账号读取；不要把凭据加入命令行。浏览器 MQTT 账号或密码只能通过 `wss://` 发送，地址中不得包含账号密码。

所有 API 默认（包括健康、统计、轨迹、告警和导出）都需要令牌；网页访问 HTTPS 地址后输入令牌，令牌保存在当前标签页。其他客户端用 `X-Admin-Token` 或 Bearer 请求头，不要把令牌放在 URL 中。浏览器请求的 Origin 必须与 `UNIKNECT_PUBLIC_ORIGIN` 一致（支持用英文逗号配置多个允许来源，例如 `https://probe.example.com,https://alt.example.com`）。修改令牌会使旧标签页失效。此方案使用共享管理员令牌，没有用户级权限、速率限制或令牌撤销列表；它不保护 MQTT、公共静态页面、本机用户或已经获得令牌的脚本。地图第三方资源和 MQTT 也需要独立审查。

### 可选：公开只读展示与位置大偏移

如果需要对外公开只读演示页（例如挂在技术博客或评测文档里），可以在 `/etc/uniknect/probe.env` 中额外开启公开只读展示与统一坐标偏移（必须同时配置 `UNIKNECT_ADMIN_TOKEN`，否则后端拒绝启动）：

```text
UNIKNECT_PUBLIC_READONLY=1
UNIKNECT_PUBLIC_OFFSET_LAT=5.5
UNIKNECT_PUBLIC_OFFSET_LON=-3.25
```

开启后服务端会自动按身份分级返回数据：
- **匿名访客**：仅放行 `/api/health`、`/api/stats`、`/api/recent`、`/api/points`、`/api/grid`、`/api/alerts` 六个只读展示接口。所有经纬度都会叠加同一组整体偏移并重新计算 GCJ-02 坐标，同时清零 `cell_id`、`pci`、`earfcn`、`band`（避免通过基站数据库反查真实位置），隐藏 `pid`、网卡地址与 `mqtt_topic`。`/api/export.csv`、`/api/export.geojson` 及所有 `POST` 写接口仍返回 `401`。
- **管理员**：在网页顶栏点击「管理员解锁」并在 HTTPS 下输入 `UNIKNECT_ADMIN_TOKEN` 后，即可查看未偏移的真实坐标、真实基站小区信息并执行导出或清空操作。
- **隐私边界提示**：偏移量本身属于服务端私密配置，不要提交到公开仓库；纯粹的整体平移会保留道路轨迹的几何形状，适合定点或小范围采样展示，长距离城市路测仍建议使用模拟数据或人工脱敏路段。另外，同机暴露匿名 MQTT（如 1883 端口）会让外部绕过 Web 层直接读取原始遥测，公网展示前请务必收紧 MQTT 访问控制。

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
curl -fsS -H "X-Admin-Token: $UNIKNECT_ADMIN_TOKEN" https://203-0-113-10.sslip.io/api/health  # 在安全环境中先设置令牌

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
