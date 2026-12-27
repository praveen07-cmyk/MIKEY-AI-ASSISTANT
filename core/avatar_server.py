"""
Lightweight localhost asset server for the React + Three.js + VRM 3D avatar.

Serves `avatar_3d/dist/` and the user's configured `.vrm` model (default:
`config/mikey.vrm`) over `127.0.0.1` on an ephemeral port so QWebEngineView
loads ES modules, WebGL2 shaders, and `.vrm` assets cleanly without `file://`
CORS restrictions.
"""
from __future__ import annotations

import functools
import http.server
import mimetypes
from pathlib import Path
import threading

BASE_DIR = Path(__file__).resolve().parent.parent
DIST_DIR = BASE_DIR / "avatar_3d" / "dist"
DEFAULT_VRM = BASE_DIR / "config" / "mikey.vrm"

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("model/gltf-binary", ".vrm")
mimetypes.add_type("model/gltf-binary", ".glb")
mimetypes.add_type("application/wasm", ".wasm")


PREFERRED_PORT = 47821

_vrm_cache_lock = threading.Lock()
_vrm_cache: dict[str, tuple[int, int, str, bytes]] = {}


def _read_vrm_cached(vrm_path: str | Path) -> tuple[bytes, str] | None:
    p = Path(vrm_path)
    try:
        st = p.stat()
    except OSError:
        return None
    key = str(p.resolve())
    with _vrm_cache_lock:
        hit = _vrm_cache.get(key)
        if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return hit[3], hit[2]
    try:
        data = p.read_bytes()
    except OSError:
        return None
    etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
    with _vrm_cache_lock:
        _vrm_cache.clear()
        _vrm_cache[key] = (st.st_mtime_ns, st.st_size, etag, data)
    return data, etag


class _AvatarHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, vrm_getter=None, **kwargs):
        self._vrm_getter = vrm_getter
        super().__init__(*args, directory=str(DIST_DIR), **kwargs)

    def log_message(self, format, *args):  # noqa: A002
        pass  # Keep console clean

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        path_only = self.path.split("?", 1)[0]
        if path_only.startswith("/assets/"):
            # Vite output filenames are content-hashed and safe to cache indefinitely.
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        elif path_only == "/vrm/mikey.vrm":
            self.send_header("Cache-Control", "public, max-age=0, must-revalidate")
        else:
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def do_GET(self):  # noqa: N802
        path_only = self.path.split("?", 1)[0]
        if path_only == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if path_only == "/vrm/mikey.vrm":
            vrm_path = self._vrm_getter() if self._vrm_getter else DEFAULT_VRM
            res = _read_vrm_cached(vrm_path) if vrm_path else None
            if res is not None:
                data, etag = res
                if self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "model/gltf-binary")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("ETag", etag)
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_response(404)
            self.end_headers()
            return
        super().do_GET()


class AvatarAssetServer:
    def __init__(self, vrm_getter=None):
        self._vrm_getter = vrm_getter
        self._httpd: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0

    def start(self) -> int:
        if self._httpd is not None:
            return self.port
        if not (DIST_DIR / "index.html").is_file():
            raise FileNotFoundError(f"3D avatar bundle not built at {DIST_DIR}")
        handler = functools.partial(_AvatarHandler, vrm_getter=self._vrm_getter)
        try:
            # Fixed localhost port lets Chromium's disk HTTP cache hit across restarts.
            self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", PREFERRED_PORT), handler)
        except OSError:
            self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            daemon=True,
            name="AvatarAssetServer",
        )
        self._thread.start()
        return self.port

    def url(self, query: str = "") -> str:
        port = self.start()
        return f"http://127.0.0.1:{port}/{query}"

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
            self.port = 0
