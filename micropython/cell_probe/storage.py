# storage.py - 自适应断网缓存与补传队列（优先 SD 卡，无卡自动降级 UFS，支持 CPython 单测注入）

import json


class _QuectelFileBackend:
    """适配 quectel.File 的存储后端。"""

    def __init__(self, FileCls):
        self._File = FileCls

    def probe_sd(self):
        try:
            list(self._File.listdir("SD:*"))
            return True
        except Exception:
            # 某些 TF 卡目录空或需创建探测文件校验
            try:
                f = self._File.open("SD:_probe.tmp", "w")
                f.write(b"1")
                f.close()
                self._File.remove("SD:_probe.tmp")
                return True
            except Exception:
                return False

    def _exact_file_size(self, path):
        """
        优先按精确文件名调用 File.listdir(path) 查询单文件信息。
        实机验证 EC200U 的 File.listdir('*') 在文件数超过 7 个时会截断列表，
        直接传精确路径（AT+QFLST="<path>"）可准确命中任意位置的文件。
        """
        name = path[3:] if path.startswith("SD:") else path
        try:
            for info in self._File.listdir(path):
                iname = info.name()
                if iname == path or iname == name or iname.endswith(":" + name):
                    sz = info.size()
                    return sz if sz >= 0 else 0
        except Exception:
            pass
        return None

    def exists(self, path):
        sz = self._exact_file_size(path)
        if sz is not None:
            return True
        prefix = "SD:*" if path.startswith("SD:") else "*"
        name = path[3:] if path.startswith("SD:") else path
        try:
            for info in self._File.listdir(prefix):
                if info.name() == name or info.name().endswith(":" + name):
                    return True
            return False
        except Exception:
            return False

    def file_size(self, path):
        sz = self._exact_file_size(path)
        if sz is not None:
            return sz
        prefix = "SD:*" if path.startswith("SD:") else "*"
        name = path[3:] if path.startswith("SD:") else path
        try:
            for info in self._File.listdir(prefix):
                if info.name() == name or info.name().endswith(":" + name):
                    s = info.size()
                    return s if s >= 0 else 0
            return 0
        except Exception:
            return 0

    def free_bytes(self, use_sd=False):
        if use_sd:
            return None
        try:
            stat = self._File.statvfs("UFS")
            if stat and len(stat) >= 2:
                return int(stat[1])
        except Exception:
            pass
        return None

    def append_line(self, path, text):
        f = self._File.open(path, "a")
        try:
            # EC200U ql_fopen('a') 打开已有文件时指针默认在 0，必须显式 seek 到文件尾
            f.seek(0, self._File.SEEK_END)
            f.write(text.encode("utf-8"))
        finally:
            f.close()

    def write_text(self, path, text):
        f = self._File.open(path, "w")
        try:
            f.write(text.encode("utf-8"))
        finally:
            f.close()

    def read_text(self, path):
        f = self._File.open(path, "r")
        try:
            data = f.read(128)
            return data.decode("utf-8")
        finally:
            f.close()

    def read_chunk(self, path, offset, size):
        f = self._File.open(path, "r")
        try:
            f.seek(offset, self._File.SEEK_SET)
            return f.read(size)
        finally:
            f.close()

    def remove(self, path):
        try:
            if self.exists(path):
                self._File.remove(path)
        except Exception:
            pass


