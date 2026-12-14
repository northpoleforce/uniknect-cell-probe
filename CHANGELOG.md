# 更新日志

本文件记录项目的版本发布与关键工程改动。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

## [1.3.1] - 2026-12-14

### 户外充电宝冷启动、HTTP 校时与 UFS 检索修复

- 调整设备端启动顺序（`cell_probe.py`、`probe_sensors.py`、`main.py`）：开机第一时间初始化 ST7735 屏幕清黑底并分阶段显示进度（`Init 4G -> Sync RTC -> Storage -> GNSS`），再带冷启动等待重试地执行 `net.init()`，解决充电宝冷上电时 EC200U 尚未就绪导致白屏卡死的问题。
- 新增 `geo.parse_http_date()` 与 `geo.sync_clock_via_http()`，4G 注网后立即通过纯 ASCII HTTP `HEAD` 响应 `Date` 头校准 STM32 RTC，根治断电重启后 RTC 退回 2015 年导致 MQTTS 8883 报 `certificate validity starts in the future` 的问题。
- 修复 `storage.py` 受 EC200U `File.listdir("*")` 7 条截断限制的隐患：改用精确文件名 `File.listdir(path)` 查询大小并新增 UFS 低空间自动轮转保护。
- 补充对应回归单元测试（累计 40 项 `pytest` 全通过），并在 `docs/portable-field-guide.md` 与 `docs/troubleshooting.md` 补全 NUCLEO `JP1` / `E5V` 户外双路供电接线与排错说明。

## [1.3.0] - 2026-12-13

### 端到端加密、部署加固与文档重构

- 设备端固件（`micropython/cell_probe/cell_probe.py`、`config.py`）新增 MQTTS TLS 8883 强证书校验（`tls.CERT_REQUIRED`）支持，内置 Let's Encrypt 公共根证书 `isrg_ca.pem`（优先匹配轻量 ECDSA `ISRG Root X2` 加速 Cortex-M4 握手，保留 `ISRG Root X1` 兜底）；新增本地覆盖模板 `secrets_local.example.py`（自动排除在 Git 与刷机脚本之外）；默认禁用远程 `clear_trip` 指令。
- `tools/deploy_probe.py` 支持同步刷入 `.pem` 根证书文件并跳过 `*.example.py` 模板。
- `scripts/deploy_cloud.sh` 全面升级：补齐 `UMask=0077`、`CapabilityBoundingSet=`、`PrivateUsers=yes`、`MemoryDenyWriteExecute=yes`、`SystemCallFilter=@system-service` 等完整 systemd 沙箱；Nginx 新增裸 IP/未知 SNI `ssl_reject_handshake on` 与 `444` 黑洞、移除默认 `/mqtt` 匿名 WebSocket、收敛 `/vec-ofm/` 为单域 CORS、保留 443 ACME 续签路径；移除已废弃的 `scripts/harden_mosquitto.sh`。
- 新增 2 项安全回归测试（累计 39 项 `pytest` 全通过）。
- 全量更新根目录 `README.md` 与 `docs/` 下全部 7 篇文档，补充在线只读脱敏演示入口、MQTTS 8883 双密码隔离、Cloudflare 藏源与源站 mTLS 防绕过实战及 2 条新工程排错记录。

## [1.2.0] - 2026-12-13

### 新增与安全分级

- `server/security.py` 与 `server/app.py` 新增可选的公开只读展示模式（`UNIKNECT_PUBLIC_READONLY=1`）及统一坐标偏移（`UNIKNECT_PUBLIC_OFFSET_LAT` / `UNIKNECT_PUBLIC_OFFSET_LON`），默认关闭；开启时强制要求配置管理令牌，匿名访客仅可访问脱敏只读展示接口，基站标识（`cell_id`/`pci`/`earfcn`/`band`）与内部信息自动清零，导出及全部写接口继续严格 `401` 拦截。
- `UNIKNECT_PUBLIC_ORIGIN` 支持英文逗号分隔的多源白名单配置。
- `web/index.html` 与 `web/mobile_standalone.html` 顶栏新增公开只读提示条与「管理员解锁 / 退出管理」一键切换，避免将偏移展示坐标写入本地缓存。
- `tests/test_api_security.py` 新增公开只读偏移、基站脱敏、多 Origin 白名单与写/导出拦截集成测试。

