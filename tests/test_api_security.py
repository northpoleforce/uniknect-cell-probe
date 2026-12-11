import http.client
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))
from app import create_server

TOKEN = 'test-token-with-enough-entropy'

@pytest.fixture
def api(tmp_path):
    servers = []
    def start(token=None, origin=None):
        httpd, ctx = create_server(host='127.0.0.1', port=0, db_path=str(tmp_path / f'{len(servers)}.db'),
                                   enable_mqtt=False, admin_token=token, public_origin=origin)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        servers.append((httpd, ctx))
        return httpd.server_port
    yield start
    for httpd, ctx in servers:
        httpd.shutdown()
        httpd.server_close()
        ctx.store.close()


def request(port, path, method='GET', headers=None, body=None):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


@pytest.mark.parametrize('path', ['/api/health', '/api/stats', '/api/recent', '/api/points', '/api/grid', '/api/alerts', '/api/export.csv', '/api/export.geojson'])
def test_all_sensitive_reads_require_token_even_if_proxy_omits_headers(api, path):
    port = api(TOKEN)
    assert request(port, path)[0] == 401
    status, headers, _ = request(port, path, headers={'X-Admin-Token': TOKEN})
    assert status == 200
    assert headers['Cache-Control'] == 'no-store'


def test_proxy_origin_and_browser_write_guards(api):
    port = api(TOKEN, 'https://probe.example')
    auth = {'X-Admin-Token': TOKEN, 'Content-Type': 'application/json'}
    assert request(port, '/api/clear', 'POST', auth, '{}')[0] == 200
    assert request(port, '/api/clear', 'POST', {**auth, 'X-Forwarded-For': '203.0.113.1', 'Origin': 'https://probe.example'}, '{}')[0] == 200
    for origin in ('http://probe.example', 'https://evil.example', 'https://probe.example/path', 'null'):
        assert request(port, '/api/clear', 'POST', {**auth, 'Origin': origin}, '{}')[0] == 403
    assert request(port, '/api/clear', 'POST', {**auth, 'Sec-Fetch-Site': 'cross-site'}, '{}')[0] == 403
    assert request(port, '/api/clear', 'POST', {'X-Admin-Token': TOKEN, 'Content-Type': 'text/plain'}, '{}')[0] == 415
    assert request(port, '/api/points', headers={'X-Forwarded-For': '1.2.3.4', 'Host': 'localhost'})[0] == 401


def test_local_fallback_rejects_spoofed_host_proxy_and_simple_forms(api):
    port = api()
    assert request(port, '/api/points')[0] == 200
    assert request(port, '/api/points', headers={'Host': 'evil.example'})[0] == 403
    assert request(port, '/api/points', headers={'X-Forwarded-For': ''})[0] == 403
    assert request(port, '/api/clear', 'POST', {'Content-Type': 'text/plain'}, '{}')[0] == 415
    assert request(port, '/api/clear', 'POST', {'Content-Type': 'application/json', 'Origin': f'https://127.0.0.1:{port}'}, '{}')[0] == 403
    assert request(port, '/api/clear', 'POST', {'Content-Type': 'application/json', 'Origin': f'http://127.0.0.1:{port}'}, '{}')[0] == 200
    assert request(port, '/api/clear', 'POST', {'Content-Type': 'application/json', 'Sec-Fetch-Site': 'cross-site'}, '{}')[0] == 403


def test_required_token_fails_closed_on_startup(tmp_path):
    env = {**os.environ, 'UNIKNECT_REQUIRE_TOKEN': '1'}
    env.pop('UNIKNECT_ADMIN_TOKEN', None)
    env.pop('UNIKNECT_ADMIN_TOKEN_FILE', None)
    result = subprocess.run([sys.executable, str(ROOT / 'server/app.py'), '--no-mqtt', '--db', str(tmp_path / 'x.db')], env=env, capture_output=True, text=True, timeout=5)
    assert result.returncode != 0
    assert 'UNIKNECT_REQUIRE_TOKEN=1' in result.stderr


def test_browser_auth_download_and_plaintext_guard():
    import shutil
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    script = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const html = fs.readFileSync(process.argv[1], 'utf8');
const code = html.slice(html.indexOf('    async function adminFetch('), html.indexOf('    function escapeHtml('));
let requests = [], alerts = [], clicked = false, nextStatus = 200;
const storage = new Map([['uniknect_admin_token', 'secret-token']]);
const context = {
  sessionStorage: {getItem: k => storage.get(k) || null, setItem: (k,v) => storage.set(k,v), removeItem: k => storage.delete(k)},
  window: {location: {protocol: 'https:', hostname: 'probe.example'}, alert: s => alerts.push(s), prompt: () => null},
  fetch: async (url, opts) => { requests.push([url, opts]); return {status: nextStatus, ok: nextStatus === 200, blob: async () => ({})}; },
  URL: {createObjectURL: () => 'blob:test', revokeObjectURL: () => {}},
  document: {createElement: () => ({click: () => {clicked = true}, remove: () => {}}), body: {appendChild: () => {}}},
  setTimeout: fn => fn(),
};
vm.createContext(context);
vm.runInContext(code, context);
(async () => {
  await context.downloadBackend('/api/export.csv', 'file.csv');
  assert.equal(requests[0][1].headers['X-Admin-Token'], 'secret-token');
  assert(clicked);
  await context.adminFetch('/api/clear', {method: 'POST'});
  assert.equal(requests[1][1].headers['Content-Type'], 'application/json');
  context.window.location.protocol = 'http:';
  await context.adminFetch('/api/points');
  assert.equal(requests.length, 2);
  assert(alerts.some(s => s.includes('HTTPS')));
})().catch(err => {console.error(err); process.exitCode = 1});
'''
    for page in ('index.html', 'mobile_standalone.html'):
        subprocess.run([node, '-e', script, str(ROOT / 'web' / page)], check=True, timeout=10)
