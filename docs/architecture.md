# 系统架构、安全边界与协议设计

## 1. 系统整体架构与安全边界

整套系统分为设备端、加密传输通道、汇聚与源站防护层、边缘代理与多端展示四层。后端完全用 Python 标准库加 SQLite WAL 实现，既可以在本机通过 USB 串口收数据，也可以部署到公网 Linux VPS，并叠加 MQTTS 8883 强证书校验、分级令牌鉴权、公开只读大偏移以及 Cloudflare 边缘藏源和源站 mTLS 锁源。

```mermaid
flowchart TB
  subgraph EDGE["设备端（STM32 NUCLEO-F413ZH + QADP-EC200U）"]
    direction TB
    S1["传感器采集<br/>LIS2DH12 三轴 / AHT20 温湿度 / 光敏 ADC"]
    M1["EC200U 模组<br/>Network.get_signal() 读取 RSRP 与 SINR<br/>GNSS 线程输出经纬度、HDOP 与星数"]
    CORE["MicroPython 主控（cell_probe.py）<br/>静止 10s / 运动 2s 自适应采样<br/>WGS-84 转 GCJ-02 / 连续弱信号告警 / TLS CERT_REQUIRED"]
    STORE["双轨本地存储（storage.py）<br/>SD 卡优先，无卡降级 UFS<br/>probe_q.jsonl 断网补传 + trip_log.jsonl 完整行程"]
    UI["本地交互<br/>三色 LED / SW 按键 / 可选 ST7735 LCD"]
    S1 --> CORE
    M1 --> CORE
    CORE <--> STORE
    CORE --> UI
  end

  subgraph NET["加密传输通道"]
    MQTTS["4G Cat.1 蜂窝网络<br/>MQTTS TLS 1.2/1.3（TCP 8883，独立直连子域）<br/>校验 ISRG Root X2/X1 + 设备专属密码 + 主题 ACL"]
    USB["本地备选：USB 串口桥接<br/>/dev/ttyACM0 -> serial_bridge.py"]
  end

  subgraph SERVER["云端源站（Linux VPS，仅开放 22/80/443/8883）"]
    direction TB
    BROKER["Mosquitto（per_listener_settings 双密码隔离）<br/>公网 8883（仅设备账号） / 本机 127.0.0.1:1884（仅后端只读）"]
    PY["Python 汇聚后端（127.0.0.1:8088，低权限 systemd 沙箱）<br/>SQLite WAL / 令牌分级鉴权 / 公开坐标大偏移与基站清零"]
    NGX["Nginx 源站（443）<br/>Cloudflare mTLS 客户端证书强校验 / 裸 IP 拒握手<br/>限流 / /vendor 强缓存 / /vec-ofm 矢量缓存（单域 CORS）"]
    BROKER --> PY --> NGX
  end

  subgraph CF["边缘防护与多端展示"]
    CFEDGE["可选：Cloudflare 边缘代理<br/>DNS 藏源 / 无限抗 DDoS / 4 条自定义 WAF / 边缘限流 / DNSSEC"]
    WEB["Web 热力图看板（web/index.html）<br/>公开只读脱敏视图 + 顶栏管理员解锁<br/>MapLibre GL Z22 真矢量 + 高德中文/卫星"]
    OFFLINE["单文件离线版（web/mobile_standalone.html）<br/>无后端场景本地直连"]
    CFEDGE --> WEB
  end

  CORE --> MQTTS --> BROKER
  CORE -.-> USB -.-> PY
  NGX --> CFEDGE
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
| A5 | AD5 | PC5（ADC） | 读取板载光敏电阻电压 | 用于辅助区分室内外光线环境 |
| D8 / D10 | TFT-DC / TFT-CS | PF12 / PD14 | 可选 1.8 寸 ST7735 屏幕控制 | V1.0 旧载板模组复位脚同占 D10，V1.1 已改至 D9 |
| D11 ~ D13 | SPI1 | PA7 / PA6 / PA5 | ST7735 屏幕 SPI 总线 | 10 MHz 时钟 |
| 板载 LED | 无 | PB0 / PB7 / PB14 | 绿灯（4G 在线）、蓝灯（GNSS 定位）、红灯（告警或断网缓存） | 不接屏幕时直接通过灯光看状态 |
| 板载按键 B1 | 无 | PC13（`SW`） | 短按立即采样；按住上电进安全模式 | 安全模式用于跳过自启脚本 |
| ST-LINK VCP | 无 | PD8 / PD9（USART3） | 宿主机虚拟串口 `/dev/ttyACM0`（115200 bps） | 用于刷机、串口桥接和日志监控 |

## 3. 设备端固件工作流

`boot.py` 先检测 `SW` 按键状态，按住上电则中止自启进入安全模式。正常启动时 `main.py` 留出 1.5 秒宽限期，再启动 `CellProbeApp`。主循环每 200 ms 醒来一次：处理远程指令、推进历史行程分批推送、读取三轴加速度判断运动状态（合加速度相对重力 9.81 m/s² 偏差或帧差超过 0.65 时切入 2 秒高频采样并保持 15 秒，否则按 10 秒静止间隔采样）。

启用 `MQTT_USE_TLS = True` 且 `MQTT_TLS_VERIFY = True` 时，连接前会调用 `gc.collect()` 整理连续堆空间，读取 `/flash/isrg_ca.pem`（优先放入轻量 ECDSA 根证书 `ISRG Root X2`，兼顾 `ISRG Root X1`）并设置 `tls.CERT_REQUIRED`。如果证书文件缺失，直接抛出异常中止连接，绝不静默降级为无校验或明文。

```mermaid
flowchart TD
  BOOT["上电启动 boot.py / main.py"] --> SAFE{"上电时按住 SW 键?"}
  SAFE -->|"是"| REPL["进入安全模式（停止自启，等待维护）"]
  SAFE -->|"否（等待 1.5s 刷机宽限期）"| INIT["探测存储（SD 优先 / UFS 降级）<br/>4G 注网 attach + 启动 GNSS"]
  INIT --> LOOP["主循环（200ms 轮询）"]
  LOOP --> CMD["处理远程 MQTT 指令<br/>（status / sync_trip / sample_now；clear_trip 默认禁用）"]
  CMD --> SYNC["若有历史回放任务，推送下一批 10 条 trip_log"]
  SYNC --> MOTION["读取 LIS2DH12 判断运动（2s）或静止（10s）"]
  MOTION --> DUE{"到达周期或短按 SW 键?"}
  DUE -->|"否"| SLEEP["延时 200ms"] --> LOOP
  DUE -->|"是"| COLLECT["采集 RSRP/SINR、GNSS、温湿度与光敏<br/>完成 WGS-84->GCJ-02 纠偏与弱信号计数"]
  COLLECT --> TRIP["追加写入完整行程 trip_log.jsonl"]
  TRIP --> PUB{"MQTTS 8883（TLS+CERT_REQUIRED）发布成功?"}
  PUB -->|"成功"| FLUSH["若离线队列有积压，分批补传 backfill=true 并推进游标"]
  PUB -->|"失败"| ENQ["追加写入断网缓存 probe_q.jsonl"]
  FLUSH --> UI["刷新 LED / LCD / 串口 JSON 并 gc.collect()"]
  ENQ --> UI
  UI --> LOOP
