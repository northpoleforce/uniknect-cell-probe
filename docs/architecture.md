# 系统架构、硬件引脚与协议设计

## 1. 系统整体架构

整套系统分为设备端、传输通道、汇聚后端和前端看板四层。后端用 Python 标准库加 SQLite WAL 跑，不依赖第三方包，既可以在本地笔记本上通过 USB 串口收数据，也可以部署在公网 Linux VPS 上由 Nginx 提供 HTTPS 和真矢量瓦片代理缓存。

```mermaid
flowchart TB
  subgraph EDGE["设备端（STM32 NUCLEO-F413ZH + QADP-EC200U）"]
    direction TB
    S1["传感器采集<br/>LIS2DH12 三轴 / AHT20 温湿度 / 光敏 ADC"]
    M1["EC200U 模组<br/>Network.get_signal() 读取 RSRP 与 SINR<br/>GNSS 线程输出经纬度、HDOP 与星数"]
    CORE["MicroPython 主控（cell_probe.py）<br/>静止 10s / 运动 2s 自适应采样<br/>WGS-84 转 GCJ-02 与连续弱信号告警"]
    STORE["双轨本地存储（storage.py）<br/>SD 卡优先，无卡降级 UFS<br/>probe_q.jsonl 断网补传 + trip_log.jsonl 完整行程"]
    UI["本地交互<br/>三色 LED / SW 按键 / 可选 ST7735 LCD"]
    S1 --> CORE
    M1 --> CORE
    CORE <--> STORE
    CORE --> UI
  end

  subgraph NET["传输通道"]
    MQTT4G["4G Cat.1 蜂窝网络<br/>MQTT 3.1.1（TCP 1883）"]
    USB["本地备选：USB 串口桥接<br/>/dev/ttyACM0 -> serial_bridge.py"]
  end

  subgraph SERVER["汇聚与托管层（本地电脑或自建 VPS）"]
    direction TB
    BROKER["MQTT Broker（公共 EMQX 或自建 Mosquitto）<br/>TCP 1883 + WebSocket 8083"]
    PY["Python 汇聚后端（server/app.py）<br/>SQLite WAL 持久化 / 网格聚合 / 导出"]
    NGX["可选：Nginx HTTPS 入口<br/>TLS 证书 / /mqtt (WSS) / /vendor 缓存 / /vec-ofm 矢量缓存"]
    BROKER --> PY
    PY --> NGX
    BROKER --> NGX
  end

  subgraph VIEW["多端展示"]
    WEB["Web 热力图看板（web/index.html）<br/>MapLibre GL Z22 真矢量 + 高德中文/卫星"]
    OFFLINE["单文件离线版（web/mobile_standalone.html）<br/>免后端直连 WSS 远程拉取板载历史"]
  end

  CORE --> MQTT4G --> BROKER
  CORE -.-> USB -.-> PY
  NGX --> WEB
  NGX -.-> OFFLINE
```

## 2. 硬件叠插与引脚分配

三块板卡通过标准 Arduino 排针垂直叠插，不需要飞线：

```mermaid
flowchart LR
  PWR["5V/2A 适配器或充电宝<br/>（严格 4.5 ~ 5.5V）"] -->|"Type-C 或 DC005"| J201["载板供电口 J201 / J403<br/>S201 拨至 DC/USB"]
  ANT1["4G LTE 主天线（SMA）"] --> J101["J101（MAIN ANT）"]
  ANT2["无源 GNSS 天线（SMA）"] --> J102["J102（GNSS ANT）"]
  TF["FAT32 TF 卡（可选）"] --> SD1["SD1 卡槽"]

  subgraph STACK["Arduino 排针垂直叠插"]
    direction TB
    L3["顶层（可选）：1.8 寸 ST7735 LCD Shield"]
    L2["中层：QADP-EC200UCNAA-Arduino 载板"]
    L1["底层：STM32 NUCLEO-F413ZH 主控板"]
    L3 ---|"SPI1 + PF12 + PD14"| L2
    L2 ---|"USART6 + I2C1 + ADC"| L1
  end

  J201 --> L2
  J101 --> L2
  J102 --> L2
  SD1 --> L2
  PC["电脑（刷机或串口桥接）"] <-->|"Micro-USB（/dev/ttyACM0）"| CN1["NUCLEO CN1（ST-LINK）"] --> L1
```

