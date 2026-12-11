# boot.py - STM32 上电引导配置（支持按住蓝色 SW/B1 键进入安全模式直达 REPL）

import machine
import pyb

try:
    _sw = machine.Pin("SW", machine.Pin.IN)
    if _sw.value() == 1:
        print("[SAFEBOOT] SW(PC13) held -> skip main.py, stay in REPL")
        pyb.main("")
except Exception:
    pass