```

## 4. 关键算法与板载存储

### 射频与坐标换算（`micropython/cell_probe/geo.py`）

- SINR 换算：移远 `quectel.Network.get_signal()` 返回 `(rsrp_dbm, sinr_raw)`，按 EC200U 手册换算为 `SINR (dB) = sinr_raw / 2.0 - 23.5`（`sinr_raw == 255` 或小于 0 视为无效）。
- CSQ 估算：无直接 CSQ 字段时由 RSRP 线性估算，`-113 dBm` 以下映射为 `0`，`-51 dBm` 以上映射为 `31`。
- 信号分档：大于等于 `-85 dBm` 为 `EXCELLENT`，`-85` 到 `-100 dBm` 为 `GOOD`，`-100` 到 `-110 dBm` 为 `FAIR`，低于 `-110 dBm` 为 `POOR`。连续 3 个点低于 `-105 dBm` 触发弱覆盖告警。
- 坐标系转换：`wgs84_to_gcj02()` 在设备端、服务端和前端保持同源实现；海外坐标原样返回不做偏移。
- STM32 时间戳补正：STM32 MicroPython 纪元起点为 2000-01-01，比 Unix 纪元少 `946684800` 秒，`mp_ts_to_unix()` 统一补齐；GNSS 拿到首个有效日期时间后校准 `machine.RTC()`。

### 双轨本地存储（`micropython/cell_probe/storage.py`）

启动时先探测 `SD:` 分区，未插 TF 卡时自动回落到 EC200U 模组内置的 `UFS:` 分区。

| 文件名 | 用途 | 容量上限（UFS / SD） | 说明 |
| :--- | :--- | :--- | :--- |
| `probe_q.jsonl` | 断网补传队列 | 128 KB / 2 MB | 联网失败时追加；超限轮转清空，防写满闪存 |
| `probe_q.pos` | 断网队列已补传字节游标 | 文本整数 | 每次批量补传 10 条成功后才推进，避免把全文件读入 RAM |
| `trip_log.jsonl` | 完整行程记录 | 256 KB / 4 MB | 无论是否联网始终追加；供 `pull_trip.sh` 或远程 `sync_trip` 读取 |

EC200U 底层 `quectel.File.open(path, "a")` 打开已有文件时指针停留在偏移 0，`storage.py` 每次追加前都会显式执行 `seek(0, SEEK_END)`。

## 5. MQTT 协议与权限隔离

默认主题前缀为 `uniknect/cell_probe/<DEVICE_ID>`。

| 方向 | Topic | 最小 ACL 权限 | 说明 |
| :--- | :--- | :--- | :--- |
| 设备 -> 服务端 | `uniknect/cell_probe/<dev>/telemetry` | 设备 `write` / 后端 `read` | 实时采样帧、断网补传帧（`backfill: true`）与历史回放帧 |
| 控制端 -> 设备 | `uniknect/cell_probe/<dev>/cmd` | 设备 `read` | 下发远程控制指令（JSON） |
| 设备 -> 服务端 | `uniknect/cell_probe/<dev>/status` | 设备 `write` / 后端 `read` | 设备状态回执（介质类型、队列字节、行程大小、统计值） |

生产部署使用 Mosquitto 的 `per_listener_settings true` 把公网监听与本机监听彻底拆开：
- 公网 `0.0.0.0:8883`（TLS 1.2/1.3）仅加载设备密码文件，只允许设备账号连接，且 ACL 限制单设备只能读写自己的主题，严禁跨设备发布或订阅 `#`。
- 本机 `127.0.0.1:1884` 仅加载后端只读订阅密码文件，防止后端凭据从公网被利用。
- 服务端与浏览器直连对标准主题均校验载荷 `dev` 与主题段中的设备名完全一致，且不超过 64 字符、无首尾空白。

