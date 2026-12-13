# cell_probe.py - 基站信号巡检探针主控状态机（STM32 + EC200U 完全脱离电脑独立运行版）

import gc
import json
import time
import machine
from quectel import Network, GNSS, Log
from umqtt.robust import MQTTClient

import config
import geo
from storage import ProbeStorage, TripLog
from probe_sensors import ProbeSensors


class CellProbeApp:
    def __init__(self):
        Log().set_level(Log.NONE)
        self.net = Network()
        self.gnss = GNSS()
        self.storage = ProbeStorage(
            ufs_limit=config.UFS_MAX_CACHE_BYTES,
            sd_limit=config.SD_MAX_CACHE_BYTES,
        )
        self.trip_log = None
        if getattr(config, "ENABLE_TRIP_RECORDER", True):
            self.trip_log = TripLog(
                backend=self.storage._b,
                use_sd=self.storage.use_sd,
                ufs_limit=getattr(config, "UFS_MAX_TRIP_BYTES", 262144),
                sd_limit=getattr(config, "SD_MAX_TRIP_BYTES", 4194304),
            )
        self.sensors = ProbeSensors(
            enable_lcd=config.ENABLE_LCD,
            enable_env=config.ENABLE_ENV_SENSORS,
            motion_threshold=config.MOTION_DELTA_THRESHOLD,
        )
        self.mqtt = None
        self.seq = 0
        self.weak_streak = 0
        self.rtc_synced = False
        self.motion_until_ms = 0
        self.last_sample_ms = 0
        self.gnss_started = False

        # 板载边缘聚合统计（脱离电脑即可实时统计路程、均/极值 RSRP、告警数）
        self.trip_total = 0
        self.trip_fixed = 0
        self.trip_alerts = 0
        self.rsrp_sum = 0
        self.rsrp_cnt = 0
        self.rsrp_min = None
        self.rsrp_max = None
        self.dist_m = 0.0
        self._last_fix_coord = None

        # 远程 MQTT 指令队列（在回调中仅置位，主循环安全执行避免重入）
        self._pending_cmds = []
        self._sync_offset = None
        self._sync_sent = 0
        self._sync_max = 300

    def _init_network_and_gnss(self):
        print("[INIT] storage media:", self.storage.media_name)
        if self.trip_log is not None:
            print("[INIT] trip_log:", self.trip_log.file_path, "bytes=", self.trip_log.size_bytes())
        self.net.init()
        if not self.net.query_usim():
            print("[WARN] SIM card not ready; check S501 switch")
        else:
            try:
                self.net.attach()
                print("[NET] attached, IP:", self.net.get_ip())
            except Exception as e:
                print("[NET] initial attach deferred:", e)

        self.gnss_started = bool(self.gnss.start())
        print("[GNSS] started:", self.gnss_started)

    def _on_mqtt_cmd(self, topic, msg):
        try:
            data = json.loads(msg.decode("utf-8"))
            if isinstance(data, dict) and data.get("cmd"):
                if len(self._pending_cmds) < 8:
                    self._pending_cmds.append(data)
        except Exception as e:
            print("[CMD] parse err:", e)

    def _build_tls_context(self):
        if not getattr(config, "MQTT_USE_TLS", False):
            return None
        import tls
        ctx = tls.SSLContext(tls.PROTOCOL_TLS_CLIENT)
        if getattr(config, "MQTT_TLS_VERIFY", True):
            ca_file = getattr(config, "MQTT_CA_FILE", "/flash/isrg_ca.pem")
            ca_pem = None
            for cand in (ca_file, ca_file.lstrip("/"), "isrg_ca.pem"):
                try:
                    with open(cand, "r") as f:
                        ca_pem = f.read()
                    if ca_pem and "BEGIN CERTIFICATE" in ca_pem:
                        break
                except Exception:
                    continue
            if not ca_pem or "BEGIN CERTIFICATE" not in ca_pem:
                raise RuntimeError("TLS CA file missing: " + str(ca_file))
            ctx.verify_mode = tls.CERT_REQUIRED
            ctx.load_verify_locations(ca_pem)
            del ca_pem
        else:
            ctx.verify_mode = tls.CERT_NONE
        return ctx

    def _ensure_mqtt(self):
        if not self.net.is_connected():
            try:
                if self.net.query_usim():
                    self.net.attach()
            except Exception:
                return False

        if self.mqtt is None:
            try:
                gc.collect()
                ssl_ctx = self._build_tls_context()
                c = MQTTClient(
                    client_id=config.DEVICE_ID,
                    server=config.MQTT_BROKER,
                    port=config.MQTT_PORT,
                    user=config.MQTT_USER,
                    password=config.MQTT_PASSWORD,
                    keepalive=config.MQTT_KEEPALIVE,
                    ssl=ssl_ctx,
                )
                c.set_callback(self._on_mqtt_cmd)
                conn_timeout = getattr(config, "MQTT_CONNECT_TIMEOUT_S", 20)
                try:
                    c.connect(timeout=conn_timeout)
                except TypeError:
                    c.connect()
                cmd_topic = getattr(config, "MQTT_CMD_TOPIC", "uniknect/cell_probe/" + config.DEVICE_ID + "/cmd")
                try:
                    c.subscribe(cmd_topic.encode("utf-8"))
                except Exception as se:
                    print("[MQTT] subscribe warn:", se)
                self.mqtt = c
                print("[MQTT] connected to", config.MQTT_BROKER, "port=", config.MQTT_PORT, "tls=", bool(ssl_ctx))
                return True
            except Exception as e:
                print("[MQTT] connect failed:", e)
                self.mqtt = None
                return False
        return True

    def _publish_topic(self, topic_str, payload_dict):
        if not self._ensure_mqtt():
            return False
        try:
            body = json.dumps(payload_dict).encode("utf-8")
            self.mqtt.publish(topic_str.encode("utf-8"), body, qos=0)
            return True
        except Exception as e:
            print("[MQTT] publish failed:", e)
            try:
                self.mqtt.disconnect()
            except Exception:
                pass
            self.mqtt = None
            return False

    def _publish_payload(self, payload_dict):
        return self._publish_topic(config.MQTT_TOPIC, payload_dict)

    def _publish_status(self, event="status"):
        status_topic = getattr(config, "MQTT_STATUS_TOPIC", "uniknect/cell_probe/" + config.DEVICE_ID + "/status")
        avg_rsrp = round(self.rsrp_sum / float(self.rsrp_cnt), 1) if self.rsrp_cnt > 0 else None
        payload = {
            "dev": config.DEVICE_ID,
            "event": event,
            "ts": geo.mp_ts_to_unix(time.time()),
            "media": self.storage.media_name,
            "queue_bytes": self.storage.pending_bytes(),
            "trip_bytes": self.trip_log.size_bytes() if self.trip_log else 0,
            "trip_total": self.trip_total,
            "trip_fixed": self.trip_fixed,
            "trip_alerts": self.trip_alerts,
            "dist_m": round(self.dist_m, 1),
            "rsrp_avg": avg_rsrp,
            "rsrp_min": self.rsrp_min,
            "rsrp_max": self.rsrp_max,
            "syncing": self._sync_offset is not None,
            "mem_free": gc.mem_free(),
        }
        self._publish_topic(status_topic, payload)

    def _poll_mqtt_commands(self):
        if self.mqtt is not None:
            try:
                self.mqtt.check_msg()
            except Exception:
                try:
                    self.mqtt.disconnect()
                except Exception:
                    pass
                self.mqtt = None

        while self._pending_cmds:
            req = self._pending_cmds.pop(0)
            cmd = str(req.get("cmd", "")).strip().lower()
            print("[CMD] exec:", cmd)
            if cmd == "status":
                self._publish_status("status")
            elif cmd == "sample_now":
                self.last_sample_ms = 0
            elif cmd == "sync_trip":
                if self.trip_log is not None and self.trip_log.size_bytes() > 0:
                    self._sync_offset = 0
                    self._sync_sent = 0
                    try:
                        self._sync_max = max(10, min(2000, int(req.get("max_items", 300))))
                    except Exception:
                        self._sync_max = 300
                    self._publish_status("sync_start")
                else:
                    self._publish_status("sync_empty")
            elif cmd == "clear_trip":
                if not getattr(config, "ALLOW_REMOTE_CLEAR_TRIP", False):
                    self._publish_status("clear_trip_disabled")
                    continue
                if self.trip_log is not None:
                    self.trip_log.clear()
                self.trip_total = 0
                self.trip_fixed = 0
                self.trip_alerts = 0
                self.rsrp_sum = 0
                self.rsrp_cnt = 0
                self.rsrp_min = None
                self.rsrp_max = None
                self.dist_m = 0.0
                self._last_fix_coord = None
                self._sync_offset = None
                self._publish_status("trip_cleared")

    def _step_trip_sync(self):
        """分批流式回放板载 trip_log.jsonl 至手机/看板，低内存且不阻塞实时采样。"""
        if self._sync_offset is None or self.trip_log is None:
            return
        if not self._ensure_mqtt():
            return
        batch_sz = getattr(config, "TRIP_SYNC_BATCH_SIZE", 10)
        rem = self._sync_max - self._sync_sent
        if rem <= 0:
            self._sync_offset = None
            self._publish_status("sync_done")
            return
        items, next_off, total_sz = self.trip_log.read_chunk_items(self._sync_offset, min(batch_sz, rem))
        if not items:
            self._sync_offset = None
            self._publish_status("sync_done")
            return
        for item in items:
            item["history"] = True
            if not self._publish_payload(item):
                return
            self._sync_sent += 1
        self._sync_offset = next_off
        if next_off >= total_sz or self._sync_sent >= self._sync_max:
            print("[SYNC] trip replay done, sent=", self._sync_sent)
            self._sync_offset = None
            self._publish_status("sync_done")

    def _flush_backfill(self):
        if not self.storage.has_pending():
            return 0
        if not self._ensure_mqtt():
            return 0
        items, next_cursor = self.storage.read_batch(config.BACKFILL_BATCH_SIZE)
        if not items:
            return 0
        sent = 0
        for item in items:
            item["backfill"] = True
            if not self._publish_payload(item):
                return sent
            sent += 1
        self.storage.commit(next_cursor)
        print("[BACKFILL] flushed", sent, "records, remaining bytes:", self.storage.pending_bytes())
        return sent

    def _sync_rtc_if_needed(self, loc):
        if self.rtc_synced or not loc:
            return
        dt = geo.parse_gnss_datetime(loc.get("date", ""), loc.get("utc_time", ""))
        if dt is None:
            return
        try:
            machine.RTC().datetime((dt[0], dt[1], dt[2], 0, dt[3], dt[4], dt[5], 0))
            self.rtc_synced = True
            print("[RTC] synced from GNSS:", geo.format_iso_utc(dt))
        except Exception as e:
            print("[RTC] sync err:", e)

    def _update_edge_stats(self, record, alert):
        self.trip_total += 1
        if alert:
            self.trip_alerts += 1
        rsrp = record.get("rsrp")
        if rsrp is not None:
            self.rsrp_sum += rsrp
            self.rsrp_cnt += 1
            if self.rsrp_min is None or rsrp < self.rsrp_min:
                self.rsrp_min = rsrp
            if self.rsrp_max is None or rsrp > self.rsrp_max:
                self.rsrp_max = rsrp
        lat = record.get("lat")
        lon = record.get("lon")
        if lat is not None and lon is not None and record.get("fix") != "NONE":
            self.trip_fixed += 1
            if self._last_fix_coord is not None:
                step_m = geo.haversine_m(self._last_fix_coord[0], self._last_fix_coord[1], lat, lon)
                if 2.0 <= step_m <= 5000.0:
                    self.dist_m += step_m
            self._last_fix_coord = (lat, lon)

    def _collect_sample(self, is_moving, g_delta):
        self.seq += 1

        # 1. 射频采样：EC200U 原生返回 (rsrp_dbm, sinr_raw)；可选短暂开 DEBUG 吐出 +QENG 小区行
        rsrp, sinr_raw = None, None
        log = Log()
        if getattr(config, "CAPTURE_QENG_DETAIL", False):
            log.set_level(Log.DEBUG)
        try:
            sig = self.net.get_signal()
            if sig and len(sig) >= 2:
                rsrp, sinr_raw = sig[0], sig[1]
        except Exception as e:
            print("[SIG] read err:", e)
        finally:
            if getattr(config, "CAPTURE_QENG_DETAIL", False):
                log.set_level(Log.NONE)

        sinr_db = geo.sinr_raw_to_db(sinr_raw)
        csq_est = geo.rsrp_to_csq(rsrp)

        # 连续 N 点弱信号告警判定
        if rsrp is not None and rsrp < config.RSRP_ALERT_DBM:
            self.weak_streak += 1
        else:
            self.weak_streak = 0
        alert = self.weak_streak >= config.ALERT_CONSECUTIVE_N

        # 2. GNSS 读取与坐标纠偏
        loc = None
        if self.gnss_started:
            try:
                loc = self.gnss.get_location()
            except Exception:
                loc = None

        self._sync_rtc_if_needed(loc)
        now_lt = time.localtime()
        utc_iso = geo.format_iso_utc(now_lt)
        ts_unix = geo.mp_ts_to_unix(time.time())
        ts_synced = self.rtc_synced or (now_lt[0] >= 2024)

        lat = None
        lon = None
        gcj_lat = None
        gcj_lon = None
        alt = None
        spd = 0.0
        cog = None
        hdop = None
        sats = 0
        fix_mode = "NONE"

        if loc:
            lat = round(loc.get("latitude", 0.0), 6)
            lon = round(loc.get("longitude", 0.0), 6)
            gcj_lat, gcj_lon = geo.wgs84_to_gcj02(lat, lon)
            alt = round(loc.get("altitude", 0.0), 1)
            spd = round(loc.get("speed_kmh", 0.0), 1)
            cog = round(loc.get("cog", 0.0), 1)
            hdop = round(loc.get("hdop", 99.0), 2)
            sats = int(loc.get("satellites", 0))
            fix_mode = loc.get("fix_mode", "2D")
            dt_gnss = geo.parse_gnss_datetime(loc.get("date", ""), loc.get("utc_time", ""))
            if dt_gnss:
                utc_iso = geo.format_iso_utc(dt_gnss)

        # 3. 环境旁路传感器
        temp, humi, lux_v = self.sensors.read_environment()

        record = {
            "dev": config.DEVICE_ID,
            "seq": self.seq,
            "ts": ts_unix,
            "ts_ok": ts_synced,
            "utc": utc_iso,
            "lat": lat,
            "lon": lon,
            "gcj_lat": gcj_lat,
            "gcj_lon": gcj_lon,
            "alt": alt,
            "spd": spd,
            "cog": cog,
            "hdop": hdop,
            "sat": sats,
            "fix": fix_mode,
            "rsrp": rsrp,
            "sinr_raw": sinr_raw,
            "sinr": sinr_db,
            "csq": csq_est,
            "motion": 1 if is_moving else 0,
            "g_delta": g_delta,
            "temp": temp,
            "humi": humi,
            "lux_v": lux_v,
            "backfill": False,
            "alert": alert,
        }
        return record, alert

    def run_once(self, is_moving, g_delta):
        record, alert = self._collect_sample(is_moving, g_delta)
        self.sensors.pulse_sample_led()
        self._update_edge_stats(record, alert)

        # 始终落盘板载完整行程日志（即使无电脑/无订阅者也能完整保留户外路测数据）
        if self.trip_log is not None:
            try:
                self.trip_log.append(record)
            except Exception as e:
                print("[TRIP] append err:", e)

        published = self._publish_payload(record)
        if published:
            self._flush_backfill()
        else:
            try:
                self.storage.enqueue(record)
            except Exception as e:
                print("[STORE] enqueue err:", e)

        cache_bytes = self.storage.pending_bytes()
        trip_bytes = self.trip_log.size_bytes() if self.trip_log else 0
        online = published and self.net.is_connected()
        self.sensors.set_leds(
            online=online,
            gnss_fixed=(record["fix"] != "NONE"),
            alert_or_offline=(alert or not online or cache_bytes > 0),
        )
        self.sensors.update_lcd(
            rsrp=record["rsrp"],
            sinr_db=record["sinr"],
            csq_est=record["csq"],
            fix_mode=record["fix"],
            sats=record["sat"],
            motion=is_moving,
            online=online,
            cache_bytes=cache_bytes,
            alert=alert,
            trip_count=self.trip_total,
            dist_m=self.dist_m,
        )
        print(
            "[PROBE] #%d rsrp=%s sinr=%s csq=%d fix=%s sat=%d mot=%d pub=%s q=%dB trip=%dB alert=%s"
            % (
                record["seq"],
                record["rsrp"],
                record["sinr"],
                record["csq"],
                record["fix"],
                record["sat"],
                record["motion"],
                published,
                cache_bytes,
                trip_bytes,
                alert,
            )
        )
        if getattr(config, "PRINT_JSON_LINE", False):
            print("[PROBE_JSON] " + json.dumps(record))
        gc.collect()
        if config.ENABLE_GC_LOG:
            print("[MEM] free:", gc.mem_free())

    def run(self, max_cycles=0):
        print("=== UniKnect 基站信号巡检探针启动（独立边缘模式就绪）===")
        self._init_network_and_gnss()
        cycles = 0
        try:
            while True:
                self._poll_mqtt_commands()
                self._step_trip_sync()

                now_ms = time.ticks_ms()
                is_moving, g_delta = self.sensors.read_motion()
                if is_moving:
                    self.motion_until_ms = time.ticks_add(now_ms, config.MOTION_HOLD_S * 1000)
                active_motion = is_moving or time.ticks_diff(self.motion_until_ms, now_ms) > 0
                interval_s = config.INTERVAL_MOTION_S if active_motion else config.INTERVAL_STATIC_S

                manual = self.sensors.consume_manual_trigger()
                due = (
                    self.last_sample_ms == 0
                    or time.ticks_diff(now_ms, self.last_sample_ms) >= interval_s * 1000
                )
                if manual or due:
                    self.last_sample_ms = now_ms
                    self.run_once(active_motion, g_delta)
                    cycles += 1
                    if max_cycles > 0 and cycles >= max_cycles:
                        break

                time.sleep_ms(200)
        except KeyboardInterrupt:
            print("\n[EXIT] KeyboardInterrupt received")
        finally:
            self.cleanup()

    def cleanup(self):
        try:
            if self.mqtt is not None:
                self.mqtt.disconnect()
        except Exception:
            pass
        try:
            if self.gnss_started:
                self.gnss.stop()
        except Exception:
            pass
        try:
            self.net.deinit()
        except Exception:
            pass
        try:
            self.sensors.deinit()
        except Exception:
            pass
        print("[CLEANUP] all hardware resources released")
