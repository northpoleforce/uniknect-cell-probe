# 新手复现与硬件上手指南

按顺序跟着做，就能从拆箱一路跑到网页出图。如果板子还没到手，直接跳到第 3 节先跑本地模拟看板。

## 1. 物料清单（BOM）

| 物料名称 | 型号与规格 | 数量 | 是否必需 | 说明 |
| :--- | :--- | :---: | :---: | :--- |
| 移远 4G 物联网载板 | UniKnect Gen1 Pro（QADP-EC200UCNAA-Arduino） | 1 块 | 必需 | 集成 EC200U LTE Cat.1 模组、GNSS、eSIM、传感器与 TF 卡槽 |
| 主控开发板 | STM32 NUCLEO-F413ZH（已刷 MicroPython 1.27 固件） | 1 块 | 必需 | 通过标准 Arduino 排针与载板直接叠插 |
| 4G LTE 主天线 | 4G 全频段胶棒或 FPC 天线，SMA 公头（内螺内针） | 1 根 | 必需 | 接载板 `J101`，切勿空载开机发射 |
| 无源 GNSS 定位天线 | GPS 与北斗双模无源陶瓷或吸盘天线，SMA 公头 | 1 根 | 必需 | 接载板 `J102`，尽量放窗外或户外开阔处 |
| 5V 电源与供电线 | 5V/2A 及以上适配器或支持小电流常亮的充电宝 | 1 套 | 必需 | 接载板 `J201`（DC005）或 `J403`（Type-C），严禁接入 9V 或 12V 电源 |
| Micro-USB 数据线 | 带数据传输功能的标准线缆 | 1 根 | 必需 | 接 NUCLEO 顶部的 `CN1`，用于烧录代码和看日志 |
| 流量卡 | 板载内置 eSIM，或普通 4G Nano SIM 卡 | 1 张 | 必需 | 默认走内置 eSIM，也可切换外置卡槽 |
| MicroSD（TF）卡 | 8 GB 到 32 GB，FAT32 格式 | 1 张 | 可选 | 插 `SD1` 做大容量缓存；不插卡会自动降级用模组内置 UFS |
| 1.8 寸 TFT LCD 扩展屏 | ST7735S Arduino Shield（160x128 RGB565） | 1 块 | 可选 | 叠插在最顶层显示实时数值；不接屏程序自动跳过 |