## [1.1.0] - 2026-12-11

### 安全与部署加固

- 新增 `server/security.py`：支持 `UNIKNECT_ADMIN_TOKEN` / `UNIKNECT_ADMIN_TOKEN_FILE` 管理令牌认证、同源与 `Sec-Fetch-Site` 校验、反代识别、CSP 与安全响应头；移除通配 CORS 响应头并将 `OPTIONS` 收紧为 `405`。
- 服务端与浏览器直连 MQTT 增加标准主题设备身份一致性校验；浏览器端 MQTT 凭据要求仅通过 `wss://` 发送，并对展示的子网 URL 增加 `http:`/`https:` 协议白名单，同步重建 `web/mobile_standalone.html`。
- `tools/serial_bridge.py` 与 `scripts/start_dashboard.sh` 支持管理令牌认证并禁止向非回环明文 HTTP 地址发送令牌。
- `scripts/deploy_cloud.sh` 引入专用低权限 systemd 账号与沙箱限制、Nginx 限流与安全头、部署前令牌预检及认证健康检查。
- 新增 `tests/test_api_security.py`、`tests/test_cloud_deploy_security.py` 与 `tests/test_write_clients.py`，并全量接入 `scripts/verify_acceptance.sh` 与 GitHub Actions CI。

## [1.0.0] - 2026-12-11

首次作为独立开源仓库发布，覆盖设备端固件、零依赖 Python 后端、Web 热力图看板、外场独立工具与全套文档。

### 新增

- 设备端 MicroPython 固件（`micropython/cell_probe/`）：支持 EC200U RSRP/SINR 采样、GNSS 定位、WGS-84 到 GCJ-02 坐标纠偏、LIS2DH12 运动自适应调频（2s/10s）、AHT20 温湿度与光敏采样，以及可选 1.8 寸 ST7735 屏幕刷新。
- 双轨本地存储（`storage.py`）：支持 TF 卡优先、无卡自动降级 UFS；同时维护断网补传队列 `probe_q.jsonl` 与完整行程日志 `trip_log.jsonl`，并规避 EC200U 追加写偏移置零问题。
- 汇聚后端（`server/`）：纯 Python 标准库实现 HTTP 服务、SQLite WAL 持久化、可调粒度地理网格聚合、连续弱信号告警、CSV/GeoJSON 导出与轻量级 MQTT 3.1.1 客户端。
- 交互看板（`web/`）：内置 Leaflet 与 MapLibre GL 静态库，支持高德中文底图、高德卫星和 Z22 真矢量底图；提供手机横竖屏自适应布局、iOS/安卓定位按钮与远程 MQTT 指令面板。
- 手机单文件直连版（`web/mobile_standalone.html`）与构建脚本（`tools/build_standalone_web.py`），支持脱离电脑和后端直接通过 WSS 接收实时点位并远程拉取板载历史行程。
- 宿主机工具与一键脚本（`tools/`、`scripts/`）：Raw REPL 128 字节分片刷机与 CRC32 校验、USB 串口桥接与 `+QENG` 解析、板载行程拉取、全量验收脚本与参数化 VPS 云端部署脚本。
- 自动化测试与 CI：10 个 `pytest` 单元测试和端到端用例，配套 GitHub Actions 工作流（`.github/workflows/ci.yml`）。

### 开源整理与脱敏

- 从多项目工作区抽离为独立仓库，清理构建缓存与运行期 SQLite 数据文件。
- 默认 MQTT Broker 设为公共测试服务器 `broker.emqx.io`，Web 看板默认直连 OpenFreeMap 真矢量源与 EMQX WSS，部署到自有 HTTPS 域名时自动切换为同源 `/vec-ofm/` 与 `/mqtt`。
- `scripts/deploy_cloud.sh` 改为显式接收 `<ssh-host> <public-ip> [https-domain]` 参数，移除硬编码主机地址与多项目共存片段。
- 单元测试与公开文档中的示例坐标均改为通用地标或脱敏格式。
