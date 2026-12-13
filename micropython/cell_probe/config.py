# config.py - 基站信号巡检探针配置

DEVICE_ID = "probe_01"

# MQTT 服务器配置（默认使用公共测试 Broker，开箱可跑；自建私有服务器建议启用 MQTTS 8883 + 证书校验 + 独立凭据）
MQTT_BROKER = "broker.emqx.io"
MQTT_PORT = 1883
MQTT_USER = None
MQTT_PASSWORD = None
MQTT_USE_TLS = False
MQTT_TLS_VERIFY = True
MQTT_CA_FILE = "/flash/isrg_ca.pem"
MQTT_CONNECT_TIMEOUT_S = 20
MQTT_KEEPALIVE = 60
MQTT_TOPIC = "uniknect/cell_probe/" + DEVICE_ID + "/telemetry"
MQTT_CMD_TOPIC = "uniknect/cell_probe/" + DEVICE_ID + "/cmd"
MQTT_STATUS_TOPIC = "uniknect/cell_probe/" + DEVICE_ID + "/status"
ALLOW_REMOTE_CLEAR_TRIP = False

# 采样周期策略（秒）
INTERVAL_MOTION_S = 2      # 运动状态高频采样间隔
INTERVAL_STATIC_S = 10     # 静止状态降频采样间隔
MOTION_HOLD_S = 15         # 触发运动后保持高频采样的最短窗口（秒）

# LIS2DH12 运动唤醒阈值（|acc| 与标准重力 9.81 m/s^2 偏差，或加速度变化量）
MOTION_DELTA_THRESHOLD = 0.65

# GNSS 过滤参数
GNSS_MAX_HDOP = 6.0        # 超过该 HDOP 视为漂移风险（仍保留记录但标记 quality_ok=False）
GNSS_MIN_SATS = 3

# 射频弱信号告警阈值
RSRP_ALERT_DBM = -105      # RSRP 低于 -105 dBm 视为弱覆盖
ALERT_CONSECUTIVE_N = 3    # 连续 N 个采样点低于阈值触发告警

# 断网缓存与独立行程记录限制（字节）
UFS_MAX_CACHE_BYTES = 131072   # 无 TF 卡降级 UFS 时断网队列上限 128 KB
SD_MAX_CACHE_BYTES = 2097152   # 插入 TF 卡时断网队列上限 2 MB
BACKFILL_BATCH_SIZE = 10       # 每次联网循环最多补传条数

# 脱离电脑完全独立路测行程记录器（始终在板载 SD/UFS 持久保存完整轨迹）
ENABLE_TRIP_RECORDER = True
UFS_MAX_TRIP_BYTES = 262144    # UFS 行程日志上限 256 KB（约 800~1000 条）
SD_MAX_TRIP_BYTES = 4194304    # TF 卡行程日志上限 4 MB（约 15,000+ 条）
TRIP_SYNC_BATCH_SIZE = 10      # 远程 MQTT 拉取历史时的单批发送条数

# 硬件外设与日志开关
ENABLE_LCD = True
ENABLE_ENV_SENSORS = True
ENABLE_GC_LOG = False
PRINT_JSON_LINE = True        # 串口输出 [PROBE_JSON] 紧凑行，供 USB 串口桥接实时直灌看板
CAPTURE_QENG_DETAIL = True    # 采样信号瞬间短暂打开 Log.DEBUG 以输出 +QENG 小区详情供串口解析

# 可选本地私密覆盖配置（secrets_local.py 不入 Git，用于存放私有域名、MQTTS 8883 与设备独立凭据）
try:
    from secrets_local import *  # noqa: F401,F403
except ImportError:
    pass
