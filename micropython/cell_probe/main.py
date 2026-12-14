# main.py - 基站信号巡检探针开机入口（预留 1.5s Ctrl-C 安全窗口）

import time

print("[BOOT] cell_probe starting in 1.5s (Ctrl-C for REPL)...")
time.sleep(1.5)

from cell_probe import CellProbeApp

if __name__ == "__main__":
    app = CellProbeApp()
    try:
        app.run()
    except Exception as e:
        print("[FATAL]", e)
        try:
            app.sensors.show_boot_status("FATAL ERR", str(e))
        except Exception:
            pass
        raise
