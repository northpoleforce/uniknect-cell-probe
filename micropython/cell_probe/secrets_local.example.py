# secrets_local.example.py - 私有 MQTTS 8883 部署覆盖模板
#
# 使用方式：
#   1. 复制本文件为同目录下的 secrets_local.py（已在 .gitignore 中排除，不会提交到 Git）
#   2. 填入你自己的私有 MQTTS 域名与该设备专属密码
#   3. 运行 ./scripts/flash_and_run.sh，deploy_probe.py 会把 secrets_local.py 和 isrg_ca.pem 一并刷入 /flash

# 建议为设备 MQTTS 8883 使用独立的随机子域（若 Web 看板前置了 Cloudflare 代理，不要复用被代理的 Web 子域）
MQTT_BROKER = "mqtt-ingest.example.com"
MQTT_PORT = 8883

# 启用 TLS 1.2/1.3 加密并强制校验服务器证书（Let's Encrypt ISRG Root X2/X1）
MQTT_USE_TLS = True
MQTT_TLS_VERIFY = True
MQTT_CA_FILE = "/flash/isrg_ca.pem"
MQTT_CONNECT_TIMEOUT_S = 25

# 该设备专属的最小权限账号密码（与 DEVICE_ID 对应，ACL 仅允许读写本设备主题）
MQTT_USER = "probe_01"
MQTT_PASSWORD = "replace-with-strong-random-password"

# 默认禁止远程 MQTT 一键清空板载完整行程日志
ALLOW_REMOTE_CLEAR_TRIP = False
