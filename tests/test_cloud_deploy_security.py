import http.server
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which('node') is None, reason='Node.js is required')
@pytest.mark.parametrize('page', ['index.html', 'mobile_standalone.html'])
def test_browser_mqtt_credentials_require_wss(page):
    source = (ROOT / 'web' / page).read_text(encoding='utf-8')
    start = source.index('    function connectDirectMqtt() {')
    end = source.index('      const streaksByDev = new Map();', start)
    function = source[start:end] + '\n    }\n'
    script = function + r'''
const assert = require('assert');
let values = {}, calls = [], badge;
const state = { mqttClient: null };
const window = { mqtt: { connect: (url, opts) => { calls.push({url, opts}); return {}; } } };
const document = { getElementById: id => id === 'liveModeTag' ? {} : {value: values[id]} };
function stopPlayback() {}
function syncConnBadge(text, level) { badge = [text, level]; }
function run(url, user, pass, allowed) {
  state.mqttClient = null;
  values = {mqttWsInput: url, mqttUserInput: user, mqttPassInput: pass};
  calls = []; badge = null; connectDirectMqtt();
  assert.equal(calls.length, allowed ? 1 : 0, url);
  if (!allowed) assert.equal(badge[1], 'err');
  return calls[0];
}
run('ws://example.test/mqtt', 'user', '', false);
run('ws://example.test/mqtt', '', 'pass', false);
run('ws://example.test/mqtt', 'user', 'pass', false);
run('ws://user:pass@example.test/mqtt', '', '', false);
run('wss://user:pass@example.test/mqtt', '', '', false);
run('https://example.test/mqtt', 'user', 'pass', false);
run('invalid', 'user', 'pass', false);
assert.equal(run('ws://example.test/mqtt', '', '', true).url, 'ws://example.test/mqtt');
const auth = run('wss://example.test/mqtt', 'user', 'pass', true);
assert.equal(auth.opts.username, 'user'); assert.equal(auth.opts.password, 'pass');
assert.equal(run('wss://example.test/mqtt', '', 'pass', true).opts.password, 'pass');
'''
    subprocess.run(['node', '-e', script], check=True)


def _embedded_python():
    script = (ROOT / 'scripts/deploy_cloud.sh').read_text(encoding='utf-8')
    commands = re.findall(r"/usr/bin/python3 -c '\n(.*?)\n'", script, re.S)
    assert len(commands) == 2
    assert script.index('PREFLIGHT_EOF\n\nrsync') < script.index('systemctl restart quectel-probe nginx')
    return commands


def _run(code, env, *args):
    clean_env = os.environ.copy()
    for key in ('UNIKNECT_ADMIN_TOKEN', 'UNIKNECT_ADMIN_TOKEN_FILE'):
        clean_env.pop(key, None)
    clean_env.update(env)
    return subprocess.run([sys.executable, '-c', code, *map(str, args)], env=clean_env,
                          text=True, capture_output=True, timeout=10)


def test_deploy_preflight_validates_credentials_without_disclosing_them(tmp_path):
    preflight, _ = _embedded_python()
    secret = 'quoted secret token 123456'
    token_file = tmp_path / 'token'
    token_file.write_text(secret, encoding='utf-8')
    assert _run(preflight, {'UNIKNECT_ADMIN_TOKEN_FILE': str(token_file)}).returncode == 0
    assert _run(preflight, {'UNIKNECT_ADMIN_TOKEN': secret, 'UNIKNECT_ADMIN_TOKEN_FILE': '/missing'}).returncode == 0
    for env in ({}, {'UNIKNECT_ADMIN_TOKEN': 'short'},
                {'UNIKNECT_ADMIN_TOKEN': secret + '\ninjected'},
                {'UNIKNECT_ADMIN_TOKEN_FILE': '/missing'}):
        result = _run(preflight, env)
        assert result.returncode != 0
        assert secret not in result.stdout + result.stderr


def test_deploy_health_check_sends_configured_token_without_logging_it(tmp_path):
    _, health = _embedded_python()
    secret = 'test secret token 123456'
    received = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            received.append(self.headers.get('X-Admin-Token'))
            self.send_response(200 if received[-1] == secret else 401)
            self.end_headers()
            self.wfile.write(b'{"ok":true}' if received[-1] == secret else b'forbidden')

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        health = health.replace('127.0.0.1:8088', f'127.0.0.1:{server.server_port}')
        token_file = tmp_path / 'token'
        token_file.write_text(secret, encoding='utf-8')
        result = _run(health, {'UNIKNECT_ADMIN_TOKEN_FILE': str(token_file)}, ROOT)
        assert result.returncode == 0 and '{"ok":true}' in result.stdout
        assert received[-1] == secret
        bad = _run(health, {'UNIKNECT_ADMIN_TOKEN': 'wrong token 123456789'}, ROOT)
        assert bad.returncode != 0
        assert secret not in result.stdout + result.stderr + bad.stdout + bad.stderr
        assert 'wrong token 123456789' not in bad.stdout + bad.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_deploy_cloud_hardens_nginx_and_avoids_public_mqtt_ws():
    script = (ROOT / 'scripts/deploy_cloud.sh').read_text(encoding='utf-8')
    assert 'Access-Control-Allow-Origin "*"' not in script
    assert 'proxy_pass http://127.0.0.1:8083' not in script
    assert 'ssl_reject_handshake on;' in script
    assert 'UMask=0077' in script
    assert 'CapabilityBoundingSet=' in script


def test_firmware_tls_fails_closed_without_ca_and_blocks_remote_clear_by_default():
    source = (ROOT / 'micropython/cell_probe/cell_probe.py').read_text(encoding='utf-8')
    cfg = (ROOT / 'micropython/cell_probe/config.py').read_text(encoding='utf-8')
    assert 'ALLOW_REMOTE_CLEAR_TRIP = False' in cfg
    assert 'MQTT_TLS_VERIFY = True' in cfg
    assert 'raise RuntimeError("TLS CA file missing: "' in source
    assert 'clear_trip_disabled' in source
    deploy = (ROOT / 'tools/deploy_probe.py').read_text(encoding='utf-8')
    assert '.example.py' in deploy
