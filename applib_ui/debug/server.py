"""调试台的本地服务：一个页面 + 一组 JSON 接口，只用标准库"""
import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from applib_ui.utils.log import logger

from . import devices
from .page import PAGE
from .session import Session

_LOCK = threading.Lock()          # 连接 / 断开 / dump 串行，避免两路请求同时打设备
_STATE = {"session": None, "server": None}


def _session():
    return _STATE["session"]


class _Handler(BaseHTTPRequestHandler):
    server_version = "applib_ui-debug"

    # ---- 基础 ----
    def log_message(self, fmt, *args):
        pass                       # 不用访问日志刷屏

    def _send(self, body, ctype="application/json; charset=utf-8", code=200, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(json.dumps(obj, ensure_ascii=False).encode(), code=code)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    def _err(self, e):
        logger.warning(f"debug 接口异常: {e}")
        self._json({"ok": False, "error": str(e).splitlines()[0] if str(e) else e.__class__.__name__}, 500)

    # ---- GET ----
    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                self._send(PAGE.encode(), "text/html; charset=utf-8")
            elif path == "/api/devices":
                self._json(devices.list_all())
            elif path == "/api/state":
                s = _session()
                self._json({"ok": True, "connected": s is not None,
                            "info": s.info() if s else None})
            elif path == "/api/shot":
                s = _session()
                if s is None:
                    self.send_error(409, "no device")
                    return
                with _LOCK:
                    data = s.capture()
                self._send(data, "image/jpeg")
            else:
                self.send_error(404)
        except Exception as e:
            self._err(e)

    # ---- POST ----
    def do_POST(self):
        path = urlparse(self.path).path
        body = self._body()
        try:
            if path == "/api/connect":
                self._connect(body)
            elif path == "/api/disconnect":
                self._disconnect()
                self._json({"ok": True})
            elif path == "/api/tree":
                v = self._need()
                with _LOCK:
                    nodes = v.tree(refresh=bool(body.get("refresh")))
                self._json({"ok": True, "nodes": nodes, "home": v.is_home()})
            elif path == "/api/pick":
                v = self._need()
                with _LOCK:
                    self._json(v.pick(float(body.get("x", 0)), float(body.get("y", 0))))
            elif path == "/api/locate":
                v = self._need()
                idx = int(body.get("i", -1))
                with _LOCK:
                    nodes = v.tree()
                if idx < 0 or idx >= len(nodes):
                    self._json({"ok": False, "msg": "节点不存在"})
                    return
                from .tree import locate
                res = locate(nodes, idx, v.platform)
                nx, ny, nw, nh = res["node"]["rect"]
                res["box"] = [nx / v.win[0] if v.win[0] else 0, ny / v.win[1] if v.win[1] else 0,
                              nw / v.win[0] if v.win[0] else 0, nh / v.win[1] if v.win[1] else 0]
                res["ok"] = True
                self._json(res)
            elif path == "/api/tap":
                v = self._need()
                v.tap(float(body.get("x", 0)), float(body.get("y", 0)))
                self._json({"ok": True})
            elif path == "/api/swipe":
                v = self._need()
                v.swipe(float(body.get("x1", 0)), float(body.get("y1", 0)),
                        float(body.get("x2", 0)), float(body.get("y2", 0)))
                self._json({"ok": True})
            elif path == "/api/press":
                v = self._need()
                v.press(body.get("name") or "home")
                self._json({"ok": True})
            elif path == "/api/close":
                self._json({"ok": True})
                threading.Thread(target=self._shutdown, daemon=True).start()
            else:
                self.send_error(404)
        except Exception as e:
            self._err(e)

    # ---- 业务 ----
    def _need(self):
        s = _session()
        if s is None:
            raise RuntimeError("还没有连接设备")
        return s

    def _connect(self, body):
        platform = body.get("platform")
        dev_id = body.get("id")
        if platform not in ("ios", "android") or not dev_id:
            self._json({"ok": False, "error": "缺少 platform / id"}, 400)
            return
        with _LOCK:
            self._disconnect()
            logger.info(f"连接设备: {platform} / {dev_id}")
            s = Session(platform, dev_id)
            try:
                info = s.open()
            except Exception as e:
                try:
                    s.close()
                except Exception:
                    pass
                logger.error(f"连接失败: {e}")
                self._json({"ok": False, "error": str(e).splitlines()[0]}, 200)
                return
            _STATE["session"] = s
        self._json({"ok": True, "info": info})

    def _disconnect(self):
        s = _session()
        _STATE["session"] = None
        if s is not None:
            logger.info("断开设备")
            try:
                s.close()
            except Exception as e:
                logger.warning(f"断开清理失败: {e}")

    def _shutdown(self):
        srv = _STATE.get("server")
        if srv is not None:
            srv.shutdown()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        import sys
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
            return                 # 刷新页面 / 关标签都会触发，不算错误
        super().handle_error(request, client_address)


def serve(port: int = 0, open_browser: bool = True) -> str:
    srv = _Server(("127.0.0.1", port), _Handler)
    _STATE["server"] = srv
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    print(f"applib-ui debug: {url}")
    logger.info(f"调试台已启动: {url}")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n退出中…")
    finally:
        s = _session()
        _STATE["session"] = None
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
        srv.server_close()
        logger.info("调试台已关闭")
    return url
