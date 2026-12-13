# 硬件上手与复现指南

按下面顺序操作，可以从拆箱组装一路跑到网页出图。手里暂时没有硬件的话，可以直接跳到第 3 节先跑本地模拟看板，或先打开作者部署的在线只读演示站 [https://probe.northpoleforce.top](https://probe.northpoleforce.top) 看实时界面。

## 1. 物料清单（BOM）

| 物料名称 | 型号与规格 | 数量 | 是否必需 | 说明 |
| :--- | :--- | :---: | :---: | :--- |
| 移远 4G 物联网载板 | UniKnect Gen1 Pro（QADP-EC200UCNAA-Arduino） | 1 块 | 必需 | 集成 EC200U LTE Cat.1 模组、GNSS、eSIM、传感器与 TF 卡槽 |
| 主控开发板 | STM32 NUCLEO-F413ZH（已刷 MicroPython 1.27 固件） | 1 块 | 必需 | 通过标准 Arduino 排针与载板直接叠插 |
| 4G LTE 主天线 | 4G 全频段胶棒或 FPC 天线，SMA 公头（内螺内针） | 1 根 | 必需 | 接载板 `J101`，切勿不接天线开机发射 |
| 无源 GNSS 定位天线 | GPS 与北斗双模无源陶瓷或吸盘天线，SMA 公头 | 1 根 | 必需 | 接载板 `J102`，测试时尽量放窗外或户外开阔处 |
| 5V 电源与供电线 | 5V/2A 及以上适配器或支持小电流常亮的充电宝 | 1 套 | 必需 | 接载板 `J201`（DC005）或 `J403`（Type-C），严禁接入 9V 或 12V 电源 |
| Micro-USB 数据线 | 带数据传输功能的标准线缆 | 1 根 | 必需 | 接 NUCLEO 顶部的 `CN1`，用于烧录代码和看日志 |
| 流量卡 | 板载内置 eSIM，或普通 4G Nano SIM 卡 | 1 张 | 必需 | 默认走内置 eSIM，也可切换外置卡槽 |
| MicroSD（TF）卡 | 8 GB 到 32 GB，FAT32 格式 | 1 张 | 可选 | 插 `SD1` 做大容量缓存；不插卡会自动降级用模组内置 UFS |
| 1.8 寸 TFT LCD 扩展屏 | ST7735S Arduino Shield（160x128 RGB565） | 1 块 | 可选 | 叠插在最顶层显示实时数值；不接屏程序自动跳过 |

主控板需要先刷入移远官方的 UniKnect MicroPython 固件，获取方式见 [quectel-develop/uniknect-micropython](https://github.com/quectel-develop/uniknect-micropython)。

## 2. 硬件组装与拨码核对

将 QADP 载板对准 NUCLEO-F413ZH 的 Arduino 排针垂直插紧即可，不需要飞线焊接。可选的 ST7735 屏幕叠插在最顶层（V1.0 旧版载板的模组复位脚与屏幕 CS 脚同在 `D10`，刷屏可能触发模组复位；V1.1 载板已将模组复位改到 `D9`）。

通电前对照实物丝印核对下面 6 个拨码和跳线：

| 丝印编号 | 所在位置 | 正确状态 | 作用说明 |
| :--- | :--- | :--- | :--- |
| `S201` | QADP 电源切换开关 | 拨至 `DC/USB` 侧 | 由 `J201` 或 `J403` 独立 5V/2A 供电；拨到 `ARDU` 侧容易因电流不足导致重启 |
| `S501` | QADP SIM 切换开关 | 内置卡拨 `ESIM`，外置卡拨 `USIM` | 通电中拨动后需要重启模组才会重新识卡 |
| `S502` | QADP I2C 切换开关 | 拨至 `MCU`（或 `ARDU`）侧 | 把 LIS2DH12 和 AHT20 挂到 STM32 的 `I2C(1)` 上 |
| `J308` | QADP 串口跳线 | `1-3`、`2-4` 短接 | 连通 EC200U 主串口到 STM32 的 `USART6`（`PG9/PG14`） |
| `J202` | QADP 自动开机跳线 | 短接 | 上电即自动开机；不短接则每次要长按 `S204 (PWRKEY)` 2 秒以上 |
| `JP3` | NUCLEO 供电跳线 | 保持 `3-4 (U5V)` 短接 | 允许通过 `CN1` USB 口给 STM32 主控供电 |

接线顺序：先拧紧 `J101` 的 4G 主天线和 `J102` 的无源 GNSS 天线，再接电源。`J103` 是辅助 Wi-Fi 扫描口，本项目不用，可以空置。

## 3. 准备电脑环境并先试跑模拟看板

在 Linux 或 macOS 终端执行：

```bash
git clone https://github.com/northpoleforce/uniknect-cell-probe.git
cd uniknect-cell-probe
pip install -r requirements.txt
```

先不接开发板，用内置模拟数据跑一遍看板，确认 Python 环境和浏览器渲染正常：

```bash
./scripts/start_dashboard.sh --no-mqtt --sim
```

终端会打印本机监听地址（默认 `http://127.0.0.1:8088`）。浏览器打开后即可看到 39 个模拟点位、网格热力图、弱覆盖告警和回放滑块。按 `Ctrl+C` 停止。

## 4. 配置探针参数并刷入开发板

设备端默认配置在 [micropython/cell_probe/config.py](../micropython/cell_probe/config.py)。

- **本地桌面或公共测试 Broker 试跑**：修改 `DEVICE_ID`（避免与公共测试服务器上的其他设备撞名）即可；如果不走 MQTT，下一步直接用 USB 串口桥接。
- **连接自建私有 MQTTS 8883 服务器（推荐长期使用）**：复制 [micropython/cell_probe/secrets_local.example.py](../micropython/cell_probe/secrets_local.example.py) 为同目录下的 `secrets_local.py`（已在 `.gitignore` 中排除，不会误提交到 Git），填入私有 MQTTS 域名和设备专属密码：

```python
MQTT_BROKER = "mqtt-ingest.example.com"
MQTT_PORT = 8883
MQTT_USE_TLS = True
MQTT_TLS_VERIFY = True
MQTT_CA_FILE = "/flash/isrg_ca.pem"
MQTT_USER = "probe_01"
MQTT_PASSWORD = "replace-with-strong-random-password"
ALLOW_REMOTE_CLEAR_TRIP = False
```

给载板 `J201` 或 `J403` 接上 5V/2A 电源，再用 Micro-USB 线把 NUCLEO 顶部 `CN1` 连到电脑。在 Linux 上确认串口出现：

```bash
ls -l /dev/ttyACM*
```

如果普通用户缺少串口读写权限，可以把当前用户加进 `dialout` 组（重新登录后生效），或者直接由刷机脚本调用 `setfacl` 临时授权：

```bash
sudo usermod -aG dialout "$USER"
```

运行一键刷机脚本：

```bash
./scripts/flash_and_run.sh /dev/ttyACM0
```

脚本会自动切入 Raw REPL，分片上传 `micropython/cell_probe/` 下的全部业务 `.py` 文件、根证书 `isrg_ca.pem` 以及本地 `secrets_local.py`（自动跳过 `*.example.py` 模板），逐个核对 CRC32，然后软复位进入实时日志监控。

如果提示等待手动复位，按一下 NUCLEO 板上的黑色 `RESET (B2)` 键即可。看到类似输出说明采样与发布正常：

```text
[MQTT] connected to mqtt-ingest.example.com port= 8883 tls= True
[PROBE] #1 rsrp=-90 sinr=14.0 csq=16 fix=3D sat=10 mot=0 pub=True q=0B trip=312B alert=False
```

指示灯含义：绿灯常亮表示 4G 在线，蓝灯表示 GNSS 拿到有效定位，红灯表示触发弱覆盖告警或正处于断网本地缓存状态。短按蓝色用户键 `B1 (PC13)` 可立即触发一次采样。

## 5. 启动实时看板

按当前网络环境选择：

### 方式 A：USB 串口桥接（本地调试最稳妥）

很多公司或校园网会拦截出站 MQTT 端口，最稳的做法是通过 USB 串口把 `[PROBE_JSON]` 行与 `+QENG` 小区信息直接转发给本地后端：

```bash
./scripts/start_dashboard.sh --no-mqtt --serial
```

该模式会自动清理旧的仿真设备 `sim_probe_01`，避免和真实设备所在城市混淆。如果想同时保留仿真点，追加 `--keep-sim`。

### 方式 B：订阅私有或公共 MQTT Broker

当本机可以连通目标 Broker 时，去掉 `--no-mqtt`：

```bash
# 使用默认公共测试 Broker（仅限非敏感测试数据）
./scripts/start_dashboard.sh --broker broker.emqx.io

# 或者通过环境变量提供私有 Broker 凭据
export UNIKNECT_MQTT_USER="probe_srv"
export UNIKNECT_MQTT_PASSWORD="your-server-mqtt-password"
./scripts/start_dashboard.sh --broker 127.0.0.1 --mqtt-port 1884
```

拔掉电脑带出门使用请看 [portable-field-guide.md](portable-field-guide.md)；公网长期在线与安全加固请看 [cloud-deployment.md](cloud-deployment.md)。

## 6. 跑一遍全量验收

改完配置或代码后，运行一键验收脚本确认没有引入回归：

```bash
./scripts/verify_acceptance.sh
```

脚本会依次检查 Python、Shell、前端内联 JS 语法，运行 39 项单元测试与安全集成测试，并拉起临时后端完成全接口写入和导出闭环验证。

Windows 环境若不使用 WSL，可以直接调用底层 Python 脚本（将 `COM3` 换为设备管理器中的实际端口）：

```powershell
python tools\deploy_probe.py --port COM3 --reboot --monitor
python server\app.py --host 127.0.0.1 --port 8088 --no-mqtt
python tools\serial_bridge.py --port COM3 --url http://127.0.0.1:8088/api/ingest
```
