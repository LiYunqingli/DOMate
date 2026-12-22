# -*- coding: utf-8 -*-
"""记忆库看板：静态页面 + JSON API，零第三方依赖，默认只绑 127.0.0.1。

端点：
    GET    /                              管理页面
    GET    /static/<file>                 JS / CSS
    GET    /api/meta                      文件路径、统计、站点清单
    GET    /api/memories?site=&type=&tag=&q=&all=1
    GET    /api/memories/<id>             单条详情
    POST   /api/memories                  新建
    PUT    /api/memories/<id>             修改
    DELETE /api/memories/<id>             删除
    GET    /api/export                    下载全部记忆 JSON

写操作要求请求头 X-Requested-With: domate-memview，挡住跨站表单直接提交。
"""

import json
import os
import sys
import threading
import time
import traceback
import webbrowser

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lib.errors import DomateError
from lib.memory import SCHEMA_VERSION, MemoryStore, memory_path

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}
MUTATION_HEADER = "X-Requested-With"
MUTATION_VALUE = "domate-memview"
MAX_BODY = 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "DOMateMemview/1.0"

    # ---------------------------------------------------------------- 基础
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8",
              cache="no-store", extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            if extra_headers:
                for key, value in extra_headers.items():
                    self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            self.close_connection = True

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str))

    def _ok(self, data=None, code=200):
        payload = {"ok": True, "data": {} if data is None else data}
        self._json(payload, code)

    def _fail(self, http_code, err_code, message, hint=None):
        error = {"code": err_code, "message": message}
        if hint:
            error["hint"] = hint
        self._json({"ok": False, "error": error}, http_code)

    def _handle_error(self, exc):
        if isinstance(exc, DomateError):
            http_code = 400
            if exc.code == "E_MEMORY_NOT_FOUND":
                http_code = 404
            elif exc.code == "E_MEMORY_EXISTS":
                http_code = 409
            self._fail(http_code, exc.code, exc.message(), exc.hint_text())
            return
        traceback.print_exc()
        self._fail(500, "E_INTERNAL", str(exc))

    def _require_mutation_header(self):
        if self.headers.get(MUTATION_HEADER) != MUTATION_VALUE:
            self._fail(403, "E_FORBIDDEN", "缺少 %s 请求头，拒绝写入" % MUTATION_HEADER)
            return False
        return True

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > MAX_BODY:
            raise DomateError("E_REQUEST", message="请求体过大（上限 %d 字节）" % MAX_BODY)
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise DomateError("E_JSON", message="请求体不是合法 JSON：%s" % exc)
        if not isinstance(data, dict):
            raise DomateError("E_REQUEST", message="请求体必须是 JSON 对象")
        return data

    def _store(self):
        return MemoryStore(self.server.memory_file)

    # ---------------------------------------------------------------- GET
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                return self._static("index.html")
            if path.startswith("/static/"):
                return self._static(unquote(path[len("/static/"):]))
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if path == "/api/meta":
                with self.server.lock:
                    store = self._store()
                    stats = store.stats()
                    data = {
                        "file": store.path,
                        "exists": os.path.isfile(store.path),
                        "stats": stats,
                        "schema": SCHEMA_VERSION,
                        "updated_at": store.data.get("updated_at") or None,
                        "memory_served": self.server.started_at,
                        "now": time.time(),
                    }
                return self._ok(data)
            if path == "/api/memories":
                with self.server.lock:
                    store = self._store()
                    items = store.list(
                        site=(query.get("site") or [None])[0] or None,
                        kind=(query.get("type") or [None])[0] or None,
                        tag=(query.get("tag") or [None])[0] or None,
                        query=(query.get("q") or [None])[0] or None,
                        include_disabled=(query.get("all") or [""])[0] in ("1", "true", "yes"),
                    )
                    stats = store.stats()
                    sites = sorted({m.get("site") for m in store.memories if m.get("site")})
                    tags = sorted({t for m in store.memories for t in (m.get("tags") or [])})
                return self._ok({
                    "items": items, "count": len(items), "stats": stats,
                    "sites": sites, "tags": tags, "file": store.path,
                    "updated_at": store.data.get("updated_at") or None,
                })
            if path.startswith("/api/memories/"):
                ref = unquote(path[len("/api/memories/"):])
                with self.server.lock:
                    item = self._store().get(ref)
                return self._ok({"memory": item})
            if path == "/api/export":
                with self.server.lock:
                    payload = self._store().export_data()
                fname = "domate-memories-%s.json" % time.strftime("%Y%m%d-%H%M%S")
                body = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
                return self._send(200, body, "application/json; charset=utf-8",
                                  extra_headers={"Content-Disposition": 'attachment; filename="%s"' % fname})
        except DomateError as exc:
            return self._handle_error(exc)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
            return
        except Exception as exc:  # noqa: BLE001
            return self._handle_error(exc)
        return self._fail(404, "E_NOT_FOUND", "not found: %s" % path)

    # ---------------------------------------------------------------- 写操作
    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path != "/api/memories":
            return self._fail(404, "E_NOT_FOUND", "not found")
        if not self._require_mutation_header():
            return
        try:
            body = self._read_json()
            kind = body.get("type") or ("fn" if body.get("ops") else "note")
            doc = body.get("doc")
            if doc is None:
                doc = body.get("content") or ""
            with self.server.lock:
                store = self._store()
                item = store.add(
                    site=body.get("site"),
                    title=body.get("title"),
                    kind=kind,
                    name=body.get("name"),
                    doc=doc,
                    tags=body.get("tags"),
                    params=body.get("params"),
                    returns=body.get("returns"),
                    ops=body.get("ops"),
                    enabled=body.get("enabled", True) is not False,
                )
            return self._ok({"memory": item}, code=201)
        except DomateError as exc:
            return self._handle_error(exc)
        except Exception as exc:  # noqa: BLE001
            return self._handle_error(exc)

    def do_PUT(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if not path.startswith("/api/memories/"):
            return self._fail(404, "E_NOT_FOUND", "not found")
        if not self._require_mutation_header():
            return
        ref = unquote(path[len("/api/memories/"):])
        try:
            body = self._read_json()
            changes = {}
            for key in ("site", "name", "title", "type", "doc", "tags", "params", "returns", "ops"):
                if key in body:
                    changes[key] = body[key]
            if "doc" not in body and "content" in body:
                changes["doc"] = body["content"]
            if "enabled" in body:
                changes["enabled"] = bool(body["enabled"])
            with self.server.lock:
                store = self._store()
                item = store.update(ref, **changes)
            return self._ok({"memory": item})
        except DomateError as exc:
            return self._handle_error(exc)
        except Exception as exc:  # noqa: BLE001
            return self._handle_error(exc)

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if not path.startswith("/api/memories/"):
            return self._fail(404, "E_NOT_FOUND", "not found")
        if not self._require_mutation_header():
            return
        ref = unquote(path[len("/api/memories/"):])
        try:
            with self.server.lock:
                item = self._store().delete(ref)
            return self._ok({"deleted": item})
        except DomateError as exc:
            return self._handle_error(exc)
        except Exception as exc:  # noqa: BLE001
            return self._handle_error(exc)

    # ---------------------------------------------------------------- 静态
    def _static(self, name):
        safe = os.path.normpath(name).replace("\\", "/")
        if safe.startswith("..") or os.path.isabs(safe):
            return self._fail(400, "E_REQUEST", "bad path")
        path = os.path.join(WEB_DIR, safe)
        if not os.path.isfile(path):
            return self._fail(404, "E_NOT_FOUND", "not found: %s" % safe)
        with open(path, "rb") as fp:
            body = fp.read()
        ctype = MIME.get(os.path.splitext(path)[1].lower(), "application/octet-stream")
        return self._send(200, body, ctype, cache="no-cache")


class MemoryServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, config, memory_file):
        ThreadingHTTPServer.__init__(self, addr, Handler)
        self.config = config
        self.memory_file = memory_file
        self.lock = threading.RLock()
        self.started_at = time.time()


def serve(config, host=None, port=None, open_browser=False, quiet=False):
    host = host or config.get("memory.web_host", "127.0.0.1")
    port = int(port or config.get("memory.web_port", 8900))
    memory_file = memory_path(config)
    try:
        server = MemoryServer((host, port), config, memory_file)
    except OSError as exc:
        raise SystemExit("端口 %s 不可用：%s（换个端口：mem serve --port 8901）" % (port, exc))
    url = "http://%s:%s/" % (host, port)
    if not quiet:
        try:
            store = MemoryStore(memory_file)
            count = len(store.memories)
        except DomateError:
            count = 0
        print("DOMate 记忆库  %s" % url)
        print("  记忆文件：%s（%d 条）" % (memory_file, count))
        print("  仅监听本地；Ctrl+C 退出")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.4)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if not quiet:
            print("\n记忆库已停止")
    return 0


if __name__ == "__main__":
    from lib.config import Config
    serve(Config())
