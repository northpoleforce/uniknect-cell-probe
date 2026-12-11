# 实测踩坑记录与故障排查手册

前面 6 条是开发和外场实测时亲手撞过的坑，后面附一张常见报错速查表。

## 1. 开发过程中踩过的 6 个工程坑

### 坑 1：EC200U 的 `File.open(path, "a")` 会从文件头覆盖旧数据

现象：写断网缓存队列时按标准 Python 习惯用 `"a"` 模式打开已有文件再追加，结果每次新写入的记录都覆盖了文件开头，补传时一直丢早期样本。

原因：在实机上写最小用例验证发现，EC200U 底层 `ql_fopen(..., "a")` 打开已有文件时，文件指针默认停在偏移 `0`，没有自动移到文件末尾。

解决办法：在 `micropython/cell_probe/storage.py` 的 `append_line()` 里，每次以 `"a"` 打开文件后，强制执行一次 `f.seek(0, File.SEEK_END)` 再写入。

### 坑 2：STM32 MicroPython 的时间戳比 Unix 纪元少了 30 年

现象：板子发上来的时间戳放到网页时间轴上全部显示成 1996 年或 2015 年。

原因：STM32 端口的 `time.gmtime(0)` 起点是 2000-01-01，比标准 Unix 时间戳（1970-01-01）少了 `946684800` 秒；而且板子断电重启后内部 RTC 会退回默认年份。

解决办法：在 `geo.py` 中统一给 MicroPython 时间戳加上 `946684800`；GNSS 首次拿到有效日期时间后立刻写进 `machine.RTC()` 校准本地时钟；还没搜到星的室内样本则打上 `ts_ok: false`，由后端入库时间 `recv_ts` 兜底。

### 坑 3：通过 ST-LINK 虚拟串口刷大文件容易丢字节和卡死

现象：开发板一旦运行 `main.py` 死循环，或者模组底层正在往串口刷调试日志，直接用 Raw REPL 上传几 KB 的脚本经常超时、截断，写出一半坏代码。

原因：NUCLEO-F413ZH 的 `USART3`（115200 bps）没有硬件流控，单次发送超过约 200 字节容易溢出缓冲；同时底层 C 固件的 `Log` 输出会混进 REPL 响应流。

解决办法：
- `boot.py` 加入“按住蓝色 `SW` 键上电进入安全模式”的救砖机制，`main.py` 留 1.5 秒宽限期。
- `tools/deploy_probe.py` 进 Raw REPL 后先执行 `Log().set_level(Log.NONE)` 静音底层日志，再用 Base64 分小块写入，最后逐文件比对 CRC32 并执行 `os.sync()`。

### 坑 4：室内或窗边真实 GNSS 定位被 `max_hdop=6.0` 静默滤空

现象：串口日志明明显示板子拿到了真实 3D 定位（`sat=5`，坐标正确），可网页地图上一直不显示真实位置，甚至跳去了默认演示城市。

原因：室内或窗边用无源 GNSS 天线时，实测 `HDOP` 经常落在 `12 ~ 27` 之间，而最初后端和前端默认写死了 `max_hdop=6.0`，把这些真实点全过滤掉了；界面又默认把旧的仿真点画了出来。

解决办法：后端和前端默认将 `max_hdop` 设为 `0`（不拦截已定位点），把严格过滤留作下拉框可选项；`start_dashboard.sh --serial` 启动时自动清理旧的 `sim_probe_01` 仿真记录；点击“生成演示路测”时优先锚定最近一次真实设备定位所在城市。

### 坑 5：栅格地图放大到 Z19 全白，强行放大又糊，手机定位还被拦截

现象：使用高德栅格瓦片拉到 19 级时屏幕变全白；锁在 18 级再放大只是像素拉伸，路名糊成一片；在手机上打开纯 HTTP 地址点定位按钮直接报错。