class ProbeStorage:
    """
    轻量低内存占用的 JSONL 断网缓存队列：
    - 优先使用 `SD:` TF 卡，若未插卡则自动降级至 EC200U `UFS:`；
    - 通过游标文件记录已补传偏移量，无需把整个缓存文件读入 STM32 RAM；
    - 支持最大容量上限，超限时轮转丢弃最老分片以保护介质。
    """

    def __init__(self, backend=None, ufs_limit=131072, sd_limit=2097152):
        if backend is None:
            from quectel import File
            backend = _QuectelFileBackend(File)
        self._b = backend
        self.use_sd = self._b.probe_sd()
        self.prefix = "SD:" if self.use_sd else ""
        self.max_bytes = sd_limit if self.use_sd else ufs_limit
        self.data_file = self.prefix + "probe_q.jsonl"
        self.old_file = self.prefix + "probe_q_old.jsonl"
        self.cursor_file = self.prefix + "probe_q.pos"
        self._has_data = self._b.file_size(self.data_file) > 0
        self._cursor = self._load_cursor() if self._has_data else 0

    @property
    def media_name(self):
        return "SD" if self.use_sd else "UFS"

    def _load_cursor(self):
        try:
            if not self._b.exists(self.cursor_file):
                return 0
            txt = self._b.read_text(self.cursor_file).strip()
            val = int(txt) if txt else 0
            size = self._b.file_size(self.data_file)
            if val < 0 or val > size:
                return 0
            return val
        except Exception:
            return 0

    def _save_cursor(self, val):
        self._cursor = val
        try:
            self._b.write_text(self.cursor_file, str(val))
        except Exception:
            pass

    def pending_bytes(self):
        if not self._has_data:
            return 0
        size = self._b.file_size(self.data_file)
        if size <= self._cursor:
            return 0
        return size - self._cursor

    def has_pending(self):
        return self.pending_bytes() > 0

    def enqueue(self, record_dict):
        """将采样字典序列化为单行 JSON 追加至离线队列。"""
        line = json.dumps(record_dict) + "\n"
        cur_size = self._b.file_size(self.data_file) if self._has_data else 0
        free_fn = getattr(self._b, "free_bytes", None)
        low_space = False
        if callable(free_fn):
            fb = free_fn(self.use_sd)
            if fb is not None and fb < len(line) + 8192:
                low_space = True
        if cur_size + len(line) > self.max_bytes or low_space:
            # 轮转：保留最新窗口，避免 UFS/SD 写爆
            self._b.remove(self.old_file)
            self._b.remove(self.data_file)
            self._save_cursor(0)
        self._b.append_line(self.data_file, line)
        self._has_data = True

    def read_batch(self, max_items=10):
        """
        从当前游标顺序读取最多 max_items 条缓存记录，
        返回 (items_list, next_cursor)。调用方发送成功后再调用 commit(next_cursor)。
        """
        size = self._b.file_size(self.data_file)
        if self._cursor >= size:
            if size > 0:
                self.clear()
            return [], 0

        items = []
        pos = self._cursor
        buf = b""
        while len(items) < max_items and pos < size:
            chunk = self._b.read_chunk(self.data_file, pos, 256)
            if not chunk:
                break
            pos += len(chunk)
            buf += chunk
            while b"\n" in buf and len(items) < max_items:
                idx = buf.index(b"\n")
                raw_line = buf[:idx]
                buf = buf[idx + 1:]
                if raw_line.strip():
                    try:
                        items.append(json.loads(raw_line.decode("utf-8")))
                    except Exception:
                        pass
        # 回退未消费完的 buf 长度，确保游标落在换行符边界
        next_cursor = pos - len(buf)
        return items, next_cursor

    def commit(self, next_cursor):
        """确认批量补传成功，推进游标；若队列已清空则删除缓存文件释放空间。"""
        size = self._b.file_size(self.data_file)
        if next_cursor >= size:
            self.clear()
        else:
            self._save_cursor(next_cursor)

    def clear(self):
        if self._has_data:
            self._b.remove(self.data_file)
        if self._b.exists(self.cursor_file):
            self._b.remove(self.cursor_file)
        self._has_data = False
        self._cursor = 0


class TripLog:
    """
    板载独立行程持久化记录器（脱离电脑/服务器时完整保存每条户外路测点）：
    - 复用同一个 FileBackend（优先 SD:，无卡降级 UFS:）；
    - 流式分片读取，支持手机通过 MQTT 远程拉取历史轨迹或返程 USB 一键导出。
    """

    def __init__(self, backend, use_sd=False, ufs_limit=262144, sd_limit=4194304):
        self._b = backend
        self.use_sd = use_sd
        self.prefix = "SD:" if use_sd else ""
        self.max_bytes = sd_limit if use_sd else ufs_limit
        self.file_path = self.prefix + "trip_log.jsonl"
        self.old_path = self.prefix + "trip_log_old.jsonl"

    def size_bytes(self):
        return self._b.file_size(self.file_path)

    def append(self, record_dict):
        line = json.dumps(record_dict) + "\n"
        cur_size = self.size_bytes()
        free_fn = getattr(self._b, "free_bytes", None)
        low_space = False
        if callable(free_fn):
            fb = free_fn(self.use_sd)
            if fb is not None and fb < len(line) + 16384:
                low_space = True
        if cur_size + len(line) > self.max_bytes or low_space:
            self._b.remove(self.old_path)
            self._b.remove(self.file_path)
        self._b.append_line(self.file_path, line)

    def read_chunk_items(self, offset=0, max_items=10):
        """从字节偏移 offset 起流式读取最多 max_items 条 JSONL 记录，返回 (items, next_offset, total_size)。"""
        size = self.size_bytes()
        if offset >= size:
            return [], size, size

        items = []
        pos = offset
        buf = b""
        while len(items) < max_items and pos < size:
            chunk = self._b.read_chunk(self.file_path, pos, 256)
            if not chunk:
                break
            pos += len(chunk)
            buf += chunk
            while b"\n" in buf and len(items) < max_items:
                idx = buf.index(b"\n")
                raw_line = buf[:idx]
                buf = buf[idx + 1:]
                if raw_line.strip():
                    try:
                        items.append(json.loads(raw_line.decode("utf-8")))
                    except Exception:
                        pass
        next_offset = pos - len(buf)
        return items, next_offset, size

    def clear(self):
        self._b.remove(self.file_path)
        self._b.remove(self.old_path)
