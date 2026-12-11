# 用 4G 开发板做一个随身基站信号巡检探针

只看动手步骤或查接口表可以直接翻 [quickstart.md](quickstart.md) 和 [architecture.md](architecture.md)，这篇按实际做项目的顺序记下前因后果和实测结果。

## 故事背景

手机走到地下车库、电梯口或者高架桥下时，经常信号满格却刷不出网页，通话也断断续续。运营商平时排查这类盲区，要开着装满仪表的路测车沿街跑一遍，把每个位置的无线信号强度和经纬度对应起来，最后画出一张覆盖热力图。

我手头正好有一套移远 UniKnect Gen1 Pro 开发套件，板子上集成了 EC200U 4G Cat.1 模组、GNSS 卫星定位、三轴加速度计、温湿度传感器和 TF 卡槽。我想试试能不能直接用这套板子做一个巴掌大小的随身探针：出门插个充电宝就能自己跑，不用背电脑；沿途把 4G 信号质量和经纬度通过 MQTT 发到后端，进了隧道或地库断网时先存在板子本地，出来后再自动补传；掏出手机打开网页，就能看到清晰的信号热力图，放大到街道和楼栋级别也不模糊。

## 硬件怎么搭

整套探针采用三层叠插结构，不需要飞线焊接。底层是 ST 官方的 STM32 NUCLEO-F413ZH 主控板（Cortex-M4，100 MHz，320 KB RAM，1.5 MB Flash），刷入了移远定制的 MicroPython 1.27 固件；中间层是 QADP-EC200UCNAA-Arduino 载板，上面集成了 EC200U 模组、内置 eSIM 和外置 Nano SIM 卡槽、LIS2DH12 三轴加速度计、AHT20 温湿度传感器、GL5528 光敏电阻和 TF 卡槽；如果希望脱离手机直接看当前数值，还可以在最顶层再叠插一块 1.8 寸 ST7735 TFT 显示屏。

完整的物料表、6 个必查拨码开关（`S201`、`S501`、`S502`、`J308`、`J202`、`JP3`）以及引脚对照表已经拆出维护在 [quickstart.md](quickstart.md) 和 [architecture.md](architecture.md) 里，这里不再重复铺表。

## 几个关键的设计选择

动手写代码之前，我在实机上跑了一轮基础探测，结果直接决定了后面五个设计选择。

第一，射频指标直接取 RSRP 和 SINR，再顺带换算 CSQ。早期很多参考做法只发一条 `AT+CSQ`，拿到 0 到 31 的信号格数估算值，但在 4G 网络下 CSQ 混进了干扰噪声，经常出现“格数很高但发不出包”的情况。实机试下来，移远 MicroPython 封装的 `quectel.Network.get_signal()` 底层跑的就是 `AT+QENG="servingcell"`，直接返回 `(rsrp_dbm, sinr_raw)`，还不用去抢底层串口。按 EC200U 手册换算公式：

```text
SINR (dB) = sinr_raw / 2.0 - 23.5
```

看板按 RSRP 分四档颜色：高于 -85 dBm 为绿，-85 到 -100 dBm 为青，-100 到 -110 dBm 为橙，低于 -110 dBm 为红。连续 3 个点低于 -105 dBm 触发弱覆盖告警。

第二，用三轴加速度计控制采样节奏。人站在原地不动时，每 2 秒打一次点只会把一堆重复坐标堆在同一个格子里，浪费流量也让热力图失真。板载 LIS2DH12 持续计算三轴合加速度与标准重力 9.81 m/s² 的偏差以及前后帧差值，超过 0.65 就切入 2 秒高频采样并保持至少 15 秒窗口，停下来后自动降回 10 秒一次。

第三，本地做双轨文件存储。人刚钻进地库 4G 就断了，如果只靠内存队列，板子一重启数据全丢。我在 `storage.py` 里拆成两个文件：`probe_q.jsonl` 专管断网期间发不出去的数据，配一个游标文件 `probe_q.pos` 记录补传进度，有网后每次按批读 10 条发上去并打上 `backfill: true` 标记，发完再推进游标，全程不需要把整个文件读进 STM32 有限的 RAM；`trip_log.jsonl` 则始终记录整趟行程的每一帧，哪怕彻底脱离电脑和服务器，回家插上线跑一遍导出脚本就能拿回全部数据。启动时先探测 `SD:` TF 卡，没插卡就自动降级到模组内置的 `UFS:` 分区，并设好字节上限防写满。

