# deploy_probe.py - 一键自动刷入 cell_probe 固件至 STM32 /flash，支持免按键串口 Break 自动复位、ST-LINK NRST 联动、自检与实时监控

import argparse
import base64
import glob
import os
import shutil
import struct
import subprocess
import sys
import time
import zlib
import serial

SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "micropython", "cell_probe"))


def _read_exact(ser, n, timeout=6.0):
    deadline = time.monotonic() + timeout
    buf = bytearray()
    while len(buf) < n and time.monotonic() < deadline:
        chunk = ser.read(n - len(buf))
        if chunk:
            buf += chunk
    if len(buf) < n:
        raise TimeoutError(f"Expected {n} bytes, got {len(buf)}: {bytes(buf)!r}")
    return bytes(buf)


def _read_until(ser, marker, timeout=12.0):
    deadline = time.monotonic() + timeout
    buf = bytearray()
    while time.monotonic() < deadline:
        b = ser.read(1)
        if b:
            buf += b
            if buf.endswith(marker):
                return bytes(buf)
    raise TimeoutError(f"Timeout waiting for {marker!r}, got: {bytes(buf)!r}")


def _try_enter_raw_repl(ser, timeout=1.8):
    ser.write(b"\r\x03\x03")
    time.sleep(0.25)
    ser.reset_input_buffer()
    ser.write(b"\x01")
    _read_until(ser, b"raw REPL; CTRL-B to exit\r\n>", timeout=timeout)


def _try_hardware_stlink_reset():
    """若系统安装了 stlink-tools 且具备 USB 权限，通过 SWD NRST 引脚触发硬复位。"""
    st_info = shutil.which("st-info")
    if not st_info:
        return False
    try:
        res = subprocess.run([st_info, "--reset"], capture_output=True, text=True, timeout=6.0)
        if res.returncode == 0:
            print("[AUTO-RESET] 已通过 ST-LINK SWD (st-info --reset) 触发硬件 NRST 复位")
            return True
    except Exception:
        pass
    return False


def _auto_break_reset_and_enter(ser, boot_wait_timeout=26.0):
    """
    无需手动按 RESET：先尝试 ST-LINK SWD NRST（若已安装），否则发送串口 BREAK (0.25s)
    触发 STM32 自动重启，待 ~11.5s 模组底层初始化完毕进入 MicroPython 时立即用 Ctrl-C 接管 REPL。
    """
    used_stlink = _try_hardware_stlink_reset()
    if not used_stlink:
        print("[AUTO-RESET] 串口当前被占用/阻塞，正在通过 UART Break 自动复位开发板（无需手动按 RESET）...")
        ser.reset_input_buffer()
        ser.send_break(duration=0.25)

    t0 = time.monotonic()
    deadline = t0 + boot_wait_timeout
    buf = bytearray()
    saw_c_init = False
    last_ctrl_c = 0.0

    while time.monotonic() < deadline:
        chunk = ser.read(512)
        if chunk:
            buf += chunk
            if not saw_c_init and (b"ql_module_hardware_init" in buf or b"Restart module done" in buf):
                saw_c_init = True
                print("[AUTO-RESET] 已检测到 STM32 重启，等待 EC200U 初始化完毕（约 10~12s）...")

            # 检测 MicroPython 已接管串口（出现提示符、KeyboardInterrupt 或开机引导日志）
            if (
                b"KeyboardInterrupt" in buf
                or b"\n>>>" in buf
                or b"\r>>>" in buf
                or b"[BOOT]" in buf
                or b"[SAFEBOOT]" in buf
                or b"Type \"help()\" for more information." in buf
            ):
                time.sleep(0.25)
                ser.write(b"\x03\x03")
                time.sleep(0.25)
                ser.reset_input_buffer()
                ser.write(b"\x01")
                _read_until(ser, b"raw REPL; CTRL-B to exit\r\n>", timeout=3.0)
                print(f"[READY] 自动复位并进入 Raw REPL 成功（耗时 {time.monotonic() - t0:.1f}s）")
                return

        elapsed = time.monotonic() - t0
        # 5s 前 EC200U 正在硬件复位，5s 后定期发送 Ctrl-C 以便 MicroPython 启动瞬间立即拦截 main.py
        if elapsed >= 5.0 and (time.monotonic() - last_ctrl_c) >= 0.45:
            last_ctrl_c = time.monotonic()
            ser.write(b"\x03\x03")
        time.sleep(0.05)

    raise TimeoutError("自动 UART Break 复位接管超时")


