# 实测踩坑记录与故障排查手册

前面 10 条是硬件开发、外场实测和云端安全加固过程中实际撞过的坑，后面附一张常见报错速查表。

## 1. 开发与加固过程中踩过的 10 个工程坑

### 坑 1：EC200U 的 `File.open(path, "a")` 会从文件头覆盖旧数据

现象：写断网缓存队列时按标准 Python 习惯用 `"a"` 模式打开已有文件追加，结果新记录每次都覆盖文件开头，补传时不断丢早期样本。

原因：在实机上写最小脚本验证发现，EC200U 底层 `ql_fopen(..., "a")` 打开已有文件时，文件指针默认停在偏移 `0`，不会自动跳到文件尾。

解决办法：在 `micropython/cell_probe/storage.py` 的 `append_line()` 里，每次以 `"a"` 打开文件后，显式执行一次 `f.seek(0, File.SEEK_END)` 再写入。

### 坑 2：STM32 MicroPython 的时间戳比 Unix 纪元少了 30 年

现象：板子上报的时间戳放到网页时间轴上全部显示成 1996 年或 2015 年。

原因：STM32 端口的 `time.gmtime(0)` 起点是 2000-01-01，比标准 Unix 时间戳（1970-01-01）少 `946684800` 秒；板子断电重启后内部 RTC 也会退回默认年份。

解决办法：在 `geo.py` 中统一给 MicroPython 时间戳补上 `946684800`；GNSS 首次拿到有效日期时间后立刻写进 `machine.RTC()` 校准时钟；尚未搜到星的室内样本标记 `ts_ok: false`，由后端入库时间 `recv_ts` 兜底。

### 坑 3：通过 ST-LINK 虚拟串口刷大文件容易丢字节和卡死

现象：开发板运行 `main.py` 主循环或模组底层输出调试日志时，用 Raw REPL 上传几 KB 的脚本容易超时或写残文件。

原因：NUCLEO-F413ZH 的 `USART3`（115200 bps）没有硬件流控，单次发送超过约 200 字节容易溢出缓冲；底层 C 固件的 `Log` 输出还会混进 REPL 响应流。

解决办法：
- `boot.py` 加入“按住蓝色 `SW` 键上电进入安全模式”的保护，`main.py` 留 1.5 秒宽限期。
- `tools/deploy_probe.py` 进 Raw REPL 后先执行 `Log().set_level(Log.NONE)` 静音底层日志，再用 Base64 分小块写入，最后逐文件比对 CRC32 并执行 `os.sync()`。

### 坑 4：室内或窗边真实 GNSS 定位被 `max_hdop=6.0` 静默滤空

现象：串口日志显示已拿到 3D 定位（`sat=5`，坐标正确），但网页地图上看不到真实位置，甚至聚焦去了默认演示城市。

原因：室内或窗边使用无源 GNSS 天线时，实测 `HDOP` 经常落在 `12 ~ 27` 之间，最初前后端默认设死了 `max_hdop=6.0`，把这些点全过滤掉了。

解决办法：前后端默认将 `max_hdop` 改为 `0`（不拦截已定位点），严格过滤留作下拉框可选项；`start_dashboard.sh --serial` 启动时自动清理旧的 `sim_probe_01` 仿真记录；点击“生成演示路测”时优先锚定最近真实定位所在城市。

### 坑 5：栅格地图放大到 Z19 全白，强行放大发糊，手机定位被拦截

现象：高德栅格瓦片拉到 19 级变全白，锁在 18 级拉伸又发糊；手机打开纯 HTTP 网页点定位按钮直接报错。

原因：高德在 `z >= 19` 时仍返回 `HTTP 200`，但包体是一张 179 字节的全透明 PNG，Leaflet 误以为加载成功。手机端是因为 iOS Safari 和安卓 Chrome 要求定位 API 运行在 HTTPS 安全上下文中，且 iOS 要求在点击事件回调内同步触发 `getCurrentPosition`。

