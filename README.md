# 基站信号巡检探针（UniKnect Cell Probe）

> **安全风险：**采样、轨迹和导出等 API 包含敏感位置数据；反向代理或远程访问必须配置管理令牌和 HTTPS。默认公共 MQTT 使用明文连接，云部署中的匿名监听也可能让他人读取或伪造数据。请只在隔离环境中使用；部署前须为 MQTT 配置认证、主题权限和加密通道。

用一块 4G Cat.1 开发板做一套随身基站信号路测工具。插上充电宝就能带着走，一路上自动记录 4G 信号质量（RSRP、SINR、CSQ）和 GNSS 经纬度，有网时通过 MQTT 发给后端，进地库或隧道断网了就先写进板载 TF 卡或 UFS，出来后再按顺序补传。电脑和手机打开网页，就能看到按地理网格聚合的覆盖热力图和弱信号告警。

硬件基于移远 UniKnect Gen1 Pro（STM32 NUCLEO-F413ZH 主控 + QADP-EC200UCNAA-Arduino 载板），设备端跑 MicroPython，服务端只用 Python 标准库加 SQLite，前端静态库全托管在本地，不依赖商业地图 Key 也能直接跑起来。

## 它能做什么

探针在板子上根据三轴加速度计判断当前状态：移动时每 2 秒采一次，停下来 15 秒后降到 10 秒一次，省流量也减少原地打点堆积。每条记录除了 RSRP、SINR、经纬度、速度、HDOP 和星数，还顺带记下温湿度和环境光强。

本地存盘走两条线。`probe_q.jsonl` 负责断网补传，网络恢复后按游标分批重发；`trip_log.jsonl` 始终完整保留整趟行程，就算全程没服务器、不带电脑，回来插根 USB 线就能一键导成 SQLite、CSV 和 GeoJSON。

网页看板支持高德中文底图、高德卫星和 MapLibre GL 真矢量底图（可以放大到 Z22，建筑轮廓和街道文字依然清楚），内置了 WGS-84 与 GCJ-02 自动坐标纠偏。连续 3 个点低于 -105 dBm 会生成弱覆盖告警。手机端做了横竖屏自适应抽屉，挂上 HTTPS 后可以直接调起 iOS 和安卓浏览器的定位按钮。

## 三种运行方式

不用一开始就买云服务器，按手头条件选一种就行：

| 运行方式 | 适合场景 | 需要准备 |
| :--- | :--- | :--- |
| 本地电脑试跑（模拟或 USB 串口） | 第一次上手、没买服务器、室内桌面调试 | 一台电脑（Python 3.8+），有板子就加一根 Micro-USB 线 |
| 脱离电脑外场巡检 | 带板子出门步行或车载实测 | 板子 + 5V/2A 充电宝 + 手机保存 `web/mobile_standalone.html` |
| 自建云服务器长期在线 | 多设备远程查看、手机端随时启用 HTTPS 精准定位 | 一台公网 Linux 主机（开放 80、443、1883 端口） |

## 快速开始

### 1. 没有硬件，先在电脑上跑一遍模拟看板

克隆仓库后不需要安装任何后端依赖（后端全用 Python 标准库）：

```bash
git clone https://github.com/northpoleforce/uniknect-cell-probe.git
cd uniknect-cell-probe
./scripts/start_dashboard.sh --no-mqtt --sim
```

脚本会启动 `server/app.py`，注入一段包含弱覆盖与断网补传标记的模拟轨迹，并在终端打印本机所有网卡对应的访问地址（默认 `http://127.0.0.1:8088`）。浏览器打开就能体验网格热力图、告警列表和 CSV/GeoJSON 导出。

### API 访问与认证

未设置令牌时，API 仅允许直接从本机通过 `localhost`、`127.0.0.1` 或 `[::1]` 访问；局域网设备不能直接读取。设置令牌后，本机和远程的所有 `/api/` 请求都必须携带令牌。令牌至少 16 字符，建议用 `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'` 生成，保存在当前用户可读的私密文件中：

```bash
export UNIKNECT_ADMIN_TOKEN_FILE="$HOME/.config/uniknect-probe-token"
# 将生成的令牌写入该文件后，执行 chmod 600 "$UNIKNECT_ADMIN_TOKEN_FILE"
./scripts/start_dashboard.sh --no-mqtt --sim
```

网页首次读取 API 时输入令牌，保存在当前标签页的 `sessionStorage`，关闭标签页后清除；导出也使用同一令牌。脚本客户端可使用 `X-Admin-Token` 或 `Authorization: Bearer`，写入必须带 `Content-Type: application/json`。直接在网络中发送令牌前必须提供 HTTPS；反向代理部署还需设置 `UNIKNECT_PUBLIC_ORIGIN` 和 `UNIKNECT_REQUIRE_TOKEN=1`，详见[部署指南](docs/cloud-deployment.md)。不要依赖 `X-Forwarded-*` 来判断可信客户端：代理若未转发这些头，且把 Host 改为 localhost，未配置令牌时远程请求可能被误认为本机。静态页面和地图瓦片不受 API 令牌保护；此令牌也不会保护 MQTT 或本机其他进程访问。

### 2. 接上开发板，刷入固件并实时查看

先安装宿主机刷机和测试依赖：

```bash
pip install -r requirements.txt
```