| Arduino 排针 | QADP 载板信号 | STM32 引脚 | 用途 | 备注 |
| :--- | :--- | :--- | :--- | :--- |
| D0 / D1 | MCU_RXD1 / TXD1 | PG9 / PG14（USART6） | 底层固件与 EC200U 通信 | 用户脚本不要占用 `UART(6)` |
| D14 / D15 | I2C2_SDA / SCL | PB9 / PB8（I2C1） | LIS2DH12（`0x19`）与 AHT20（`0x38`） | 载板已将 LIS2DH12 的 SDO 上拉，地址固定为 `0x19` |
| A5 | AD5 | PC5（ADC） | 读取板载光敏电阻电压 | 用于区分室内外光线环境 |
| D8 / D10 | TFT-DC / TFT-CS | PF12 / PD14 | 可选 1.8 寸 ST7735 屏幕控制 | V1.0 旧载板模组复位脚同占 D10，V1.1 已改至 D9 |
| D11 ~ D13 | SPI1 | PA7 / PA6 / PA5 | ST7735 屏幕 SPI 总线 | 10 MHz 时钟 |
| 板载 LED | 无 | PB0 / PB7 / PB14 | 绿灯（4G 在线）、蓝灯（GNSS 定位）、红灯（告警或断网缓存） | 不接屏幕时直接通过灯光看状态 |
| 板载按键 B1 | 无 | PC13（`SW`） | 短按立即采样；按住上电进安全模式 | 安全模式用于跳过自启脚本 |
| ST-LINK VCP | 无 | PD8 / PD9（USART3） | 宿主机虚拟串口 `/dev/ttyACM0`（115200 bps） | 用于刷机、串口桥接和日志监控 |

## 3. 设备端固件工作流

`boot.py` 先检测 `SW` 按键状态，按住上电则中止自启进入安全模式，防止写坏代码把板子锁死。正常启动时 `main.py` 留出 1.5 秒宽限期，再启动 `CellProbeApp`。主循环每 200 ms 醒来一次：处理远程指令、推进历史行程分批推送、读取三轴加速度判断运动状态（合加速度相对重力 9.81 m/s² 偏差或帧差超过 0.65 时切入 2 秒高频采样并保持 15 秒，否则按 10 秒静止间隔采样）。

```mermaid
flowchart TD
  BOOT["上电启动 boot.py / main.py"] --> SAFE{"上电时按住 SW 键?"}
  SAFE -->|"是"| REPL["进入安全模式（停止自启，等待维护）"]
  SAFE -->|"否（等待 1.5s 刷机宽限期）"| INIT["探测存储（SD 优先 / UFS 降级）<br/>4G 注网 attach + 启动 GNSS"]
  INIT --> LOOP["主循环（200ms 轮询）"]
  LOOP --> CMD["处理远程 MQTT 指令<br/>（status / sync_trip / sample_now / clear_trip）"]
  CMD --> SYNC["若有历史回放任务，推送下一批 10 条 trip_log"]
  SYNC --> MOTION["读取 LIS2DH12 判断运动（2s）或静止（10s）"]
  MOTION --> DUE{"到达周期或短按 SW 键?"}
  DUE -->|"否"| SLEEP["延时 200ms"] --> LOOP
  DUE -->|"是"| COLLECT["采集 RSRP/SINR、GNSS、温湿度与光敏<br/>完成 WGS-84->GCJ-02 纠偏与弱信号计数"]
  COLLECT --> TRIP["追加写入完整行程 trip_log.jsonl"]
  TRIP --> PUB{"4G MQTT 发布成功?"}
  PUB -->|"成功"| FLUSH["若离线队列有积压，分批补传 backfill=true 并推进游标"]
  PUB -->|"失败"| ENQ["追加写入断网缓存 probe_q.jsonl"]
  FLUSH --> UI["刷新 LED / LCD / 串口 JSON 并 gc.collect()"]
  ENQ --> UI
  UI --> LOOP
```

## 4. 关键算法与板载存储

### 射频与坐标换算（`micropython/cell_probe/geo.py`）