解决办法：引入 MapLibre GL 真矢量渲染引擎（支持放大到 Z22），云端由 Nginx 给 OpenFreeMap 矢量瓦片做 7 天磁盘缓存（`/vec-ofm/`，并收敛为单域 CORS 防盗刷），同时保留高德中文地名与卫星底图一键切换。云端签发 Let's Encrypt 正式 HTTPS 证书，前端在点击回调中同步触发定位，被拒或处于非 HTTPS 时回退到板载 GNSS 坐标并给出系统授权指引。

### 坑 6：重复运行 `start_dashboard.sh` 报 `Address already in use`

现象：上次看板进程没退干净时，再次运行 `./scripts/start_dashboard.sh` 直接抛出端口占用异常。

解决办法：在 `server/app.py` 启用 `allow_reuse_address = True` 并在受认证的 `/api/health` 返回 `pid`；`start_dashboard.sh` 启动前检查端口，如果占用者是旧的 `server/app.py` 则清理替换，若是其他程序则提示更换 `--port`。

### 坑 7：STM32 跑 MQTTS 8883 首次 TLS 握手耗时 40 秒

现象：启用 `tls.CERT_REQUIRED` 校验证书后，STM32F413（100 MHz Cortex-M4）用软件 mbedTLS 首次握手花了超过 40 秒，接近连接超时上限。

原因：CA 证书文件里把 RSA-4096 的 `ISRG Root X1` 排在前面，而 Let's Encrypt 签出的证书链本身支持纯 ECDSA（`ISRG Root X2`），软件 mbedTLS 尝试验证 RSA-4096 链非常耗时。

解决办法：在 `micropython/cell_probe/isrg_ca.pem` 中将轻量的 ECDSA 根证书 `ISRG Root X2` 放在最前面、保留 `ISRG Root X1` 兜底，并在发起 TLS 连接前调用 `gc.collect()` 清理连续堆空间。实测首次握手时间降至 10 秒以内，连上后走长连接对称加密发包几乎无感。

### 坑 8：Debian 13（OpenSSL 3.5）源站开启 Cloudflare mTLS 回源报 `525`

现象：在 Cloudflare 开启 `Authenticated Origin Pulls` 并在源站 Nginx 启用 `ssl_verify_client on;` 后，访问经 Cloudflare 代理的站点返回 `HTTP 525`，Nginx 调试日志记录 `SSL_do_handshake() failed (SSL: error:0A0000BA:SSL routines::bad cipher)`。

原因：一是 Cloudflare 托管级客户端证书需要开启区域设置 `tls_client_auth = on`（而非仅开空的自定义上传开关），且其 CA 证书 `pathlen:2` 需配 `ssl_verify_depth 2;`；二是 Debian 13 自带的 OpenSSL 3.5 在配合 `ssl_prefer_server_ciphers on` 与 TLS 会话票据复用时，与 Cloudflare BoringSSL 回源握手发生套件协商冲突。

解决办法：确认开启 Cloudflare 区域级 `tls_client_auth = on`，源站 Nginx 配置 `ssl_verify_depth 2;`、`ssl_prefer_server_ciphers off;`、`ssl_session_tickets off;` 并显式指定现代高强度 AEAD `ssl_ciphers`（不降低安全等级），问题立即解决。

### 坑 9：断电冷启动接充电宝时 MQTTS 报证书在未来生效、且 1.8 寸屏易卡白屏

现象：接电脑调试一切正常，但拔电换接充电宝后，要么屏幕不亮，要么亮起后一直停在全白屏且云端收不到数据；连串口查看日志报 `[MQTT] connect failed: The certificate validity starts in the future`。

原因：
1. NUCLEO-F413ZH 在 `JP1=OFF` 下插充电宝无 USB 主机枚举，`U4 (ST890)` 关断导致 `+5V` 无输出（黑屏）；QADP 侧 `D201` 二极管又阻断了从载板向底板反送电。
2. 即使短接 `JP1` 通电，旧版 `CellProbeApp.__init__()` 在初始化 LCD 与 `net.init()` 之前先调 `ProbeStorage()` 访问 EC200U，冷上电时 EC200U 尚未就绪易导致界面停在初始白屏。
3. 断电后 STM32 RTC 退回 `2015-01-01`，室内尚未拿到 GNSS 定位时，`tls.CERT_REQUIRED` 校验证书有效期会直接拒绝 2026 年签发的证书。

