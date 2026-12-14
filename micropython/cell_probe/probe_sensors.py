# probe_sensors.py - LIS2DH12 运动唤醒、AHT20/光敏旁路采集、LED/SW 按键及可选 ST7735 LCD

import math
import time
import machine


class ProbeSensors:
    """统一管理开发板传感器、指示灯、按键与可选 1.8" ST7735 LCD。"""

    def __init__(self, enable_lcd=True, enable_env=True, motion_threshold=0.65):
        self.motion_threshold = motion_threshold
        self.led_green = machine.Pin("LED_GREEN", machine.Pin.OUT, value=0)
        self.led_blue = machine.Pin("LED_BLUE", machine.Pin.OUT, value=0)
        self.led_red = machine.Pin("LED_RED", machine.Pin.OUT, value=0)
        self.sw = machine.Pin("SW", machine.Pin.IN)

        self.imu = None
        self.aht = None
        self.ldr = None
        self.lcd = None
        self._last_mag = None
        self._manual_trigger = False
        self._last_irq_ms = 0

        try:
            self.sw.irq(handler=self._on_sw_irq, trigger=machine.Pin.IRQ_RISING, hard=False)
        except Exception:
            pass

        if enable_env:
            self._init_i2c_and_adc()
        if enable_lcd:
            self._init_lcd()

    def _on_sw_irq(self, pin):
        now = time.ticks_ms()
        if time.ticks_diff(now, self._last_irq_ms) > 250:
            self._last_irq_ms = now
            self._manual_trigger = True

    def consume_manual_trigger(self):
        if self._manual_trigger:
            self._manual_trigger = False
            return True
        return False

    def _init_i2c_and_adc(self):
        try:
            i2c = machine.I2C(1, freq=400000)
            addrs = i2c.scan()
            if 0x19 in addrs:
                from lis2dh12 import LIS2DH12
                self.imu = LIS2DH12(i2c)
            if 0x38 in addrs:
                from ahtx0 import AHT20
                self.aht = AHT20(i2c)
        except Exception as e:
            print("[SENSOR] I2C init warn:", e)

        try:
            self.ldr = machine.ADC(machine.Pin("C5"))
        except Exception as e:
            print("[SENSOR] ADC init warn:", e)

    def _init_lcd(self):
        # 冷上电时等待 5V->3.3V 与 LCD 复位电路稳定，失败自动重试一次，避免开机一直白屏
        for attempt in range(2):
            try:
                if attempt == 0:
                    time.sleep_ms(120)
                else:
                    time.sleep_ms(300)
                from st7735 import LCD
                spi = machine.SPI(1, baudrate=10000000, polarity=0, phase=0)
                lcd = LCD(spi, dc_pin="F12", cs_pin="D14")
                lcd.set_rotation(3)
                lcd.fill_screen(lcd.BLACK)
                lcd.show_string(0, 2, "Cell Probe v1.0", lcd.CYAN, lcd.BLACK, 16)
                lcd.show_string(0, 28, "Booting...", lcd.YELLOW, lcd.BLACK, 12)
                lcd.flush()
                self.lcd = lcd
                return
            except Exception as e:
                print("[LCD] init attempt %d warn:" % (attempt + 1), e)
                self.lcd = None

    def show_boot_status(self, stage, detail=""):
        """开机初始化阶段在 LCD 实时显示进度，避免连接 4G/TLS 期间黑屏或白屏盲等。"""
        if self.lcd is None:
            return
        try:
            lcd = self.lcd
            lcd.fill_rectangle(0, 22, 160, 106, lcd.BLACK)
            lcd.show_string(0, 28, str(stage)[:24], lcd.YELLOW, lcd.BLACK, 12)
            if detail:
                lcd.show_string(0, 50, str(detail)[:24], lcd.WHITE, lcd.BLACK, 12)
            lcd.flush()
        except Exception:
            pass

    def read_motion(self):
        """
        读取 LIS2DH12 加速度并判断是否处于运动状态。
        返回 (is_moving: bool, g_delta: float)
        """
        if self.imu is None:
            return False, 0.0
        try:
            ax, ay, az = self.imu.acceleration
            mag = math.sqrt(ax * ax + ay * ay + az * az)
            delta_g = abs(mag - 9.81)
            if self._last_mag is None:
                self._last_mag = mag
                return delta_g >= self.motion_threshold, round(delta_g, 2)
            step_delta = abs(mag - self._last_mag)
            self._last_mag = mag
            eff = max(delta_g, step_delta)
            return eff >= self.motion_threshold, round(eff, 2)
        except Exception:
            return False, 0.0

    def read_environment(self):
        """读取温湿度与光敏电压作为旁路环境字段。"""
        temp = None
        humi = None
        lux_v = None
        if self.aht is not None:
            try:
                temp = round(self.aht.temperature, 1)
                humi = round(self.aht.relative_humidity, 1)
            except Exception:
                pass
        if self.ldr is not None:
            try:
                val12 = (self.ldr.read_u16() >> 4) & 0x0FFF
                lux_v = round((val12 * 3.3) / 4095.0, 2)
            except Exception:
                pass
        return temp, humi, lux_v

    def set_leds(self, online, gnss_fixed, alert_or_offline):
        self.led_green.value(1 if online else 0)
        self.led_blue.value(1 if gnss_fixed else 0)
        self.led_red.value(1 if alert_or_offline else 0)

    def pulse_sample_led(self):
        prev = self.led_blue.value()
        self.led_blue.value(1 if prev == 0 else 0)
        time.sleep_ms(60)
        self.led_blue.value(prev)

    def update_lcd(
        self,
        rsrp,
        sinr_db,
        csq_est,
        fix_mode,
        sats,
        motion,
        online,
        cache_bytes,
        alert,
        trip_count=0,
        dist_m=0.0,
    ):
        if self.lcd is None:
            return
        try:
            lcd = self.lcd
            lcd.fill_rectangle(0, 22, 160, 106, lcd.BLACK)
            sig_color = lcd.GREEN if (rsrp is not None and rsrp >= -95) else (lcd.YELLOW if (rsrp is not None and rsrp >= -105) else lcd.RED)
            rsrp_txt = "RSRP: %sdBm" % (rsrp if rsrp is not None else "--")
            sinr_txt = "SINR:%s CSQ:%s" % (sinr_db if sinr_db is not None else "--", csq_est)
            gnss_txt = "GNSS:%s SAT:%d" % (fix_mode, sats)
            net_txt = "NET:%s Q:%dB" % ("ON" if online else "OFF", cache_bytes)
            st_txt = "N:%d %.2fkm %s" % (trip_count, dist_m / 1000.0, "ALT" if alert else ("M" if motion else "S"))
            lcd.show_string(0, 24, rsrp_txt, sig_color, lcd.BLACK, 16)
            lcd.show_string(0, 46, sinr_txt, lcd.WHITE, lcd.BLACK, 12)
            lcd.show_string(0, 64, gnss_txt, lcd.CYAN if fix_mode != "NONE" else lcd.YELLOW, lcd.BLACK, 12)
            lcd.show_string(0, 82, net_txt, lcd.GREEN if online else lcd.RED, lcd.BLACK, 12)
            lcd.show_string(0, 100, st_txt, lcd.RED if alert else lcd.WHITE, lcd.BLACK, 12)
            lcd.flush()
        except Exception:
            pass

    def deinit(self):
        self.set_leds(False, False, False)