第四，坐标系前后端同源纠偏。GNSS 吐出来的是 WGS-84 坐标，直接叠在高德地图上会偏几百米。我把 `wgs84_to_gcj02()` 同时放进了设备端 `geo.py`、Python 后端和前端页面里，切换底图时轨迹点和网格自动按底图坐标系重新投影。

第五，地图从栅格升级为真矢量，云端配正式 HTTPS。最初用高德栅格瓦片遇到两个头疼的问题：放大到 19 级会变全白，锁在 18 级再强行放大又会糊成马赛克。后来把默认底图换成 MapLibre GL 真矢量渲染，接入 OpenFreeMap 矢量瓦片（部署到自有云服务器时由 Nginx 做一层 7 天磁盘缓存 `/vec-ofm/`），拉到 Z22 时道路和文字由客户端 GPU 实时重绘，边缘很锐利；同时保留高德中文 POI 和高德卫星图方便随时切换。云端配合 `sslip.io` 与 Certbot 签出 Let's Encrypt 正式证书后，iOS Safari 和安卓 Chrome 都能直接放行手机 GPS 定位权限。

## 关键代码片段

主循环里的运动自适应调度与远程指令轮询（摘自 [micropython/cell_probe/cell_probe.py](../micropython/cell_probe/cell_probe.py)）：

```python
while True:
    self._poll_mqtt_commands()
    self._step_trip_sync()

    now_ms = time.ticks_ms()
    is_moving, g_delta = self.sensors.read_motion()
    if is_moving:
        self.motion_until_ms = time.ticks_add(now_ms, config.MOTION_HOLD_S * 1000)
    active_motion = is_moving or time.ticks_diff(self.motion_until_ms, now_ms) > 0
    interval_s = config.INTERVAL_MOTION_S if active_motion else config.INTERVAL_STATIC_S

    manual = self.sensors.consume_manual_trigger()
    due = (
        self.last_sample_ms == 0
        or time.ticks_diff(now_ms, self.last_sample_ms) >= interval_s * 1000
    )
    if manual or due:
        self.last_sample_ms = now_ms
        self.run_once(active_motion, g_delta)

    time.sleep_ms(200)
```

断网缓存写入和容量轮转（摘自 [micropython/cell_probe/storage.py](../micropython/cell_probe/storage.py)），其中 `seek(0, SEEK_END)` 用来避开 EC200U 追加写指针归零的问题：

```python
def append_line(self, path, text):
    f = self._File.open(path, "a")
    try:
        f.seek(0, self._File.SEEK_END)
        f.write(text.encode("utf-8"))
    finally:
        f.close()

def enqueue(self, record_dict):
    line = json.dumps(record_dict) + "\n"
    cur_size = self._b.file_size(self.data_file) if self._has_data else 0
    if cur_size + len(line) > self.max_bytes:
        self._b.remove(self.old_file)
        self._b.remove(self.data_file)
        self._save_cursor(0)
    self._b.append_line(self.data_file, line)
    self._has_data = True
```

后端 SQLite WAL 初始化（摘自 [server/probe_engine.py](../server/probe_engine.py)），让后台 MQTT 写入线程和前端轮询查询互不阻塞：

```python
self._conn = sqlite3.connect(db_path, timeout=10.0, check_same_thread=False)
self._conn.row_factory = sqlite3.Row
self._conn.execute("PRAGMA journal_mode=WAL")
self._conn.execute("PRAGMA synchronous=NORMAL")
```

## 10 小时实机连续测试数据

为了验证长时间稳定性，我把刷好固件的 `probe_01` 脱离电脑独立挂在 4G 网络上，从 2026 年 12 月 7 日 23:54:41 一直跑到 12 月 8 日 09:52:20（北京时间），连续跑了接近 10 个小时。以下数据直接从云端 SQLite 数据库统计得出：