核对载板拨码开关（`S201` 拨到 `DC/USB`、`S502` 拨到 `MCU/ARDU`、`J101` 和 `J102` 接好 4G 与无源 GNSS 天线），然后把 `micropython/cell_probe/config.py` 中的 `DEVICE_ID` 改成你自己的名字（默认 `probe_01`，默认 Broker 为公共测试服务器 `broker.emqx.io`）。

用 Micro-USB 线连接 NUCLEO 顶部的 CN1 接口，执行一键刷机：

```bash
./scripts/flash_and_run.sh /dev/ttyACM0
```

另开一个终端启动本地看板与 USB 串口桥接：

```bash
./scripts/start_dashboard.sh --no-mqtt --serial
```

如果本地网络允许出站访问 1883 端口，也可以直接跑 `./scripts/start_dashboard.sh` 通过 MQTT 接收 4G 上报。

### 3. 运行自动化自检

修改代码或部署前，运行一键验收脚本检查语法、单元测试和后端接口：

```bash
./scripts/verify_acceptance.sh
```

## 目录结构

```text
uniknect-cell-probe/
├── micropython/cell_probe/   # STM32 + EC200U 开发板 MicroPython 固件
│   ├── boot.py               # 启动钩子（保留安全模式入口）
│   ├── main.py               # 上电自动拉起 CellProbeApp
│   ├── config.py             # 设备 ID、MQTT Broker、采样周期与阈值配置
│   ├── cell_probe.py         # 主循环、4G/GNSS 采样、运动调频、远程指令
│   ├── geo.py                # SINR/CSQ 换算、WGS-84 转 GCJ-02、UTC 时间解析
│   ├── probe_sensors.py      # LIS2DH12、AHT20、光敏 ADC、LED 与可选 LCD 驱动
│   └── storage.py            # SD/UFS 自动降级、断网补传队列与完整行程日志
├── server/                   # Python 标准库汇聚后端
│   ├── app.py                # HTTP API、静态托管、子网发现与 MQTT 订阅
│   ├── probe_engine.py       # SQLite WAL 存储、网格聚合、弱信号告警、导出
│   ├── mqtt_lite.py          # 零依赖 MQTT 3.1.1 客户端
│   └── simulate_drive.py     # 路测与断网补传轨迹生成器
├── web/                      # 交互式热力图看板
│   ├── index.html            # 主页面（Leaflet + MapLibre GL + MQTT.js）
│   ├── mobile_standalone.html# 内联静态库的手机单文件离线直连版
│   └── vendor/               # 本地托管的第三方前端库
├── tools/                    # 宿主机辅助脚本
│   ├── deploy_probe.py       # Raw REPL 分片刷机 + CRC32 校验 + 日志监控
│   ├── serial_bridge.py      # USB 串口 JSON 与 +QENG 小区行解析转发
│   ├── pull_board_trip.py    # 离线拉取板载 trip_log.jsonl 并导出
│   └── build_standalone_web.py# 打包 web/mobile_standalone.html
├── scripts/                  # 一键启动、刷机、验收与云端部署脚本
├── tests/                    # 单元测试与端到端集成测试（10 个用例）
└── docs/                     # 分主题技术文档
```

## 实机连续测试参考

在一套 STM32 NUCLEO-F413ZH + QADP-EC200UCNAA-Arduino 实机上，采用窗边静置加间歇移动的方式连续运行约 10 小时，共采集 3,490 条样本：

- 3D 定位有效率 97.97%（3,419 / 3,490 条），平均搜星 11.6 颗，最高 17 颗，平均 HDOP 1.91
- RSRP 区间 -104 到 -88 dBm（均值 -92.8 dBm），SINR 区间 +9.0 到 +22.0 dB（均值 +17.8 dB）
- 环境监测温度 29.6 到 33.8°C，相对湿度 59.3% 到 73.6%
- 4G 联网正常上报，拔掉天线模拟进地库时样本自动转存本地队列并在复网后完整补齐

## 文档导航

| 文档 | 内容说明 |
| :--- | :--- |
| [docs/quickstart.md](docs/quickstart.md) | 硬件物料清单、叠插与拨码检查、刷机与三种运行模式实操步骤 |
| [docs/architecture.md](docs/architecture.md) | 系统与硬件框图、固件流程图、MQTT 主题与 HTTP API 协议定义 |
| [docs/cloud-deployment.md](docs/cloud-deployment.md) | 在自有 Linux VPS 上配置 Mosquitto、Nginx HTTPS/WSS 与矢量地图缓存 |
| [docs/portable-field-guide.md](docs/portable-field-guide.md) | 脱离电脑外场巡检：5V/2A 供电注意、手机单文件直连与离线导数 |
| [docs/troubleshooting.md](docs/troubleshooting.md) | 实机开发踩过的 6 个工程坑，以及常见报错的快速排查表 |
| [docs/project-story.md](docs/project-story.md) | 从立项、写代码到实机测试的完整项目复盘 |
| [CHANGELOG.md](CHANGELOG.md) | 版本与主要改动记录 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 代码规范、自检命令与参与维护说明 |

## 上游依赖与许可

- 硬件底层固件参考移远官方仓库：[quectel-develop/uniknect-micropython](https://github.com/quectel-develop/uniknect-micropython)
- 本仓库代码采用 [MIT License](LICENSE) 开源。