- SINR 换算：移远 `quectel.Network.get_signal()` 返回 `(rsrp_dbm, sinr_raw)`，按 EC200U 手册换算为 `SINR (dB) = sinr_raw / 2.0 - 23.5`（`sinr_raw == 255` 或小于 0 视为无效）。
- CSQ 估算：在无直接 CSQ 字段时由 RSRP 线性估算，`-113 dBm` 以下映射为 `0`，`-51 dBm` 以上映射为 `31`。
- 信号分档：大于等于 `-85 dBm` 为 `EXCELLENT`，`-85` 到 `-100 dBm` 为 `GOOD`，`-100` 到 `-110 dBm` 为 `FAIR`，低于 `-110 dBm` 为 `POOR`。连续 3 个点低于 `-105 dBm` 触发弱覆盖告警。
- 坐标系转换：`wgs84_to_gcj02()` 在设备端、服务端和前端保持同源实现；海外坐标直接原样返回不做偏移。
- STM32 时间戳补正：STM32 MicroPython 纪元起点是 2000-01-01，比 Unix 纪元少 `946684800` 秒，`mp_ts_to_unix()` 统一补齐该差值；GNSS 拿到首个有效日期时间后立刻校准 `machine.RTC()`。

### 双轨本地存储（`micropython/cell_probe/storage.py`）

启动时先尝试读写 `SD:` 分区，未插 TF 卡时自动回落到 EC200U 模组内置的 `UFS:` 分区。

| 文件名 | 用途 | 容量上限（UFS / SD） | 说明 |
| :--- | :--- | :--- | :--- |
| `probe_q.jsonl` | 断网补传队列 | 128 KB / 2 MB | 联网失败时追加；超限轮转清空，防写满闪存 |
| `probe_q.pos` | 断网队列已补传字节游标 | 文本整数 | 每次批量补传 10 条成功后才推进，避免把全文件读入 RAM |
| `trip_log.jsonl` | 完整行程记录 | 256 KB / 4 MB | 无论是否联网始终追加；供 `pull_trip.sh` 或远程 `sync_trip` 读取 |

注意：EC200U 底层 `quectel.File.open(path, "a")` 打开已有文件时指针停留在偏移 0，`storage.py` 每次追加前都会显式执行 `seek(0, SEEK_END)`。

## 5. MQTT 协议定义

默认主题前缀为 `uniknect/cell_probe/<DEVICE_ID>`，可在 `micropython/cell_probe/config.py` 修改。

| 方向 | Topic | 说明 |
| :--- | :--- | :--- |
| 设备 -> 服务端/看板 | `uniknect/cell_probe/<dev>/telemetry` | 实时采样帧、断网补传帧（`backfill: true`）与历史回放帧 |
| 看板 -> 设备 | `uniknect/cell_probe/<dev>/cmd` | 下发远程控制指令（JSON） |
| 设备 -> 看板 | `uniknect/cell_probe/<dev>/status` | 设备状态回执（在线媒体类型、队列字节、行程大小、统计数） |

服务端对标准遥测主题要求载荷 `dev` 与主题中的设备名完全一致，设备名须非空、无首尾空白且不超过 64 个字符；浏览器直连对标准遥测和状态主题同样校验。自定义订阅主题不一定包含设备名，服务端仍按载荷处理，部署时应自行保证发布权限和身份绑定。即使使用标准主题，也须配置 MQTT broker 的设备级认证和发布 ACL，防止设备向其他设备的主题发布。

### 遥测 JSON 字段

```json
{
  "dev": "probe_01",
  "seq": 42,
  "ts": 1796780000,
  "ts_ok": true,
  "utc": "2026-12-08T01:52:20Z",
  "lat": 22.543100,
  "lon": 114.057900,
  "gcj_lat": 22.540050,
  "gcj_lon": 114.062780,
  "alt": 48.2,
  "spd": 18.4,
  "cog": 112.5,
  "hdop": 1.3,
  "sat": 11,
  "fix": "3D",
  "rsrp": -89,
  "sinr_raw": 78,
  "sinr": 15.5,
  "csq": 17,
  "motion": 1,
  "g_delta": 0.92,
  "temp": 31.2,
  "humi": 64.0,
  "lux_v": 1.22,
  "backfill": false,
  "alert": false
}
```

### 支持的远程控制指令（发往 `/cmd`）