| 实测项 | 统计结果 | 说明 |
| :--- | :--- | :--- |
| 连续运行时长 | 约 10 小时（2026-12-07 23:54 ~ 12-08 09:52） | 全程无重启、无内存溢出 |
| 累计入库采样帧数 | 3,490 条 | 全部经 4G 蜂窝网络实时上报 |
| GNSS 3D 有效定位 | 3,419 条 3D FIX，71 条冷启动 NONE（有效率 97.97%） | 窗边与户外稳定维持 3D 定位 |
| RSRP 信号强度 | 最低 -104 dBm，平均 -92.8 dBm，最高 -88 dBm | 良好区间占 93.4%，边缘区间占 6.6% |
| SINR 信噪比 | 最低 +9.0 dB，平均 +17.8 dB，最高 +22.0 dB | 链路干扰小，上报稳定 |
| GNSS 精度与星数 | HDOP 最低 0.8，平均 1.91；卫星数平均 11.6 颗，最高 17 颗 | 满足常规路测定位精度要求 |
| 环境旁路传感器 | 温度 29.6 ~ 33.8°C（均 30.9°C）；湿度 59.3 ~ 73.6%（均 68.6%） | AHT20 与光敏全程连续上报 |

下面截取 5 条脱敏后的原始样本（精确经纬度末三位已脱敏），对比窗边 3D 定位与室内冷启动状态：

| 序号 | UTC 时间 | 定位 | 星数 / HDOP | 坐标（脱敏示意） | RSRP (dBm) | SINR (dB) | CSQ 估算 | 温湿度与光敏 |
| :---: | :--- | :---: | :---: | :--- | :---: | :---: | :---: | :--- |
| #3535 | 2026-12-08T01:52:20Z | 3D | 8 / 1.5 | 22.54xxx, 113.92xxx | -89 | +16.5 | 17 | 32.9°C / 64.2% / 1.23V |
| #3534 | 2026-12-08T01:52:10Z | 3D | 10 / 1.4 | 22.54xxx, 113.92xxx | -89 | +16.5 | 17 | 32.9°C / 64.2% / 1.23V |
| #3533 | 2026-12-08T01:52:00Z | 3D | 11 / 1.4 | 22.54xxx, 113.92xxx | -89 | +16.0 | 17 | 32.9°C / 64.2% / 1.22V |
| #3532 | 2026-12-08T01:51:50Z | 3D | 11 / 1.3 | 22.54xxx, 113.92xxx | -89 | +15.5 | 17 | 32.9°C / 64.3% / 1.23V |
| #71 | 2026-12-07T16:05:50Z | NONE | 0 / 未定位 | null, null | -92 | +17.0 | 16 | 33.7°C / 59.3% / 1.03V |

专项验证结果：
- 断网缓存与补传：断网写入 2 条（304 B）后复网，分两批补传完毕（304 B -> 152 B -> 0 B），无丢行。
- 静态库压缩与缓存：803 KB 的 `maplibre-gl.js` 经 Nginx Gzip 后压缩至约 211.5 KB，开启 30 天缓存；`/vec-ofm/styles/liberty` 命中 7 天磁盘缓存（`HIT`）。
- 自动化测试：`./scripts/verify_acceptance.sh` 中 10 个 `pytest` 用例全部通过，前端内联 JS 语法校验通过。

## 踩过的坑与心得体会

开发联调中遇到的 6 个具体问题（EC200U 追加写指针归零、STM32 2000 年纪元差、ST-LINK 串口无流控丢包、高 HDOP 误滤、高德 Z19 透明白屏和手机 HTTP 定位拦截）我都整理进了 [troubleshooting.md](troubleshooting.md)，复现时可以直接查。

把这块板子真正带出门跑完这一圈，有三点体会比较实在：

一是硬件层面的供电和天线比代码更容易出毛病。早期遇到过模组莫名掉线重启，查了半天脚本没找到问题，最后发现是电脑 USB 口带载不够，4G 发射瞬间把电压拉垮了。换上独立 5V/2A 电源、把无源 GNSS 天线挪到窗外后，连跑 10 小时一条数据没丢。做嵌入式项目，先把供电、天线和拨码开关核对扎实，能省掉后面一大半查错时间。

二是不要凭桌面 Python 的经验假设模组固件的行为。不管是 `quectel.File('a')` 指针停在 0、`Network.get_signal()` 直接吐 `(RSRP, SINR_raw)`，还是板载 LIS2DH12 地址落在 `0x19`，都是先在板子 REPL 里跑几行小脚本试出来的。遇到拿不准的硬件行为，花五分钟做最小验证，比写完几百行业务代码再返工稳妥得多。

三是从“桌上能跑”走到“出门能用”，会倒逼整个系统变干净。只要真想插个充电宝出门测信号，你就不得不把断网补传、免电脑独立记录、手机 HTTPS 定位、强光下看清矢量地图和横竖屏单手操作这些细节一一补齐。改完之后，整套工具用起来确实顺手多了。