主控板需要先刷入移远官方的 UniKnect MicroPython 固件，获取方式见 [quectel-develop/uniknect-micropython](https://github.com/quectel-develop/uniknect-micropython)。

## 2. 硬件组装与拨码核对

将 QADP 载板对准 NUCLEO-F413ZH 的 Arduino 排针垂直插紧即可，不需要飞线焊接。可选的 ST7735 屏幕叠插在最顶层（注意：V1.0 旧版载板的模组复位脚与屏幕 CS 脚同在 `D10`，刷新屏幕可能触发模组复位；V1.1 载板已将模组复位改到 `D9`）。

通电前先对照实物丝印检查下面 6 个拨码和跳线：

| 丝印编号 | 所在位置 | 正确状态 | 作用说明 |
| :--- | :--- | :--- | :--- |
| `S201` | QADP 电源切换开关 | 拨至 `DC/USB` 侧 | 由 `J201` 或 `J403` 独立 5V/2A 供电；拨到 `ARDU` 侧容易因电流不足导致重启 |
| `S501` | QADP SIM 切换开关 | 内置卡拨 `ESIM`，外置卡拨 `USIM` | 通电中拨动后需要重启模组才会重新识卡 |
| `S502` | QADP I2C 切换开关 | 拨至 `MCU`（或 `ARDU`）侧 | 把 LIS2DH12 和 AHT20 挂到 STM32 的 `I2C(1)` 上 |
| `J308` | QADP 串口跳线 | `1-3`、`2-4` 短接 | 连通 EC200U 主串口到 STM32 的 `USART6`（`PG9/PG14`） |
| `J202` | QADP 自动开机跳线 | 短接 | 上电即自动开机；不短接则每次要长按 `S204 (PWRKEY)` 2 秒以上 |
| `JP3` | NUCLEO 供电跳线 | 保持 `3-4 (U5V)` 短接 | 允许通过 `CN1` USB 口给 STM32 主控供电 |

天线连接顺序：先把 4G 主天线拧紧在 `J101`，无源 GNSS 天线拧紧在 `J102`，然后再接电源。`J103` 是辅助 Wi-Fi 扫描口，本项目不用，可以空置。

## 3. 准备电脑环境并先试跑模拟看板

在 Linux 或 macOS 终端执行：

```bash
git clone https://github.com/northpoleforce/uniknect-cell-probe.git
cd uniknect-cell-probe
pip install -r requirements.txt
```

先不接开发板，用内置的模拟数据跑一遍看板，确认 Python 环境和浏览器渲染正常：

```bash
./scripts/start_dashboard.sh --no-mqtt --sim
```

终端会列出本机所有活跃网卡的地址（比如 `http://127.0.0.1:8088` 以及局域网 Wi-Fi IP），在浏览器打开任意一个地址，就能看到 39 个模拟采样点、网格热力图和弱覆盖告警。按 `Ctrl+C` 停止。

## 4. 修改探针配置并刷入开发板

打开 [micropython/cell_probe/config.py](../micropython/cell_probe/config.py)，按需调整前几项：

```python
DEVICE_ID = "probe_01"          # 多台设备同时测时改成不同编号
MQTT_BROKER = "broker.emqx.io"  # 默认公共测试 Broker；自建服务器请填你的公网 IP 或域名
MQTT_PORT = 1883
```

建议把 `DEVICE_ID` 改成不容易和别人撞名的字符串（比如 `probe_home_01`），因为默认走的是公共测试 Broker `broker.emqx.io`。如果你不想用公共 Broker，可以直接看 [cloud-deployment.md](cloud-deployment.md) 搭自己的私有 Mosquitto，或者在下一步先走 USB 串口模式。

把开发板 `J201` 或 `J403` 接上 5V/2A 电源，再把 NUCLEO 顶部的 `CN1` 用 Micro-USB 连到电脑。在 Linux 上确认串口出现：

```bash
ls -l /dev/ttyACM*
```

如果普通用户没有串口读写权限，一次性把自己加进 `dialout` 组（重新登录后生效），或者让刷机脚本自动用 `setfacl` 临时授权：

```bash
sudo usermod -aG dialout "$USER"
```

运行一键刷机脚本：

```bash
./scripts/flash_and_run.sh /dev/ttyACM0
```

脚本会通过 ST-LINK 虚拟串口自动切入 Raw REPL，按 128 字节分片把 `micropython/cell_probe/` 下的 7 个文件写进 `/flash`，逐个核对 CRC32，然后软复位进入实时日志监控。

如果提示等待手动复位，按一下 NUCLEO 板上的黑色 `RESET (B2)` 键即可。看到类似下面这行串口日志，就说明开发板已经开始正常采样了：

```text
[PROBE_JSON] {"dev":"probe_01","seq":1,"rsrp":-91,"sinr":14.5,"csq":16,"fix":"NONE","sat":0,"temp":30.2,"humi":62.1}
```

状态灯含义：绿灯表示 4G 在线，蓝灯表示 GNSS 拿到有效定位，红灯表示触发弱覆盖告警或正处于断网本地缓存状态。短按蓝色用户键 `B1 (PC13)` 可以立刻强制采样一次。

## 5. 启动实时看板

按当前网络环境二选一：

### 方式 A：USB 串口桥接（不依赖电脑外网 1883 端口）

很多公司或校园网会封掉 TCP 1883 端口，这时电脑端收不到公网 MQTT，最稳的做法是直接从 USB 串口读取 `[PROBE_JSON]` 行送给本地后端：

```bash
./scripts/start_dashboard.sh --no-mqtt --serial
```

该模式会自动清理旧的仿真设备 `sim_probe_01`，避免和真实设备所在城市混淆。如果想同时保留仿真点，加上 `--keep-sim`。

### 方式 B：通过 MQTT 远程接收 4G 上报

电脑网络能直连 1883 端口时，去掉 `--no-mqtt` 即可订阅对应 Broker：

```bash
# 使用默认公共测试 Broker
./scripts/start_dashboard.sh --broker broker.emqx.io

# 或者订阅你自建的私有 Broker
./scripts/start_dashboard.sh --broker your-server-ip
```

如果要拔掉电脑带出门，直接看 [portable-field-guide.md](portable-field-guide.md)。

## 6. 跑一遍全量验收

无论你是刚部署完环境，还是改了参数想确认没改坏，都可以跑一键验收：

```bash
./scripts/verify_acceptance.sh
```

脚本会依次执行 Python 语法检查、网页内联 JS 语法检查、10 个 `pytest` 单元测试与端到端用例，以及一次临时后端全接口写入和导出验证。全部显示 PASS 即说明环境无误。

Windows 用户如果不用 WSL，也可以直接调用底层 Python 脚本，把串口号换成设备管理器里的 `COMx`：

```powershell
python tools\deploy_probe.py --port COM3 --reboot --monitor
python server\app.py --host 0.0.0.0 --port 8088 --no-mqtt
python tools\serial_bridge.py --port COM3 --url http://127.0.0.1:8088/api/ingest
```