| 指令载荷 | 行为 |
| :--- | :--- |
| `{"cmd": "status"}` | 立即向 `/status` 汇报当前介质、断网队列大小、行程大小与统计值 |
| `{"cmd": "sample_now"}` | 立即触发一次采样并上报，不受当前静止周期限制 |
| `{"cmd": "sync_trip", "offset": 0}` | 从指定字节偏移开始，分批（每批 10 条）把 `trip_log.jsonl` 推回 `/telemetry` |
| `{"cmd": "clear_trip"}` | 清空板载 `trip_log.jsonl` 并汇报新状态 |

## 6. 后端 HTTP REST API（`server/app.py`）

默认监听 `0.0.0.0:8088`，所有 `/api/*` 均返回 JSON（导出接口除外）。

| 方法与路径 | 查询/请求参数 | 用途 |
| :--- | :--- | :--- |
| `GET /` | 无 | 返回 `web/index.html` 主看板 |
| `GET /mobile_standalone.html` | 无 | 下载手机零服务器单文件脱机版 |
| `GET /vendor/<file>` | 无 | 静态托管前端库，内置目录穿越校验 |
| `GET /api/health` | `dev`（可选） | 返回进程 PID、MQTT 连接态、全部本机子网与公网访问地址、统计摘要 |
| `GET /api/stats` | `dev`（可选） | 返回点位总数、补传数、告警数、设备列表与最近真实定位 |
| `GET /api/recent` | `dev`, `limit` | 返回最近 N 条原始采样（含室内无定位的纯射频帧） |
| `GET /api/points` | `dev`, `only_fix`, `max_hdop`, `filter_dwell`, `limit` | 查询轨迹点（默认 `max_hdop=0` 放行全部已定位点） |
| `GET /api/grid` | 同 `/api/points` + `cell_m`, `coord`（`wgs84`/`gcj02`） | 按米级地理网格聚合 RSRP/SINR 均值、补传数与主导小区 |
| `GET /api/alerts` | `dev`, `limit` | 查询连续弱信号告警记录 |
| `GET /api/export.csv` | 同 `/api/points` | 导出带 UTF-8 BOM 的 CSV（Excel 打开不乱码） |
| `GET /api/export.geojson` | 同 `/api/points` | 导出标准 GeoJSON FeatureCollection |
| `POST /api/ingest` | 单条 JSON 或 JSON 数组 | 供 `serial_bridge.py` 或外部脚本写入采样帧 |
| `POST /api/simulate` | `{"dev": "sim_probe_01", "lat": ..., "lon": ...}` | 注入 39 个模拟点；未传坐标时自动锚定最近实机所在城市 |
| `POST /api/clear` | `{"dev": "sim_probe_01"}`（空对象清空全部） | 按设备或全量清理数据库记录 |

## 7. 源码模块职责速查

| 文件 | 职责 |
| :--- | :--- |
| `micropython/cell_probe/cell_probe.py` | 设备端主应用类 `CellProbeApp`、4G/GNSS 编排、运动调度与 MQTT 命令分发 |
| `micropython/cell_probe/storage.py` | `ProbeStorage`（断网补传）与 `TripLog`（完整行程）抽象，屏蔽 SD/UFS 差异 |
| `micropython/cell_probe/probe_sensors.py` | 驱动 LIS2DH12、AHT20、ADC 光敏、三色 LED、`SW` 按键与可选 ST7735 屏幕 |
| `server/probe_engine.py` | SQLite WAL 数据表、`+QENG` 小区行正则解析、停留过滤、网格聚合与 CSV/GeoJSON 导出 |
| `server/mqtt_lite.py` | 零依赖 MQTT 3.1.1 TCP 客户端（自动重连、心跳、QoS 0/1 编解码） |
| `tools/deploy_probe.py` | 自动打断/硬复位、64~128 B Raw REPL 分片上传、CRC32 校验与日志监视 |
| `tools/serial_bridge.py` | 持续读取串口，清洗 ANSI 颜色码并提取 `[PROBE_JSON]` 与 `+QENG` 行推给后端 |
| `tools/pull_board_trip.py` | 通过 Raw REPL 导出板载 `trip_log.jsonl`，直接落盘 SQLite + CSV + GeoJSON |
| `tools/build_standalone_web.py` | 把 `web/vendor/` 的 CSS 和 JS 全部内联进 `web/index.html` 生成 `web/mobile_standalone.html` |