原因：抓包发现高德在 `z >= 19` 时依然返回 `HTTP 200`，但内容是一张 179 字节的全透明空白 PNG，Leaflet 以为加载成功了所以不会缩回 18 级。手机端则是因为 iOS Safari 和安卓 Chrome 要求定位接口必须在 HTTPS 安全上下文中调用，且 iOS 要求在用户点击事件回调内同步触发 `getCurrentPosition`，前面不能夹异步 `await`。

解决办法：引入 MapLibre GL 真矢量渲染引擎（支持无损放大到 Z22），云端通过 Nginx 给 OpenFreeMap 矢量瓦片做 7 天磁盘缓存（`/vec-ofm/`），同时保留修正参数后的高德中文地名底图（`webrd0{s}...&scale=2&style=8`）供随时切换。云端挂上 Let's Encrypt 正式 HTTPS 证书，点击定位按钮时在同步回调内直接发起定位，被拦截或处于纯 HTTP 时自动回退到板载 GNSS 坐标并给出系统设置指引。

### 坑 6：重复运行 `start_dashboard.sh` 报 `Address already in use`

现象：上次看板进程没退干净，或者脚本后台退出慢了一拍，再次运行 `./scripts/start_dashboard.sh` 直接抛出 `OSError: [Errno 98] Address already in use`。

解决办法：在 `server/app.py` 启用 `allow_reuse_address = True` 并在 `/api/health` 返回当前进程 `pid`；`start_dashboard.sh` 启动前主动检查目标端口，如果是旧的 `server/app.py` 实例则自动清理替换，若是别的程序占着端口则直接提示换 `--port` 退出，避免误杀无关服务。

## 2. 常见故障速查表

| 现象 | 常见原因 | 处理方式 |
| :--- | :--- | :--- |
| 上电后指示灯闪烁、模组反复重启 | 供电不足或 `S201` 拨错位置 | 把 `S201` 拨到 `DC/USB` 侧，用 5V/2A 适配器或充电宝接 `J201` / `J403` |
| `/dev/ttyACM0` 报 Permission denied | 当前 Linux 用户无串口读写权限 | 执行 `sudo usermod -aG dialout "$USER"` 后重新登录，或直接运行 `flash_and_run.sh`（自动 `setfacl`） |
| 刷机卡在连接 Raw REPL | 板子处于死循环或正在输出高频日志 | 按住蓝色 `SW` 键不放，点按黑色 `RESET` 键 1 秒后松手进入安全模式，再重跑 `flash_and_run.sh` |
| 串口一直显示 `fix=NONE sat=0` | 室内钢筋混凝土遮挡卫星信号 | 把 `J102` 无源 GNSS 天线移至窗外或户外空旷处，等待 30 ~ 90 秒冷启动 |
| 电脑端看板收不到公网 MQTT 数据 | 所在局域网/公司网封禁了出站 TCP 1883 | 改用 `./scripts/start_dashboard.sh --no-mqtt --serial` 走 USB 串口桥接，或部署到公网 VPS |
| 4G 一直注网失败 | 未接主天线、`S501` 拨错或流量卡欠费 | 确认 `J101` 拧紧 4G 主天线；核对 `S501` 与实际用卡（`ESIM`/`USIM`）一致，切换后断电重启 |
| 手机点定位按钮提示权限被拒 | 非 HTTPS 访问或系统级定位开关未开 | 确认通过 `https://` 访问；iOS 到“设置 -> 隐私与安全性 -> 定位服务 -> Safari 网站”开精确位置；安卓点地址栏左侧图标允许位置权限 |
| 接上 1.8 寸 LCD 屏幕后模组不断复位 | V1.0 旧载板的模组复位脚与屏幕 CS 脚同占 D10 | 在 `config.py` 中设 `ENABLE_LCD = False` 并拆下屏幕，或更换 V1.1 载板 |
| 改完 `web/index.html` 后 CI 报 diff 失败 | 忘记同步更新单文件离线版 | 运行 `python3 tools/build_standalone_web.py` 并提交更新后的 `web/mobile_standalone.html` |
