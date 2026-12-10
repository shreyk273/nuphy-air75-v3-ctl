"""Local control panel: http://127.0.0.1:<port>/  (loopback only)."""
from __future__ import annotations

import json
import os
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import nuphy as nk
from . import paths, state

_lock = threading.Lock()
MAX_BODY = 1 << 20
_HTML = os.path.join(os.path.dirname(__file__), "ui.html")


def meta() -> dict:
    return {
        "keys": [{"label": lbl, "x": k["x"], "y": k["y"], "led": k["led"]} for lbl, k in nk.KEY_BY_LABEL.items()],
        "keycodes": sorted(n for n, c in nk.KC.items()
                           if nk.KC_R.get(c) == n and c not in nk.DANGEROUS_KEYCODES
                           and (c < 0x100 or 0x7E00 <= c <= 0x7E5F or 0x7820 <= c <= 0x783F)),
        "backlight": list(nk.BACKLIGHT_R), "side": list(nk.SIDE_R), "shapes": nk.SHAPES,
        "debounce": list(nk.DEBOUNCE_R),
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _local(self):
        """Only this machine's own panel page: no other host name, and no request made by another site."""
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return False
        if self.path.startswith("/api/"):
            # A cross-site GET carries no Origin, so Sec-Fetch-Site is what tells a foreign page's fetch apart.
            if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
                return False
            port = self.server.server_port
            if self.headers.get("Origin", f"http://{host}:{port}") not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                return False
        return True

    def do_GET(self):
        if not self._local():
            return self._send(403, {"error": "forbidden"})
        if self.path == "/":
            with open(_HTML, "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if self.path == "/api/state":
            with _lock:
                return self._send(200, state.read())
        if self.path == "/api/meta":
            return self._send(200, meta())
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._local() or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self._send(403, {"error": "forbidden"})
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 <= size <= MAX_BODY:
                return self._send(400, {"error": "bad Content-Length"})
            body = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("expected a JSON object")
            with _lock:
                if self.path == "/api/apply":
                    return self._send(200, {"changes": state.apply(body)})
                if self.path == "/api/led":
                    with paths.device_lock(), nk.Air75() as k:
                        k.set_led_colors({int(i): str(c) for i, c in body["colors"].items()}, int(body.get("mode", 0)))
                    return self._send(200, {"ok": True})
        except json.JSONDecodeError as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:  # report device/validation errors to the UI
            return self._send(400, {"error": f"{type(e).__name__}: {e}"})
        self._send(404, {"error": "not found"})


def serve(port: int = 8765, open_browser: bool = True):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print("air75ctl control panel:", url, "(Ctrl-C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