### 遥测 JSON 字段（示例坐标已使用公开地标示意）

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
| `{"cmd": "sync_trip", "max_items": 300}` | 从头分批（每批 10 条）把 `trip_log.jsonl` 推回 `/telemetry` |
| `{"cmd": "clear_trip"}` | 默认禁用（`ALLOW_REMOTE_CLEAR_TRIP = False`），收到时返回 `clear_trip_disabled` 防止远程误清行程 |

## 6. 后端 HTTP REST API 与分级访问控制（`server/app.py`、`server/security.py`）

云端部署默认仅绑定 `127.0.0.1:8088`，由 Nginx 反向代理对外提供 HTTPS。所有响应均附加安全响应头（`CSP`、`X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`、`Cross-Origin-Opener-Policy: same-origin`），不开放跨域 `OPTIONS`（返回 `405`），并校验 `Origin` 与 `Sec-Fetch-Site`。

| 方法与路径 | 默认认证要求 | 开启公开只读偏移模式后（匿名访客） | 用途 |
| :--- | :--- | :--- | :--- |
| `GET /`、`GET /mobile_standalone.html` | 公开页面 | 公开页面 | 返回主看板或单文件离线版 |
| `GET /vendor/<file>` | 公开静态库 | 公开静态库 | 托管前端依赖，内置目录穿越拦截 |
| `GET /api/health` | 需令牌或本机直连 | 允许（偏移坐标，清零基站 ID，隐藏 `pid`/`access_urls`/`mqtt_topic`） | 健康状态、MQTT 连接态与汇总统计 |
| `GET /api/stats` | 需令牌或本机直连 | 允许（偏移坐标，清零基站 ID） | 点位总数、补传数、告警数与最近设备状态 |
| `GET /api/recent` | 需令牌或本机直连 | 允许（偏移坐标，清零基站 ID） | 最近 N 条原始采样（含室内无定位帧） |
| `GET /api/points` | 需令牌或本机直连 | 允许（偏移坐标，清零基站 ID，`masked: true`） | 查询筛选后的轨迹点 |
| `GET /api/grid` | 需令牌或本机直连 | 允许（基于偏移后样点重算栅格，`dominant_cell_id: null`） | 按米级地理网格聚合 RSRP/SINR 均值与补传数 |
| `GET /api/alerts` | 需令牌或本机直连 | 允许（偏移坐标，清零基站 ID） | 查询连续弱信号告警记录 |
| `GET /api/export.csv` | 需令牌或本机直连 | **拒绝（401）** | 导出带 UTF-8 BOM 的 CSV |
| `GET /api/export.geojson` | 需令牌或本机直连 | **拒绝（401）** | 导出标准 GeoJSON FeatureCollection |
| `POST /api/ingest` | 需令牌 + JSON | **拒绝（401）** | 供 `serial_bridge.py` 或授权脚本写入采样帧 |
| `POST /api/simulate` | 需令牌 + JSON | **拒绝（401）** | 注入 39 个模拟点 |
| `POST /api/clear` | 需令牌 + JSON | **拒绝（401）** | 按设备或全量清理数据库记录 |

