# 基站信号巡检探针（UniKnect Cell Probe）

用一块 4G Cat.1 开发板搭一套随身基站信号路测工具。插上 5V/2A 充电宝就能带着走，沿途自动记录 4G 信号质量（RSRP、SINR、CSQ）和 GNSS 经纬度。有网时通过加密的 MQTTS 8883 发给后端，进地库或隧道断网了就先存进板载 TF 卡或 UFS，出来后再按游标顺序补传。电脑和手机打开网页，就能看到按地理网格聚合的覆盖热力图和弱信号告警。

硬件基于移远 UniKnect Gen1 Pro（STM32 NUCLEO-F413ZH 主控 + QADP-EC200UCNAA-Arduino 载板）。设备端跑 MicroPython，服务端只用 Python 标准库加 SQLite，前端静态库全托管在本地，不申请商业地图 Key 也能跑起来。

## 在线只读演示

如果你还没拿到硬件，可以先直接打开作者部署的在线只读演示看板查看实时效果：

- **演示看板**：[https://probe.northpoleforce.top](https://probe.northpoleforce.top)
- **只读健康检查示例**：`curl -s https://probe.northpoleforce.top/api/health`

该演示站接入了一台持续在线的 4G 开发板实机。为了保护测试者隐私与服务安全，公开入口做了几层防护：前端挂在 Cloudflare 边缘代理与 WAF 后面，源站开启 Cloudflare mTLS 强校验防绕过；匿名访客只能访问只读展示接口，服务端会对所有定位坐标施加统一的跨省大偏移并清零基站标识（`cell_id`、`pci`、`earfcn`、`band`）；导出和写入接口受独立管理令牌保护。复现自建时，请按文档替换为你自己的域名、证书和凭据。

> **自建安全提醒：**采样、轨迹和导出 API 包含位置信息。不要把匿名明文 MQTT 1883 或无令牌的远程管理接口直接暴露到公网；远程部署请配好 HTTPS、管理令牌，并为设备端启用 MQTTS 8883 证书校验、独立账号密码与主题级 ACL。公共测试 Broker 只适合临时验证非敏感或模拟数据。

## 它能做什么

探针在板子上根据三轴加速度计调整采样频率：移动时每 2 秒采一次，停下来 15 秒后降到 10 秒一次，省流量也减少原地打点堆积。每条记录除了 RSRP、SINR、经纬度、速度、HDOP 和星数，还顺带记下温湿度和环境光强。

本地存盘走两条线。`probe_q.jsonl` 负责断网补传，网络恢复后按字节游标分批重发；`trip_log.jsonl` 始终完整保留整趟行程，就算全程没服务器、不带电脑，回来插根 USB 线也能一键导成 SQLite、CSV 和 GeoJSON。

网页看板支持 MapLibre GL 真矢量底图（可以放大到 Z22，街道和楼栋轮廓依然清楚）、高德中文底图和高德卫星图，内置了 WGS-84 与 GCJ-02 自动纠偏。连续 3 个点低于 -105 dBm 会生成弱覆盖告警。手机端做了横竖屏自适应抽屉，挂上 HTTPS 后可以直接调起 iOS 和安卓浏览器的定位按钮。

## 三种运行方式

按手头条件选一种即可：

| 运行方式 | 适合场景 | 需要准备 |
| :--- | :--- | :--- |
| 本地电脑试跑（模拟或 USB 串口） | 首次上手、暂未配服务器、室内桌面调试 | 一台电脑（Python 3.10+），有板子加一根 Micro-USB 线 |
| 脱离电脑外场巡检 | 带板子出门步行或车载实测 | 开发板 + 5V/2A 充电宝 + 返程 USB 一键导数（或手机单文件看板） |
| 自建云服务器长期在线 | 远程随时查看、手机启用 HTTPS 定位与公开脱敏展示 | 一台公网 Linux 主机（开放 80、443、8883）与自有域名 |

## 快速开始

### 1. 没有硬件，先在电脑上跑一遍模拟看板

克隆仓库后不需要安装任何后端第三方包（后端全用 Python 标准库）：

```bash
git clone https://github.com/northpoleforce/uniknect-cell-probe.git
cd uniknect-cell-probe
./scripts/start_dashboard.sh --no-mqtt --sim
```

脚本会启动 `server/app.py`，注入一段带弱覆盖与断网补传标记的模拟轨迹，默认监听 `http://127.0.0.1:8088`。浏览器打开就能体验网格热力图、告警列表、回放滑块和 CSV/GeoJSON 导出。

### 2. API 访问控制与分级脱敏

- **本机默认隔离**：未设置管理令牌时，API 只允许本机直连 `localhost`、`127.0.0.1` 或 `[::1]` 访问，局域网与代理请求会被拒绝。
- **远程令牌认证**：远程部署必须设置 `UNIKNECT_REQUIRE_TOKEN=1`、`UNIKNECT_PUBLIC_ORIGIN` 和至少 16 位的随机令牌（建议用 `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'` 生成并存入 `0600` 权限文件）。网页在 HTTPS 下输入令牌后仅存于当前标签页 `sessionStorage`；脚本客户端用 `X-Admin-Token` 或 `Authorization: Bearer` 请求头，写入请求须带 `Content-Type: application/json`。
- **可选公开只读偏移模式**：如需对外展示只读看板，可在服务端环境文件里设置 `UNIKNECT_PUBLIC_READONLY=1` 与一组私密偏移常数 `UNIKNECT_PUBLIC_OFFSET_LAT` / `UNIKNECT_PUBLIC_OFFSET_LON`。匿名访客仅能读取偏移且清零基站标识后的展示数据，导出和全部写入接口继续严格 `401`；管理员点击顶栏「管理员解锁」输入令牌后立即切回真实坐标与管理视图。详细配置见 [docs/cloud-deployment.md](docs/cloud-deployment.md)。

### 3. 接上开发板，刷入固件并实时查看

先安装宿主机刷机和测试依赖：

```bash
pip install -r requirements.txt
```

核对载板拨码开关（`S201` 拨到 `DC/USB`、`S502` 拨到 `MCU/ARDU`、`J101` 和 `J102` 拧紧 4G 与无源 GNSS 天线）。如果对接自建 MQTTS 8883 服务器，把 [micropython/cell_probe/secrets_local.example.py](micropython/cell_probe/secrets_local.example.py) 复制为 `secrets_local.py`（已在 `.gitignore` 排除，不会入库）并填入你的私有域名与设备密码；仅在桌面试跑则默认使用公共测试 Broker `broker.emqx.io` 或直接走 USB 串口。

用 Micro-USB 线连接 NUCLEO 顶部的 `CN1` 接口，执行一键刷机：

```bash
./scripts/flash_and_run.sh /dev/ttyACM0
```

另开一个终端启动本地看板与 USB 串口桥接：

```bash
./scripts/start_dashboard.sh --no-mqtt --serial
```

### 4. 运行自动化验收

修改代码或部署前，运行一键验收脚本检查 Python/Shell/前端 JS 语法、39 项单元测试与安全集成测试，以及临时后端接口闭环：

```bash
./scripts/verify_acceptance.sh
```

## 目录结构

```text
uniknect-cell-probe/
├── micropython/cell_probe/           # STM32 + EC200U 开发板 MicroPython 固件
│   ├── boot.py                       # 启动钩子（按住 SW 键上电进安全模式）
│   ├── main.py                       # 上电留 1.5 秒宽限期后拉起 CellProbeApp
│   ├── config.py                     # 默认配置（支持自动加载本地 secrets_local.py 覆盖）
│   ├── secrets_local.example.py      # 私有 MQTTS 8883 凭据覆盖模板（不入库示例）
│   ├── isrg_ca.pem                   # Let's Encrypt ISRG Root X2/X1 公共根证书
│   ├── cell_probe.py                 # 主循环、4G/GNSS 采样、MQTTS TLS 校验、运动调频
│   ├── geo.py                        # SINR/CSQ 换算、WGS-84 转 GCJ-02、UTC 时间解析
│   ├── probe_sensors.py              # LIS2DH12、AHT20、光敏 ADC、LED 与可选 LCD 驱动
│   └── storage.py                    # SD/UFS 自动降级、断网补传队列与完整行程日志
├── server/                           # Python 标准库汇聚后端
│   ├── app.py                        # HTTP API、分级脱敏、静态托管与 MQTT 订阅
│   ├── security.py                   # 管理令牌、多 Origin 同源校验、安全头与坐标大偏移脱敏
│   ├── probe_engine.py               # SQLite WAL 存储、网格聚合、弱信号告警、导出
│   ├── mqtt_lite.py                  # 零依赖 MQTT 3.1.1 客户端
│   └── simulate_drive.py             # 路测与断网补传轨迹生成器
├── web/                              # 交互式热力图看板
│   ├── index.html                    # 主页面（Leaflet + MapLibre GL + 管理员解锁条）
│   ├── mobile_standalone.html        # 内联静态库的手机单文件离线版
│   └── vendor/                       # 本地托管的第三方前端库
├── tools/                            # 宿主机辅助脚本
│   ├── deploy_probe.py               # Raw REPL 分片刷机（含 .py/.pem）+ CRC32 校验
│   ├── serial_bridge.py              # USB 串口 JSON 与 +QENG 小区行解析转发（支持令牌）
│   ├── pull_board_trip.py            # 离线拉取板载 trip_log.jsonl 并导出
│   └── build_standalone_web.py       # 打包 web/mobile_standalone.html
├── scripts/                          # 一键启动、刷机、验收与加固版云端部署脚本
├── tests/                            # 39 项单元测试、API 安全、部署安全与客户端集成测试
└── docs/                             # 分主题技术文档
```

## 实机连续测试参考

在一套 STM32 NUCLEO-F413ZH + QADP-EC200UCNAA-Arduino 实机上，先完成约 10 小时独立 4G 连续运行采集 3,490 条样本，随后升级 MQTTS 8883 强证书校验与 Cloudflare 藏源/mTLS 锁源后持续在线运行，累计入库已超过 4,500 条：

- 3D 定位有效率 97.97%（首轮 10 小时 3,419 / 3,490 条），平均搜星 11.6 颗，最高 17 颗，平均 HDOP 1.91
- RSRP 区间 -104 到 -88 dBm（均值 -92.8 dBm），SINR 区间 +9.0 到 +22.0 dB（均值 +17.8 dB）
- 环境监测温度 29.6 到 33.8°C，相对湿度 59.3% 到 73.6%
- 4G 经 MQTTS TLS 8883（`tls.CERT_REQUIRED` 校验 ISRG Root X2/X1）首次握手耗时约 10 秒，后续实时上云延迟 5 ~ 10 秒；断网后样本自动写入本地队列并在复网后按批补齐

## 文档导航

| 文档 | 内容说明 |
| :--- | :--- |
| [docs/quickstart.md](docs/quickstart.md) | 硬件物料清单、叠插与拨码检查、刷机与三种运行模式实操步骤 |
| [docs/architecture.md](docs/architecture.md) | 系统与安全架构框图、硬件引脚、固件流程、MQTT 主题与 HTTP API 定义 |
| [docs/cloud-deployment.md](docs/cloud-deployment.md) | 自建 VPS 安全部署：MQTTS 8883、监听器隔离、公开大偏移与 Cloudflare mTLS 锁源 |
| [docs/portable-field-guide.md](docs/portable-field-guide.md) | 脱离电脑外场巡检：5V/2A 供电设计、手机单文件直连与返程 USB 导数 |
| [docs/troubleshooting.md](docs/troubleshooting.md) | 实机开发与安全部署踩过的 8 个工程坑，以及常见报错速查表 |
| [docs/project-story.md](docs/project-story.md) | 从立项、写代码、实机测试到安全加固的完整项目复盘 |
| [CHANGELOG.md](CHANGELOG.md) | 版本与主要改动记录 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 代码规范、自检命令与参与维护说明 |

## 上游依赖与许可

- 硬件底层固件参考移远官方仓库：[quectel-develop/uniknect-micropython](https://github.com/quectel-develop/uniknect-micropython)
- 本仓库代码采用 [MIT License](LICENSE) 开源。
