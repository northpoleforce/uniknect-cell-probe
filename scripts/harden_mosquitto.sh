#!/usr/bin/env bash
# harden_mosquitto.sh - 给云服务器上的 Mosquitto 打开账号认证和按设备隔离的访问控制
#
# 用法:
#   ./scripts/harden_mosquitto.sh <ssh-host> [--prefix uniknect/cell_probe] [--device probe_01 ...] [--service quectel-probe]
#
# 做了什么:
#   1. 关闭匿名访问，1883 与本机 WebSocket 8083 都必须登录
#   2. 创建三类账号:
#        uniknect_server  后端订阅与下发，能读写前缀下全部主题
#        uniknect_web     浏览器看板，只读数据，只能向 <前缀>/<设备>/cmd 发指令
#        <设备 ID>        每台设备一个账号，只能读写 <前缀>/<自己的设备 ID>/ 下的主题
#   3. 把后端要用的账号写进服务器 /etc/uniknect/<service>.env（权限 600），重启后端使其生效
#   4. 所有密码随机生成，只保存到本机 .mqtt-credentials.env（权限 600），不会打印到终端
#
# 注意: 执行后匿名设备立刻无法连接，请先准备好重新刷写设备端配置（MQTT_USER / MQTT_PASSWORD）。
# 此脚本尚未完成安全审查，禁止运行。

set -euo pipefail

echo '[ERR] 此脚本已停用：重复执行会重置共享账号并中断其他项目，且 MQTT 未启用 TLS。请勿用于线上加固。' >&2
exit 1

SSH_HOST="${1:-}"
if [[ -z "$SSH_HOST" || "$SSH_HOST" == -* ]]; then
  sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'
  exit 1
fi
shift

PREFIXES=()
DEVICES=()
SERVICE="quectel-probe"
ENV_NAME="probe"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix) PREFIXES+=("$2"); shift 2 ;;
    --device) DEVICES+=("$2"); shift 2 ;;
    --service) SERVICE="$2"; shift 2 ;;
    --env-name) ENV_NAME="$2"; shift 2 ;;
    *) echo "未知参数: $1" >&2; exit 1 ;;
  esac