## 7. 源码模块职责速查

| 文件 | 职责 |
| :--- | :--- |
| `micropython/cell_probe/cell_probe.py` | 设备端主应用类 `CellProbeApp`、MQTTS TLS 证书校验、4G/GNSS 编排与运动调度 |
| `micropython/cell_probe/storage.py` | `ProbeStorage`（断网补传）与 `TripLog`（完整行程）抽象，屏蔽 SD/UFS 差异 |
| `micropython/cell_probe/probe_sensors.py` | 驱动 LIS2DH12、AHT20、ADC 光敏、三色 LED、`SW` 按键与可选 ST7735 屏幕 |
| `server/security.py` | 管理令牌读取与恒定时间比对、多 Origin 校验、安全响应头、公开只读大偏移与基站字段脱敏 |
| `server/probe_engine.py` | SQLite WAL 数据表、`+QENG` 小区行正则解析、停留过滤、网格聚合与 CSV/GeoJSON 导出 |
| `server/mqtt_lite.py` | 零依赖 MQTT 3.1.1 TCP 客户端（认证、自动重连、心跳、QoS 0/1 编解码） |
| `tools/deploy_probe.py` | 自动打断/硬复位、分片上传 `.py`/`.pem`（跳过 `*.example.py`）、CRC32 校验与日志监视 |
| `tools/serial_bridge.py` | 读取串口清洗 ANSI 码，提取 `[PROBE_JSON]` 与 `+QENG` 行并携带令牌推给后端 |
| `tools/pull_board_trip.py` | 通过 Raw REPL 导出板载 `trip_log.jsonl`，直接落盘 SQLite + CSV + GeoJSON |
| `tools/build_standalone_web.py` | 把 `web/vendor/` 的 CSS 和 JS 全部内联进 `web/index.html` 生成 `web/mobile_standalone.html` |
