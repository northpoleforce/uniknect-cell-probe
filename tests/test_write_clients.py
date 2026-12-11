import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import serial_bridge  # noqa: E402


def test_serial_bridge_posts_optional_token():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append((self.headers.get("X-Admin-Token"), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = "http://127.0.0.1:%d/api/ingest" % server.server_port
        assert serial_bridge.post_point(url, {"dev": "probe"}) == {"ok": True}
        assert serial_bridge.post_point(url, {"dev": "probe"}, "0123456789abcdef") == {"ok": True}
        assert requests == [(None, {"dev": "probe"}), ("0123456789abcdef", {"dev": "probe"})]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_serial_bridge_main_loads_token_environment_and_file(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(serial_bridge, "run_bridge", lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(sys, "argv", ["serial_bridge.py"])
    monkeypatch.delenv("UNIKNECT_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("UNIKNECT_ADMIN_TOKEN_FILE", raising=False)
    serial_bridge.main()
    assert calls[-1]["admin_token"] is None
    token_file = tmp_path / "token"
    token_file.write_text("file-token-0123456789\n")
    monkeypatch.setenv("UNIKNECT_ADMIN_TOKEN_FILE", str(token_file))
    serial_bridge.main()
    assert calls[-1]["admin_token"] == "file-token-0123456789"
    monkeypatch.setenv("UNIKNECT_ADMIN_TOKEN", "env-token-0123456789")
    serial_bridge.main()
    assert calls[-1]["admin_token"] == "env-token-0123456789"


def test_serial_bridge_rejects_remote_plaintext_token():
    with pytest.raises(ValueError, match="HTTPS"):
        serial_bridge.post_point("http://example.com/api/ingest", {}, "secret")


def test_serial_bridge_does_not_forward_token_on_redirect():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(self.path)
            self.send_response(307)
            self.send_header("Location", "/other")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(urllib.error.HTTPError):
            serial_bridge.post_point("http://127.0.0.1:%d/api/ingest" % server.server_port, {}, "secret")
        assert requests == ["/api/ingest"]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_serial_bridge_forwards_token_with_serial_sample(monkeypatch):
    calls = []

    class FakeSerial:
        def __init__(self, *args, **kwargs):
            self.reads = iter([b'[PROBE_JSON] {"dev":"probe","seq":1}\n'])

        def reset_input_buffer(self):
            pass

        def read(self, size):
            try:
                return next(self.reads)
            except StopIteration:
                raise KeyboardInterrupt

        def close(self):
            pass

    monkeypatch.setattr(serial_bridge.serial, "Serial", FakeSerial)
    monkeypatch.setattr(serial_bridge, "post_point", lambda url, record, admin_token=None: calls.append((url, record, admin_token)) or {"ok": True})
    serial_bridge.run_bridge(ingest_url="http://example/api/ingest", admin_token="token")
    assert calls == [("http://example/api/ingest", {"dev": "probe", "seq": 1}, "token")]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is required to exercise the page JavaScript")
def test_admin_write_feedback_and_refresh_behavior():
    script = r'''
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const html = fs.readFileSync(process.argv[1], "utf8");
const adminCode = html.slice(html.indexOf("    async function adminFetch("), html.indexOf("    function escapeHtml("));
const handlersCode = html.slice(html.indexOf('    document.getElementById("btnSimulate").addEventListener'), html.indexOf('    document.getElementById("btnFit").addEventListener'));
assert(adminCode.includes("async function adminFetch") && handlersCode.includes("btnClearSim"));
let replies = [], requests = [], alerts = [], promptValue = null, refreshes = 0;
const stored = new Map(), handlers = {};
const context = {
  fetch: async (url, opts) => { requests.push([url, opts]); const reply = replies.shift(); if (reply instanceof Error) throw reply; return reply; },
  sessionStorage: { getItem: k => stored.get(k) || null, setItem: (k, v) => stored.set(k, v), removeItem: k => stored.delete(k) },
  window: { prompt: () => promptValue, alert: msg => alerts.push(msg), confirm: () => true },
  document: { getElementById: id => ({ addEventListener: (_, fn) => { handlers[id] = fn; } }) },
  withButtonLock: async (_, fn) => fn(), stopPlayback: () => {},
  state: { source: "backend", stats: null }, loadSavedRealLoc: () => null,
  refreshFromBackend: async () => { refreshes++; }, isCompactViewport: () => false,
};
vm.createContext(context);
vm.runInContext(adminCode + handlersCode, context);
const response = status => ({ status, ok: status >= 200 && status < 300 });
(async () => {
  for (const id of ["btnSimulate", "btnClearSim", "btnClear"]) {
    replies = [response(403)]; alerts = []; refreshes = 0;
    await handlers[id]();
    assert.equal(refreshes, 0, id); assert.equal(alerts.length, 1, id); assert(alerts[0].includes("写入被拒绝"));
  }
  replies = [response(401), response(200)]; requests = []; promptValue = " token "; refreshes = 0;
  await handlers.btnClear();
  assert.equal(requests[1][1].headers["X-Admin-Token"], "token");
  assert.equal(stored.get("uniknect_admin_token"), "token"); assert.equal(refreshes, 1);
  replies = [response(401), response(401)]; alerts = []; refreshes = 0;
  await handlers.btnClear();
  assert.equal(stored.has("uniknect_admin_token"), false); assert.equal(refreshes, 0); assert(alerts[0].includes("令牌无效"));
  replies = [response(401), response(403)]; alerts = []; refreshes = 0;
  await handlers.btnClear();
  assert.equal(stored.has("uniknect_admin_token"), false); assert.equal(refreshes, 0); assert(alerts[0].includes("写入被拒绝"));
  replies = [response(401)]; promptValue = null; alerts = []; refreshes = 0;
  await handlers.btnClear(); assert.equal(refreshes, 0); assert.equal(alerts.length, 0);
  replies = [new Error("offline")]; alerts = [];
  await handlers.btnClear(); assert(alerts[0].includes("无法连接"));
})().catch(err => { console.error(err); process.exitCode = 1; });
'''
    subprocess.run([shutil.which("node"), "-e", script, str(ROOT / "web" / "index.html")], check=True)