def enter_raw_repl(ser, auto_reset=True, wait_reset=True, wait_timeout=45.0):
    # Stage 1: 直接 Ctrl-C 秒进 Raw REPL（正常运行中无需重启，约 0.3s 完成）
    try:
        _try_enter_raw_repl(ser, timeout=1.8)
        return
    except Exception:
        pass

    # Stage 2: 免按键自动复位（ST-LINK NRST 或 UART send_break）
    if auto_reset:
        try:
            _auto_break_reset_and_enter(ser)
            return
        except Exception as e:
            print(f"[WARN] 自动复位未能进入 REPL: {e}")

    if not wait_reset:
        raise TimeoutError("无法进入 MicroPython Raw REPL")

    # Stage 3: 极端硬件死锁兜底提示
    print("[WAIT] 请轻按一下 NUCLEO 底板黑色 RESET 键（等待自动连接）...")
    deadline = time.monotonic() + wait_timeout
    while time.monotonic() < deadline:
        try:
            _try_enter_raw_repl(ser, timeout=2.5)
            print("[READY] 已检测到开发板复位响应，开始自动刷入...")
            return
        except Exception:
            time.sleep(0.4)
    raise TimeoutError("等待开发板复位超时，请检查 USB 线连接与 RESET 按钮后重试")


def exec_raw(ser, code, timeout=15.0):
    """优先使用 MicroPython Raw-Paste 流控协议，不支持时回退至分片 Raw REPL。"""
    data = code.encode("utf-8")
    ser.reset_input_buffer()
    ser.write(b"\x05A\x01")
    try:
        hdr = _read_exact(ser, 2, timeout=1.5)
    except TimeoutError:
        hdr = b""

    if hdr == b"R\x01":
        win_size = struct.unpack("<H", _read_exact(ser, 2, timeout=3.0))[0]
        win_rem = 0
        idx = 0
        while idx < len(data):
            while win_rem == 0 or ser.in_waiting:
                ack = _read_exact(ser, 1, timeout=5.0)
                if ack == b"\x01":
                    win_rem += win_size
                elif ack == b"\x04":
                    ser.write(b"\x04")
                    raise RuntimeError("Device aborted raw-paste transfer")
                else:
                    raise RuntimeError(f"Unexpected raw-paste ack: {ack!r}")
            chunk = data[idx : idx + min(win_rem, 64)]
            ser.write(chunk)
            ser.flush()
            idx += len(chunk)
            win_rem -= len(chunk)
        ser.write(b"\x04")
        ser.flush()
        while True:
            b = _read_exact(ser, 1, timeout=5.0)
            if b == b"\x04":
                break
            if b == b"\x01":
                continue
            raise RuntimeError(f"Unexpected byte before execution: {b!r}")
        stdout = _read_until(ser, b"\x04", timeout=timeout)[:-1].decode("utf-8", errors="replace")
        stderr = _read_until(ser, b"\x04>", timeout=timeout)[:-2].decode("utf-8", errors="replace")
        if stderr.strip():
            raise RuntimeError(f"Remote execution error:\n{stderr}\nStdout:\n{stdout}")
        return stdout

    # Fallback: 普通 Raw REPL 分片写入
    ser.write(b"\x03\x03")
    time.sleep(0.2)
    ser.reset_input_buffer()
    ser.write(b"\x01")
    _read_until(ser, b"raw REPL; CTRL-B to exit\r\n>", timeout=2.5)
    payload = data + b"\x04"
    for i in range(0, len(payload), 64):
        ser.write(payload[i : i + 64])
        ser.flush()
        time.sleep(0.015)
    body = _read_until(ser, b"\x04>", timeout=timeout)[:-2]
    if body.startswith(b"OK"):
        body = body[2:]
    parts = body.split(b"\x04", 1)
    stdout = parts[0].decode("utf-8", errors="replace")
    stderr = parts[1].decode("utf-8", errors="replace") if len(parts) > 1 else ""
    if stderr.strip():
        raise RuntimeError(f"Remote execution error:\n{stderr}\nStdout:\n{stdout}")
    return stdout