解决办法：
- 户外用双口充电宝分接 QADP 与 NUCLEO `CN1` 并短接 `JP1`（详见 [portable-field-guide.md](portable-field-guide.md)）。
- 固件调整冷启动顺序：开机第一步先初始化 ST7735 清黑屏并分阶段显示进度（`Init 4G -> Sync RTC -> Storage -> GNSS`），再带重试地执行 `net.init()` 与 4G HTTP `HEAD` 校时（`geo.sync_clock_via_http()`），等 RTC 校到当前年份且模组就绪后再初始化存储和发起 MQTTS 8883 握手。

### 坑 10：EC200U `File.listdir("*")` 超过 7 个文件会截断导致 UFS 写满不轮转

现象：模组内置 UFS 长期运行后报 `can not open or create file`，`File.statvfs("UFS")` 剩余空间为 `0`，但 `File.listdir("*")` 只列出前 7 个文件，根本看不到 `trip_log.jsonl`。

原因：移远 MicroPython 底层 `File.listdir("*")` 对通配查询返回条数有截断上限（实测 7 条），一旦 UFS 里文件数超过 7 个，`storage.py` 靠通配列表查不到 `trip_log.jsonl` 的真实大小，误判为 0 字节而跳过自动轮转。

解决办法：在 `storage.py` 中优先按精确文件名调用 `File.listdir(path)`（`AT+QFLST="trip_log.jsonl"` 不受截断影响），并结合 `File.statvfs("UFS")` 检测剩余空间，不足 16 KB 时提前轮转清理旧日志。

## 2. 常见故障速查表

| 现象 | 常见原因 | 处理方式 |
| :--- | :--- | :--- |
| 上电后指示灯闪烁、模组反复重启 | 供电不足或 `S201` 拨错位置 | 把 `S201` 拨到 `DC/USB` 侧，用 5V/2A 电源接 `J201` / `J403` |
| `/dev/ttyACM0` 报 Permission denied | 当前 Linux 用户无串口权限 | 执行 `sudo usermod -aG dialout "$USER"` 重登，或用 `flash_and_run.sh` 自动授权 |
| 刷机卡在连接 Raw REPL | 板子处于主循环或高频日志干扰 | 按住蓝色 `SW` 键不放，点按黑色 `RESET` 键 1 秒后松手进安全模式再刷 |
| 串口一直显示 `fix=NONE sat=0` | 室内钢筋混凝土遮挡卫星信号 | 将 `J102` 无源 GNSS 天线移至窗外或户外开阔处，等待 30 ~ 90 秒冷启动 |
| 开发板连接 MQTTS 8883 报错 | CA 缺失、域名被 Cloudflare 代理或密码错误 | 确认 `/flash/isrg_ca.pem` 存在、设备子域为仅 DNS 灰云、且与 `/etc/mosquitto/passwd_public` 一致 |
| 4G 一直注网失败 | 未接主天线、`S501` 拨错或流量卡欠费 | 确认 `J101` 拧紧 4G 主天线；核对 `S501`（`ESIM`/`USIM`），切换后断电重启 |
| 手机点定位按钮提示权限被拒 | 非 HTTPS 访问或系统级定位开关未开 | 确认用 `https://` 访问；在系统设置中为浏览器开启精确位置权限 |
| 接上 1.8 寸 LCD 屏幕后模组不断复位 | V1.0 旧载板模组复位脚与屏幕 CS 脚同占 D10 | 在 `config.py` 中设 `ENABLE_LCD = False` 并拆下屏幕，或更换 V1.1 载板 |
| 接充电宝后屏幕全黑或全白 | 未给底板供电 / `JP1` 未短接 / 充电宝轻载关机 | 双口分别供 QADP 与 NUCLEO `CN1`、短接 `JP1`、开启充电宝小电流模式；核对底板绿灯 `LD6` |
| 改完 `web/index.html` 后 CI 报 diff 失败 | 忘记同步重建单文件离线版 | 运行 `python3 tools/build_standalone_web.py` 并提交更新后的 `web/mobile_standalone.html` |
