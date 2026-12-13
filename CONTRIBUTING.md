# 参与贡献与维护说明

欢迎提 Issue 反馈硬件兼容问题、补充不同载板版本的引脚差异，或者提交 PR 改进固件和看板。

## 本地开发环境

服务端本身不需要装第三方包。如果你要改刷机工具或跑测试，装一下 `requirements.txt` 里的两个包即可：

```bash
pip install -r requirements.txt
```

前端静态 JS 语法校验会用到 Node.js（`node --check`），推荐一并安装 Node 18 或更高版本。

## 修改代码的几个约定

### 1. 改完 `web/index.html` 记得重新打包单文件版

`web/mobile_standalone.html` 是由 `web/index.html` 和 `web/vendor/` 内联生成的。只要改动了 `web/index.html` 或静态库，提交前必须执行一次重新打包，否则 CI 的一致性检查会失败：

```bash
python3 tools/build_standalone_web.py
```

### 2. 保持服务端零第三方依赖

`server/` 下的模块尽量只用 Python 3.8+ 标准库。这样做有两个好处：一是在树莓派或刚装好系统的 VPS 上拷贝即跑，二是少折腾一层虚拟环境和包冲突。

### 3. 不要提交运行期数据和隐私信息

以下内容已经被 `.gitignore` 忽略，提交前还是建议用 `git status` 再扫一眼：

- `*.db`、`*.db-wal`、`*.db-shm`、`*.csv`、`*.geojson` 等本地运行产物
- `micropython/cell_probe/secrets_local.py`、`*.pem` 以外的私有证书或凭据文件
- 你的真实云服务器 IP、私有源站域名、SSH 配置别名、偏移常量或 MQTT 账号密码
- 带有家庭或公司精确位置的真实 GPS 轨迹（写测试用例请使用公开地标坐标）

### 4. 提交前跑一遍全量验收

确保下面两条命令全部通过再发起 PR：

```bash
./scripts/verify_acceptance.sh
python3 -m pytest -v tests/
```

## 分支与提交信息建议

- 功能开发或修复 Bug 建议从 `main` 切出短分支，例如 `fix/gnss-hdop-filter` 或 `feat/export-kml`。
- 提交信息直接写清楚改了什么、为什么改，中文或英文都可以，例如 `Fix EC200U append seek offset in storage.py`。

## 提交 Issue 时建议附带的信息

如果是硬件或串口问题，尽量附上：

1. 载板丝印版本（例如 QADP-EC200U-Arduino V1.0 还是 V1.1）与 MicroPython 固件版本号
2. `S201`、`S501`、`S502`、`J308` 四个开关和跳线的实际位置
3. 完整的串口输出日志或 `./scripts/verify_acceptance.sh` 的报错截图