def upload_file(ser, local_path, remote_path):
    with open(local_path, "rb") as f:
        data = f.read()
    local_crc = zlib.crc32(data) & 0xFFFFFFFF
    exec_raw(
        ser,
        "import binascii, os\n"
        "try:\n"
        "    _uf.close()\n"
        "except Exception:\n"
        "    pass\n"
        f"_uf = open({remote_path!r}, 'wb')",
    )
    chunk_size = 512
    for i in range(0, len(data), chunk_size):
        b64 = base64.b64encode(data[i : i + chunk_size]).decode("ascii")
        exec_raw(ser, f"_uf.write(binascii.a2b_base64('{b64}'))")
    verify_code = (
        "_uf.close()\n"
        "del _uf\n"
        "if hasattr(os, 'sync'):\n"
        "    os.sync()\n"
        f"sz = os.stat({remote_path!r})[6]\n"
        f"crc = 0\n"
        f"with open({remote_path!r}, 'rb') as _vf:\n"
        "    while True:\n"
        "        _blk = _vf.read(512)\n"
        "        if not _blk:\n"
        "            break\n"
        "        crc = binascii.crc32(_blk, crc)\n"
        "print(sz, crc & 0xFFFFFFFF)\n"
    )
    out = exec_raw(ser, verify_code, timeout=15.0)
    parts = out.strip().splitlines()[-1].split()
    remote_len = int(parts[0])
    remote_crc = int(parts[1])
    if remote_len != len(data) or remote_crc != local_crc:
        raise RuntimeError(
            f"Verify mismatch for {remote_path}: local=({len(data)}, {local_crc:#x}) remote=({remote_len}, {remote_crc:#x})"
        )
    print(f"[UPLOAD OK] {os.path.basename(local_path):16s} -> {remote_path} ({remote_len} bytes, crc32={remote_crc:08x})")


def monitor_serial(ser):
    print("\n=== 正在监视开发板实时日志（按 Ctrl+C 仅退出监视，不影响板子运行）===")
    try:
        while True:
            chunk = ser.read(256)
            if chunk:
                sys.stdout.write(chunk.decode("utf-8", errors="replace"))
                sys.stdout.flush()
            else:
                time.sleep(0.05)
    except KeyboardInterrupt:
        print("\n[MONITOR] 已退出日志监视，开发板将继续在后台独立运行。")


def main():
    parser = argparse.ArgumentParser(description="一键刷入 cell_probe 固件至 STM32 /flash（支持免按键自动复位）")
    parser.add_argument("--port", default="/dev/ttyACM0", help="ST-LINK 虚拟串口路径")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--no-auto-reset", action="store_true", help="禁用串口 Break / ST-LINK 自动复位")
    parser.add_argument("--no-wait-reset", action="store_true", help="自动连接失败时不等待手动按 RESET 键")
    parser.add_argument("--run-test", action="store_true", help="上传后执行 1 轮实机采样+MQTT 自检")
    parser.add_argument("--reboot", action="store_true", help="上传后软复位自动启动 /flash/main.py")
    parser.add_argument("--monitor", action="store_true", help="软复位后持续打印开发板实时运行日志")
    args = parser.parse_args()

    files = [
        p
        for p in glob.glob(os.path.join(SRC_DIR, "*.py")) + glob.glob(os.path.join(SRC_DIR, "*.pem"))
        if not os.path.basename(p).endswith(".example.py")
    ]
    # boot.py 优先，业务模块与 CA 证书居中，main.py 最后上传确保依赖完整落盘
    files.sort(
        key=lambda p: (
            2 if os.path.basename(p) == "main.py" else (0 if os.path.basename(p) == "boot.py" else 1),
            os.path.basename(p),
        )
    )
    if not files:
        print("No .py files found in", SRC_DIR)
        sys.exit(1)

    try:
        ser = serial.Serial(args.port, args.baud, timeout=0.25)
    except PermissionError as e:
        print(f"[ERR] 无法打开 {args.port}: {e}")
        print(f"请先执行授权：sudo setfacl -m u:$USER:rw {args.port}")
        sys.exit(2)
    except serial.SerialException as e:
        print(f"[ERR] 串口未就绪 {args.port}: {e}")
        sys.exit(2)

    try:
        enter_raw_repl(ser, auto_reset=not args.no_auto_reset, wait_reset=not args.no_wait_reset)
        # 先静默底层 EC200U C 后台 DEBUG/URC 日志，避免异步 ANSI 日志打断 Raw-Paste 传输
        try:
            exec_raw(ser, "from quectel import Log\nLog().set_level(Log.NONE)", timeout=5.0)
        except Exception:
            pass
        for fp in files:
            upload_file(ser, fp, f"/flash/{os.path.basename(fp)}")

        if args.run_test:
            print("[TEST] 软复位重载模块并执行 1 轮实机探针自检...")
            ser.write(b"\x02")
            time.sleep(0.1)
            ser.write(b"\x04")
            time.sleep(0.4)
            enter_raw_repl(ser, auto_reset=False, wait_reset=False)
            out = exec_raw(
                ser,
                "from cell_probe import CellProbeApp\napp = CellProbeApp()\napp.run(max_cycles=1)\n",
                timeout=35.0,
            )
            print(out)

        if args.reboot or args.monitor:
            ser.write(b"\x02")
            time.sleep(0.1)
            ser.write(b"\x04")
            print("[REBOOT] 已触发软复位，/flash/main.py 正在启动...")
            if args.monitor:
                monitor_serial(ser)
        else:
            ser.write(b"\x02")
    finally:
        ser.close()


if __name__ == "__main__":
    main()
