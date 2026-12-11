# build_standalone_web.py - 将看板与本地 vendor 静态库打包为单文件 web/mobile_standalone.html（手机零服务器直连版）

import os

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
WEB_DIR = os.path.join(ROOT_DIR, "web")
VENDOR_DIR = os.path.join(WEB_DIR, "vendor")


def build_standalone():
    index_path = os.path.join(WEB_DIR, "index.html")
    out_path = os.path.join(WEB_DIR, "mobile_standalone.html")

    with open(index_path, "r", encoding="utf-8") as f:
        html = f.read()

    def _read_vendor(name):
        p = os.path.join(VENDOR_DIR, name)
        with open(p, "r", encoding="utf-8") as vf:
            return vf.read()

    for css_name in ("leaflet.min.css", "maplibre-gl.css"):
        tag = f'<link rel="stylesheet" href="/vendor/{css_name}" />'
        if tag in html and os.path.isfile(os.path.join(VENDOR_DIR, css_name)):
            html = html.replace(tag, f"<style>\n{_read_vendor(css_name)}\n</style>")

    for js_name in ("leaflet.min.js", "leaflet-heat.js", "maplibre-gl.js", "leaflet-maplibre-gl.js", "mqtt.min.js"):
        tag = f'<script src="/vendor/{js_name}"></script>'
        if tag in html and os.path.isfile(os.path.join(VENDOR_DIR, js_name)):
            js_src = _read_vendor(js_name).replace("</script>", "<\\/script>")
            html = html.replace(tag, f"<script>\n{js_src}\n</script>")

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)

    sz = os.path.getsize(out_path)
    print(f"[BUILD OK] {out_path} ({sz:,} bytes)")
    return out_path


if __name__ == "__main__":
    build_standalone()