done
[[ ${#PREFIXES[@]} -eq 0 ]] && PREFIXES=("uniknect/cell_probe")
[[ ${#DEVICES[@]} -eq 0 ]] && DEVICES=("probe_01")

for item in "${PREFIXES[@]}" "${DEVICES[@]}" "$SERVICE" "$ENV_NAME"; do
  if [[ ! "$item" =~ ^[A-Za-z0-9_./-]+$ ]]; then
    echo "[ERR] 参数含有不允许的字符: $item" >&2
    exit 1
  fi
done

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CRED_FILE="$ROOT_DIR/.mqtt-credentials.env"

gen_secret() { openssl rand -base64 36 | tr -d '=+/\n' | cut -c1-32; }

SERVER_PASS="$(gen_secret)"
WEB_PASS="$(gen_secret)"
ADMIN_TOKEN="$(gen_secret)"
declare -A DEV_PASS
for d in "${DEVICES[@]}"; do DEV_PASS["$d"]="$(gen_secret)"; done

# 凭据只落本机文件，权限 600
umask 077
{
  echo "# 由 scripts/harden_mosquitto.sh 生成，请妥善保管，不要提交到 Git"
  echo "UNIKNECT_MQTT_SERVER_USER=uniknect_server"
  echo "UNIKNECT_MQTT_SERVER_PASSWORD=$SERVER_PASS"
  echo "UNIKNECT_MQTT_WEB_USER=uniknect_web"
  echo "UNIKNECT_MQTT_WEB_PASSWORD=$WEB_PASS"
  echo "UNIKNECT_ADMIN_TOKEN=$ADMIN_TOKEN"
  for d in "${DEVICES[@]}"; do
    echo "MQTT_DEVICE_${d//[^A-Za-z0-9]/_}_USER=$d"
    echo "MQTT_DEVICE_${d//[^A-Za-z0-9]/_}_PASSWORD=${DEV_PASS[$d]}"
  done
} > "$CRED_FILE"
chmod 600 "$CRED_FILE"

# 经 stdin 把脚本和凭据送到服务器，避免密码出现在远端进程列表里
{
  echo "set -euo pipefail"
  [[ -n "${UNIKNECT_TARGET_DIR:-}" ]] && echo "export UNIKNECT_TARGET_DIR='${UNIKNECT_TARGET_DIR}'"
  [[ -n "${UNIKNECT_NO_RESTART:-}" ]] && echo "export UNIKNECT_NO_RESTART=1"
  echo "SERVICE='$SERVICE'; ENV_NAME='$ENV_NAME'"
  echo "SERVER_PASS='$SERVER_PASS'; WEB_PASS='$WEB_PASS'; ADMIN_TOKEN='$ADMIN_TOKEN'"
  echo "PREFIXES=(${PREFIXES[*]@Q})"
  echo "DEVICES=(${DEVICES[*]@Q})"
  echo "declare -A DEV_PASS"
  for d in "${DEVICES[@]}"; do echo "DEV_PASS['$d']='${DEV_PASS[$d]}'"; done
  cat <<'REMOTE'
umask 077
MQ_DIR="${UNIKNECT_TARGET_DIR:-/etc/mosquitto}"
mkdir -p "$MQ_DIR/conf.d" /etc/uniknect

PW_FILE="$MQ_DIR/uniknect.passwd"
ACL_FILE="$MQ_DIR/uniknect.acl"

# 保留其他项目已有账号：读出旧文件里的用户名，旧哈希行原样带回
TMP_PW="$(mktemp)"
if [ -f "$PW_FILE" ]; then
  grep -v -E '^(uniknect_server|uniknect_web):' "$PW_FILE" > "$TMP_PW" || true
  for d in "${DEVICES[@]}"; do sed -i "/^${d}:/d" "$TMP_PW"; done
fi
NEW_PW="$(mktemp)"
{
  echo "uniknect_server:$SERVER_PASS"
  echo "uniknect_web:$WEB_PASS"
  for d in "${DEVICES[@]}"; do echo "$d:${DEV_PASS[$d]}"; done
} > "$NEW_PW"
mosquitto_passwd -U "$NEW_PW"
cat "$NEW_PW" >> "$TMP_PW"
install -m 640 -o root -g mosquitto "$TMP_PW" "$PW_FILE" 2>/dev/null || install -m 640 "$TMP_PW" "$PW_FILE"
rm -f "$TMP_PW" "$NEW_PW"

# ACL: 先去掉旧的同前缀规则再追加，其他项目的规则保持不动
touch "$ACL_FILE"
python3 - "$ACL_FILE" "${PREFIXES[@]}" <<'PY'
import re, sys
path, prefixes = sys.argv[1], sys.argv[2:]
text = open(path, encoding="utf-8").read()
for p in prefixes:
    text = re.sub(r"(?ms)^# BEGIN uniknect " + re.escape(p) + r"\n.*?^# END uniknect " + re.escape(p) + r"\n?", "", text)
blocks = []
for p in prefixes:
    blocks.append(f"""# BEGIN uniknect {p}
user uniknect_server
topic readwrite {p}/#

user uniknect_web
topic read {p}/#
topic write {p}/+/cmd

# 设备账号名等于设备 ID，只能访问自己的主题子树
pattern readwrite {p}/%u/#
# END uniknect {p}
""")
open(path, "w", encoding="utf-8").write(text.rstrip("\n") + ("\n\n" if text.strip() else "") + "\n".join(blocks))
PY
chmod 640 "$ACL_FILE"; chgrp mosquitto "$ACL_FILE" 2>/dev/null || true

# 监听配置: 关闭匿名，全局使用账号文件与 ACL；WebSocket 只绑本机，由 Nginx 反代
cat > "$MQ_DIR/conf.d/quectel-probe.conf" <<EOF
allow_anonymous false
password_file $PW_FILE
acl_file $ACL_FILE

listener 1883 0.0.0.0

listener 8083 127.0.0.1
protocol websockets
EOF

# 后端服务的环境文件
ENV_FILE="/etc/uniknect/${ENV_NAME}.env"
touch "$ENV_FILE"; chmod 600 "$ENV_FILE"
sed -i '/^UNIKNECT_MQTT_USER=/d;/^UNIKNECT_MQTT_PASSWORD=/d;/^UNIKNECT_ADMIN_TOKEN=/d' "$ENV_FILE"
{
  echo "UNIKNECT_MQTT_USER=uniknect_server"
  echo "UNIKNECT_MQTT_PASSWORD=$SERVER_PASS"
  echo "UNIKNECT_ADMIN_TOKEN=$ADMIN_TOKEN"
} >> "$ENV_FILE"

if [ -z "${UNIKNECT_NO_RESTART:-}" ]; then
  mosquitto -c /etc/mosquitto/mosquitto.conf -t >/dev/null 2>&1 || true
  systemctl restart mosquitto
  systemctl restart "$SERVICE" 2>/dev/null || echo "[WARN] 未找到服务 $SERVICE，请手动重启后端"
fi
echo "[REMOTE] Mosquitto 认证与 ACL 已更新"
REMOTE
} | ssh -o BatchMode=yes "$SSH_HOST" "bash -s"

echo "[OK] 已启用 MQTT 账号认证。凭据保存在: $CRED_FILE (权限 600)"
echo "     设备端请把对应账号填入 config.py 的 MQTT_USER / MQTT_PASSWORD 后重新刷写。"
