"""
本地看板：跑用例时起一个网页，左侧滚动日志、右侧设备实时画面。

    applib_ui.main(..., liveview=True)      # 起服务并打开浏览器
    applib_ui.main(..., liveview="serve")   # 只起服务（CI / 想自己开浏览器）

只监听 127.0.0.1，每个进程（即每台设备）一个端口，main 结束时自动关闭。

两个设计约束：
1. **不持有 driver**：`setup_method` 每个用例都会重建 driver，看板要贯穿整轮，
   所以画面源只认 serial / udid，自己管截图或端口转发。
2. **只用标准库**：`http.server` 起服务、`multipart/x-mixed-replace` 推画面，不引 web 框架。
   （历史原因：fastapi/uvicorn 曾被 uiviewer 连带装进来，但那不是给这里用的。）
"""
import base64
import html
import json
import mimetypes
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from urllib.parse import parse_qs, quote, urlparse

from applib_ui.utils.log import logger

# 页面最多显示这么多条日志，防止跑一整天把内存吃满
_LOG_MAX = 2000
# 软停（shouldstop）只在用例之间生效；用例本身跑满时，等这么久就强制中断
_FORCE_STOP_AFTER = 8
# 跑完之后看板还留多久（秒）：直接关掉的话，页面上的产物链接会变成"找不到网站"
_KEEP_AFTER_STOP = float(os.environ.get("APPLIB_UI_LIVEVIEW_KEEP", "300"))

# 一条流同时承载"日志"和"用例边界"：前端靠它把日志分到各自的用例卡片里。
# 都进同一个带序号的队列，SSE 的 ?since= 续传才不用为两类事件各写一套。
_EVENTS = deque(maxlen=_LOG_MAX * 2)
_EVENT_COND = threading.Condition()
_EVENT_SEQ = 0

# 用例表：id -> {id, name, nodeid, state, t0, t1, dur}
_CASES = {}
_CASE_SEQ = 0
# 0 表示"不在任何用例里"（启动/收尾这类会话日志）
_CURRENT_CASE = 0
_CASE_LOCK = threading.Lock()

# 产物：只认这些扩展名，且必须落在产物目录里（不能借 /media 读任意文件）
_MEDIA_KIND = {
    ".mp4": "video", ".webm": "video", ".mov": "video",
    ".jpg": "image", ".jpeg": "image", ".png": "image",
}
_VIDEO_MIME = {".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime"}
# 报告里单文件内嵌上限：base64 会膨胀 ~33%，再大浏览器打开会很难受，退回 file:// 链接
_INLINE_MAX = 200 * 1024 * 1024
# 记录开跑时刻，用来过滤掉上一轮遗留的录像/截图
_MEDIA_MARGIN = 1.0


def _emit(event: dict) -> int:
    """往事件流里塞一条（日志/用例事件共用），返回序号"""
    global _EVENT_SEQ
    with _EVENT_COND:
        _EVENT_SEQ += 1
        event = dict(event, i=_EVENT_SEQ)
        _EVENTS.append(event)
        _EVENT_COND.notify_all()
        return _EVENT_SEQ


def _log_sink(message):
    """loguru sink：打上"当前属于哪条用例"再入队"""
    _emit({
        "ev": "log",
        "t": message.record["time"].strftime("%H:%M:%S"),
        "lv": message.record["level"].name,
        "msg": message.record["message"],
        "case": _CURRENT_CASE,
    })


def _case_event(info: dict) -> dict:
    """用例事件：前端按 case 字段归并卡片，别用 id（会和日志的 case 字段对不上）"""
    return {
        "ev": "case",
        "case": info["id"],
        "name": info.get("name", ""),
        "nodeid": info.get("nodeid", ""),
        "state": info.get("state", ""),
        "t0": info.get("t0"),
        "t1": info.get("t1"),
        "dur": info.get("dur"),
    }


def case_start(name: str, nodeid: str = "") -> int:
    """
    用例开始：建卡片并把它设成"当前用例"

    之后所有日志都会带上这个 id，页面据此把日志塞进对应卡片。
    """
    global _CASE_SEQ, _CURRENT_CASE
    with _CASE_LOCK:
        _CASE_SEQ += 1
        cid = _CASE_SEQ
        info = {
            "id": cid,
            "name": name,
            "nodeid": nodeid,
            "state": "running",
            "t0": time.time(),
            "t1": None,
            "dur": None,
        }
        _CASES[cid] = info
        _CURRENT_CASE = cid
    _emit(_case_event(info))
    return cid


def case_end(state: str, dur: float = None):
    """用例结束：更新状态和耗时，并把"当前用例"清干净"""
    global _CURRENT_CASE
    with _CASE_LOCK:
        cid = _CURRENT_CASE
        if not cid:
            return                      # 已经收过尾（call 与 teardown 都会调，幂等）
        info = _CASES.get(cid) or {}
        info.update(state=state, t1=time.time(), dur=dur)
        _CURRENT_CASE = 0
    _emit(_case_event(info))


class _CasePlugin:
    """
    pytest 插件：把用例边界推给看板

    只靠日志文本猜"现在跑的是哪条用例"是不可靠的，pytest 自己最清楚边界，
    这里只做一件事：setup 开卡片、call 结束写结果。
    """

    def pytest_runtest_setup(self, item):
        self.reports = []
        case_start(item.name, item.nodeid)

    def pytest_runtest_logreport(self, report):
        self.reports.append(report)
        if report.when == "teardown":
            state = 'passed'
            for result in self.reports:
                if result.failed:
                    state = 'failed' if result.when == 'call' else 'error'
                    break
                if result.skipped:
                    state = 'skipped'
            case_end(state, sum(r.duration for r in self.reports))


class _StopPlugin:
    """
    pytest 插件：看板点了"停止"之后，让**当前用例正常收尾**再退出

    不能直接 SIGINT：KeyboardInterrupt 会绕过用例的 teardown_method，
    driver.close() 不执行 → scrcpy / tunnel / relay 全残留。
    这里在 teardown 阶段设 session.shouldstop，pytest 会在当前用例彻底结束后停下。
    """

    def __init__(self, event: threading.Event):
        self._event = event

    def pytest_runtest_teardown(self, item, nextitem):
        if self._event.is_set():
            item.session.shouldstop = "用户从看板停止"


class _AndroidFrames:
    """adb screencap 循环 -> 缩放 -> JPEG，默认 2fps（预览够用，也不抢 USB 带宽）"""

    def __init__(self, serial: str, fps: float = 2, max_width: int = 540):
        self.serial = serial
        self.interval = 1.0 / fps
        self.max_width = max_width
        self._frame = None
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._loop, name="liveview-frames", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _loop(self):
        from PIL import Image          # 安卓才用得到，延迟导入

        while not self._stop.is_set():
            t0 = time.time()
            try:
                raw = subprocess.run(
                    ["adb", "-s", self.serial, "exec-out", "screencap", "-p"],
                    capture_output=True, timeout=6,
                ).stdout
                if raw:
                    img = Image.open(BytesIO(raw)).convert("RGB")
                    if img.width > self.max_width:
                        h = int(img.height * self.max_width / img.width)
                        img = img.resize((self.max_width, h), Image.BILINEAR)
                    buf = BytesIO()
                    img.save(buf, "JPEG", quality=60)
                    with self._cond:
                        self._frame = buf.getvalue()
                        self._cond.notify_all()
            except Exception:
                # 取不到画面是常态（WDA 重启、拔线、用例间隙），不刷日志
                pass
            time.sleep(max(0.0, self.interval - (time.time() - t0)))

    def read(self, timeout=5):
        with self._cond:
            if self._frame is None:
                self._cond.wait(timeout)
            return self._frame

    def current(self):
        """最后一帧（不等待）：跑完之后页面拿它当静态图用"""
        with self._cond:
            return self._frame


class _IosFrames:
    """
    iOS 的 MJPEG 在设备 9100 上（WDA 提供），这里做两件事：

    1. `ios forward` 把端口转到本机；
    2. 后台线程把流转成"一帧一帧"缓存下来 —— 页面统一走 `/video`（和安卓一致），
       顺便留住最后一帧。

    为什么不让页面直连 forward：WDA 随**每个用例的 teardown** 就被 close 掉了，
    直连的话第一条用例跑完 `<img>` 就断（跑完彻底没图），而且 forward 端口每次都变。
    """

    def __init__(self, udid: str):
        self.udid = udid
        self.port = None
        self.proc = None
        self._frame = None
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        from applib_ui.utils.common import get_free_port
        from applib_ui.core.ios.local_wda import _child_env

        self.port = get_free_port()
        ios_bin = shutil.which("ios")
        if ios_bin:
            cmd = [ios_bin, "forward", str(self.port), "9100", f"--udid={self.udid}"]
        else:
            tidevice = shutil.which("tidevice")
            if not tidevice:
                raise RuntimeError("既没有 ios(go-ios) 也没有 tidevice，无法转发 MJPEG")
            cmd = [tidevice, "-u", self.udid, "relay", str(self.port), "9100"]
        # 必须用 _child_env()：否则 go-ios 会因为环境里的 ENABLE_GO_IOS_AGENT
        # 在默认端口再起一个不带 --udid 的全局 agent（会跟框架的 per-device agent 抢隧道）
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL,
                                     start_new_session=True, env=_child_env())
        time.sleep(1)
        if self.proc.poll() is not None:
            raise RuntimeError("MJPEG 端口转发失败")

        self._thread = threading.Thread(target=self._loop, name="liveview-ios", daemon=True)
        self._thread.start()

    def _loop(self):
        """从 forward 端口读 MJPEG，按 Content-Length 切帧；WDA 没起来就每秒重连"""
        import urllib.request

        url = self.url + "/"
        while not self._stop.is_set():
            try:
                with urllib.request.urlopen(url, timeout=8) as resp:
                    while not self._stop.is_set():
                        line = resp.readline()
                        if not line:
                            break
                        if not line.lower().startswith(b"content-length:"):
                            continue
                        length = int(line.split(b":", 1)[1].strip())
                        resp.readline()                     # 头与数据之间的空行
                        data = resp.read(length)
                        if data:
                            with self._cond:
                                self._frame = data
                                self._cond.notify_all()
                        resp.readline()                     # 帧后面的 CRLF
            except Exception:
                # WDA 没起来 / 用例切换时断流都走这里，按常态处理，不刷日志
                pass
            self._stop.wait(1.0)

    def read(self, timeout=5):
        with self._cond:
            if self._frame is None:
                self._cond.wait(timeout)
            return self._frame

    def current(self):
        with self._cond:
            return self._frame

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}" if self.port else ""


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    liveview = None

    def handle_error(self, request, client_address):
        """
        浏览器关标签、刷新、切设备时一定会 reset 连接，这属于正常现象

        socketserver 默认会把 traceback 打到 stderr，混在用例日志里很难看，这里静音；
        其它异常照旧交给父类。
        """
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass      # 不要把 HTTP 访问日志混进用例日志

    # ---------- 路由 ----------
    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path == "/":
                self._send_html()
            elif path == "/state":
                self._send_state()
            elif path == "/logs":
                self._send_logs()
            elif path == "/video":
                self._send_video()
            elif path == "/lastframe":
                self._send_last_frame()
            elif path == "/files":
                self._send_files()
            elif path == "/media":
                self._send_media()
            elif path == "/export":
                self._send_report()
            else:
                self.send_error(404)
        except (BrokenPipeError, ConnectionResetError):
            pass      # 浏览器关页面 / 切标签，正常现象

    # ---------- 各端点 ----------
    def do_POST(self):
        path = urlparse(self.path).path
        lv = self.server.liveview
        if path == "/stop":
            ok = lv.request_stop()
        elif path == "/close":
            ok = lv.request_close()
        else:
            self.send_error(404)
            return
        body = json.dumps({"ok": ok}, ensure_ascii=False).encode()
        self.send_response(200 if ok else 409)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self):
        lv = self.server.liveview
        body = PAGE.replace("{{DEVICE}}", html.escape(lv.device)).replace("{{PLATFORM}}", html.escape(lv.platform)) \
                   .replace("{{VIDEO}}", "/video").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_state(self):
        lv = self.server.liveview
        body = json.dumps({
            "platform": lv.platform,
            "device": lv.device,
            "video": "/video",
            "fps": lv.fps,
        }, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_files(self):
        items = self.server.liveview.scan_media()
        body = json.dumps({"count": len(items), "items": items}, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_media(self):
        rel = parse_qs(urlparse(self.path).query).get("path", [""])[0]
        path = self.server.liveview.resolve_media(rel)
        if path is None:
            self.send_error(404, "no such media")
            return
        self._send_file(path)

    def _send_file(self, path: str):
        """返回文件本体，带 Range 支持 —— 没有 206 的话 <video> 拖不动进度条"""
        size = os.path.getsize(path)
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        start, end, partial = 0, size - 1, False
        rng = self.headers.get("Range") or ""
        if rng.startswith("bytes="):
            head, _, tail = rng[len("bytes="):].partition("-")
            try:
                start = int(head) if head else 0
                end = int(tail) if tail else size - 1
            except ValueError:
                start, end = 0, size - 1
            else:
                end = min(end, size - 1)
                if start >= size or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                partial = True
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(max(0, end - start + 1)))
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            remain = max(0, end - start + 1)
            while remain > 0:
                chunk = f.read(min(262144, remain))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remain -= len(chunk)

    def _send_report(self):
        lv = self.server.liveview
        body = build_report(lv)
        safe = "".join(c if (c.isalnum() or c in "-._") else "_" for c in lv.device)
        name = f"applib-ui-{safe}-{time.strftime('%Y%m%d-%H%M%S')}.html"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_logs(self):
        since = int(parse_qs(urlparse(self.path).query).get("since", ["0"])[0])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        lv = self.server.liveview
        while True:
            with _EVENT_COND:
                batch = [e for e in _EVENTS if e["i"] > since]
                if not batch:
                    # 收尾时不要立刻退：_stop 已置位但缓冲里还有没推的（比如 "applib-ui stop."），
                    # 先退会让最后几条日志永远到不了页面
                    if lv._stop.is_set():
                        break
                    _EVENT_COND.wait(0.5)
                    continue
            since = batch[-1]["i"]
            for e in batch:
                self.wfile.write(b"data: " + json.dumps(e, ensure_ascii=False).encode() + b"\n\n")
            self.wfile.flush()

    def _send_last_frame(self):
        """
        最后一帧静态图

        跑完（尤其 iOS 的 WDA 被 close 掉）之后流就没了，页面靠这张图停在
        "最后一屏"，而不是一个破图 + 无限重连。
        """
        lv = self.server.liveview
        data = lv._last_frame
        if not data and lv.frames is not None and hasattr(lv.frames, "current"):
            data = lv.frames.current()
        if not data:
            self.send_error(404, "no frame yet")
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_video(self):
        lv = self.server.liveview
        frames = lv.frames
        if frames is None or not hasattr(frames, "read"):
            self.send_error(404, "no video source")
            return
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        lv = self.server.liveview
        while not lv._stop.is_set():
            data = frames.read(timeout=3)
            if not data:
                continue
            self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n")
            self.wfile.write(b"Content-Length: %d\r\n\r\n" % len(data))
            self.wfile.write(data)
            self.wfile.write(b"\r\n")
            self.wfile.flush()


class LiveView:
    """
    一个进程一个实例（即一台设备一个页面）

    @param platform: 'ios' / 'android'
    @param device:   udid / serial
    @param fps:      安卓截图帧率，默认 2
    @param open_browser: 是否自动打开浏览器（CI 上关掉）
    """

    def __init__(self, platform: str, device: str, fps: float = 2, open_browser: bool = True,
                 media_dirs=None):
        self.platform = platform
        self.device = device
        self.fps = fps
        self.open_browser = open_browser
        # 产物目录（相对启动时的 cwd）：用例的录屏/截图都落在这里
        self.media_dirs = tuple(media_dirs or ("videos", "shots"))
        self._started = 0.0
        self.frames = None
        self._last_frame = None      # 流停之前的最后一帧，供 /lastframe 使用
        self.url = ""
        self._server = None
        self._thread = None
        self._sink_id = None
        self._stop = threading.Event()
        # 停止请求：软停（shouldstop）由插件消费，硬停（SIGINT）由 watchdog 兜底
        self._armed = False
        self._stop_requested = threading.Event()
        # 跑完之后点「关闭看板」→ 唤醒 wait_close
        self._closed = threading.Event()
        self.stop_plugin = _StopPlugin(self._stop_requested)

    # ---------- 产物（录屏 / 截图） ----------
    def scan_media(self):
        """
        扫产物目录里本次运行产生的录像和截图（mtime >= 启动时刻）

        用"扫目录 + mtime"而不是解析日志：日志格式改一个字就匹配不到，文件本身才是事实。
        录制中的 mp4 大小还在变，所以每次请求都重新 stat，不缓存。
        """
        items, seen = [], set()
        since = self._started - _MEDIA_MARGIN
        for d in self.media_dirs:
            root = os.path.abspath(d)
            if not os.path.isdir(root):
                continue
            try:
                names = os.listdir(root)
            except OSError:
                continue
            for name in names:
                path = os.path.join(root, name)
                kind = _MEDIA_KIND.get(os.path.splitext(name)[1].lower())
                if not kind or path in seen or self.resolve_media(path) is None:
                    continue
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                if not os.path.isfile(path) or st.st_mtime < since:
                    continue
                seen.add(path)
                items.append({
                    "name": name,
                    "path": os.path.relpath(path),   # 相对 cwd，前端拿它请求 /media
                    "kind": kind,
                    "size": st.st_size,
                    "mtime": int(st.st_mtime),
                })
        items.sort(key=lambda x: x["mtime"])
        return items

    def resolve_media(self, rel: str):
        """
        把前端传来的相对路径解析成绝对路径，只放行产物目录内的媒体文件

        目录穿越（../）和任意扩展名都在这里挡住：这是本地服务，但一条构造过的链接
        不该能顺着 /media 读到产物目录之外的文件。
        """
        if not rel:
            return None
        roots = [os.path.realpath(d) for d in self.media_dirs]
        path = os.path.realpath(rel)
        if os.path.splitext(path)[1].lower() not in _MEDIA_KIND:
            return None
        if not any(path == r or path.startswith(r + os.sep) for r in roots):
            return None
        return path if os.path.isfile(path) else None

    def export_report(self, path_dir: str = ".") -> str:
        """把当前日志 + 产物写成一份 html，返回绝对路径（测试结束后由 runner 调）"""
        safe = "".join(c if (c.isalnum() or c in "-._") else "_" for c in self.device)
        os.makedirs(path_dir, exist_ok=True)
        path = os.path.join(path_dir, f"applib-ui-{safe}-{time.strftime('%Y%m%d-%H%M%S')}.html")
        with open(path, "wb") as f:
            f.write(build_report(self))
        return os.path.abspath(path)

    def request_close(self) -> bool:
        """页面点「关闭看板」：唤醒 wait_close"""
        self._closed.set()
        return True

    def wait_close(self, timeout: float = _KEEP_AFTER_STOP) -> bool:
        """
        跑完之后把看板再留一会儿

        直接 stop 的话页面上的产物链接和"导出报告"全变成"找不到网站" ——
        服务没了，页面却还在。等到用户点「关闭看板」或超时再真关。
        @param timeout: 秒；<=0 表示不超时（只在点关闭 / Ctrl-C 时退出）
        @return: True = 用户主动关的，False = 超时
        """
        return self._closed.wait(timeout if timeout and timeout > 0 else None)

    # ---------- 停止请求 ----------
    def arm(self):
        """允许接收停止请求（pytest 开始前调用）"""
        self._armed = True

    def disarm(self):
        self._armed = False

    def request_stop(self) -> bool:
        """
        看板点"停止"：先让当前用例正常收尾再退出，超时则 SIGINT 兜底
        @return: 是否接受（没在跑 / 已经请求过 → False）
        """
        if not self._armed or self._stop_requested.is_set():
            return False
        self._stop_requested.set()
        logger.warning(f"收到看板停止请求：当前用例结束后停止"
                       f"（{_FORCE_STOP_AFTER:.0f}s 内未结束则强制中断）")
        threading.Thread(target=self._force_stop_later, daemon=True).start()
        return True

    def _force_stop_later(self, delay: float = None):
        delay = _FORCE_STOP_AFTER if delay is None else delay
        time.sleep(delay)
        if not self._armed:
            return
        logger.warning(f"已请求停止但 {delay:.0f}s 仍未结束，强制中断（SIGINT）")
        try:
            os.kill(os.getpid(), signal.SIGINT)
        except Exception as e:
            logger.error(f"强制中断失败: {e}")

    # ---------- 生命周期 ----------
    def attach_logs(self):
        """
        只挂日志 sink，不启 HTTP 服务（幂等）

        sink 必须在入口日志之前挂上：runner 里的 "applib-ui start." 早于 start()，
        等 start() 才挂的话这一条永远进不了看板（deque 里没有，SSE 也补不回来）。
        """
        if self._sink_id is None:
            global _EVENT_SEQ, _CASE_SEQ, _CURRENT_CASE
            with _EVENT_COND:
                _EVENTS.clear()
                _EVENT_SEQ = 0
            with _CASE_LOCK:
                _CASES.clear()
                _CASE_SEQ = _CURRENT_CASE = 0
            # 只收 INFO 及以上，DEBUG 太吵；过掉自己的访问日志
            self._sink_id = logger.add(_log_sink, level="INFO")

    def start(self) -> str:
        self._started = time.time()   # 产物过滤基准：早于它的录像/截图算上一轮的
        if self.platform == "ios":
            # 转发失败只影响画面，日志必须还能看 —— 不能因为 relay 起不来把整个看板带崩
            try:
                frames = _IosFrames(self.device)
                frames.start()
                self.frames = frames
            except Exception as e:
                logger.warning(f"iOS 画面转发失败，看板只显示日志: {e}")
                self.frames = None
        else:
            frames = _AndroidFrames(self.device, fps=self.fps)
            frames.start()
            self.frames = frames

        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._server.liveview = self
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        name="liveview-http", daemon=True)
        self._thread.start()

        # 正常路径是 runner 提前挂好了；这里兜底，直接 new 出 LiveView 也能用
        self.attach_logs()
        logger.info(f"看板已启动: {self.url}（{self.platform} / {self.device}）")

        if self.open_browser:
            threading.Thread(target=self._open, daemon=True).start()
        return self.url

    def _open(self):
        try:
            webbrowser.open(self.url)
        except Exception as e:
            logger.warning(f"自动打开浏览器失败，请手动访问 {self.url}: {e}")

    def finish(self):
        """停止采集并保留最后一帧，HTTP 服务继续提供报告和产物。"""
        self.disarm()
        if self.frames is not None:
            try:
                self._last_frame = self.frames.current()
                self.frames.stop()
            except Exception as e:
                logger.warning(f'关闭画面采集失败: {e}')
            self.frames = None

    def stop(self):
        self.disarm()
        self._stop.set()
        # 唤醒卡在 wait 的 SSE 线程，让它们把缓冲里剩下的（收尾日志）推完；
        # handler 是 daemon 线程，进程退出时会被直接杀掉，所以这里等一小会儿
        with _EVENT_COND:
            _EVENT_COND.notify_all()
        time.sleep(0.25)
        if self._sink_id is not None:
            try:
                logger.remove(self._sink_id)
            except ValueError:
                pass
            self._sink_id = None
        if self.frames is not None:
            # 停流之前留住最后一帧：页面结束后要靠它停在最后一屏
            if self._last_frame is None and hasattr(self.frames, "current"):
                self._last_frame = self.frames.current()
            try:
                self.frames.stop()
            except Exception:
                pass
            self.frames = None
        if self._server is not None:
            # shutdown 必须从别的线程调用，这里在主线程，安全
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None


def _human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def _render_media(it) -> str:
    """单个产物 → figure；能内嵌就 base64，太大退回 file:// 路径"""
    path = os.path.abspath(it["path"])
    name = html.escape(it["name"])
    size = _human_size(it["size"])
    raw = None
    if it["size"] <= _INLINE_MAX:
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError:
            return ""
    if it["kind"] == "image":
        if raw is None:
            return (f'<figure><img src="file://{quote(path)}" alt="{name}">'
                    f'<figcaption>{name} · {size}</figcaption></figure>')
        mime = "image/png" if path.lower().endswith(".png") else "image/jpeg"
        b64 = base64.b64encode(raw).decode()
        return (f'<figure><img src="data:{mime};base64,{b64}" alt="{name}">'
                f'<figcaption>{name} · {size}</figcaption></figure>')
    if raw is None:
        url = "file://" + quote(path)
        return (f'<figure><video controls src="{url}"></video>'
                f'<figcaption><a href="{url}">{name}</a> · {size}（超出内嵌上限）</figcaption></figure>')
    mime = _VIDEO_MIME.get(os.path.splitext(path)[1].lower(), "video/mp4")
    b64 = base64.b64encode(raw).decode()
    return (f'<figure><video controls src="data:{mime};base64,{b64}"></video>'
            f'<figcaption>{name} · {size}</figcaption></figure>')


def _render_rows(logs) -> str:
    return "".join(
        f'<div class="r lv-{html.escape(r["lv"])}">'
        f'<span class="t">{html.escape(r["t"])}</span>'
        f'<span class="l">{html.escape(r["lv"])}</span>'
        f'<span class="m">{html.escape(r["msg"])}</span></div>'
        for r in logs)


def _case_block(cid, name, state, dur, logs, media, open_default: bool) -> str:
    """
    一个用例（或"会话"）的块

    产物放在 details **外面**：报告是给人看的，视频/截图必须一打开就在，
    不能因为日志被折叠就以为"没带上产物"；折叠只作用于日志明细。
    """
    badge = ""
    if state in ("passed", "failed", "error", "skipped"):
        cls = {"passed": "ok", "failed": "bad", "error": "bad", "skipped": "skip"}[state]
        text = {"passed": "PASSED", "failed": "FAILED", "error": "ERROR", "skipped": "SKIPPED"}[state]
        badge = f'<span class="badge {cls}">{text}</span>'
    elif state == "running":
        badge = '<span class="badge run">RUNNING</span>'
    meta = f"{len(logs)} 条"
    if dur:
        meta = f"{dur:.1f}s · {meta}"
    arts = "".join(_render_media(it) for it in media)
    arts_html = f'<div class="arts">{arts}</div>' if arts else ""
    rows = _render_rows(logs) or '<div class="empty">没有日志</div>'
    label = f"#{cid}" if cid else "SESSION"
    opened = " open" if open_default else ""
    return (f'<section class="case">'
            f'<details{opened}><summary>'
            f'<span class="cid">{label}</span>'
            f'<span class="cname">{html.escape(name)}</span>{badge}'
            f'<span class="cmeta">{meta}</span></summary>'
            f'<div class="cbody"><div class="logs">{rows}</div></div>'
            f'</details>{arts_html}</section>')


def build_report(lv) -> bytes:
    """
    把这一轮运行导出成单个自包含 html：按用例分组的日志 + 产物全部 base64 内嵌

    内嵌（而不是 file:// 路径）是为了报告能被直接发出去 —— 别人本地打开就能看图和播放录像，
    不依赖原机器上的 videos/ 目录。代价是体积随录像大小线性增长（6MB 录像 → 约 8MB 报告），
    所以超过 _INLINE_MAX 的大文件仍退回 file:// 路径，避免生成一个打不开的巨型 html。
    """
    items = lv.scan_media()
    logs = [e for e in _EVENTS if e["ev"] == "log"]
    cases = list(_CASES.values())

    # 产物按用例时间区间归属（录像在 teardown 才写完，所以区间要留点余量）；
    # 没落进任何用例的归"会话"，必须归到底，不然产物会凭空消失
    owned, used = {}, set()
    for c in cases:
        t0 = c["t0"] - _MEDIA_MARGIN
        t1 = (c.get("t1") or time.time()) + _MEDIA_MARGIN
        group = [it for it in items if t0 <= it["mtime"] <= t1]
        owned[c["id"]] = group
        used.update(it["path"] for it in group)
    session_media = [it for it in items if it["path"] not in used]
    session_logs = [r for r in logs if not r.get("case")]

    blocks = []
    if session_logs or session_media:
        blocks.append(_case_block(0, "会话", "", None, session_logs, session_media, True))
    for c in cases:
        blocks.append(_case_block(
            c["id"], c["name"], c["state"], c.get("dur"),
            [r for r in logs if r.get("case") == c["id"]],
            owned.get(c["id"], []),
            c["state"] not in ("passed", "skipped"),   # 通过的默认收起，失败的展开
        ))

    passed = sum(1 for c in cases if c["state"] == "passed")
    failed = sum(1 for c in cases if c["state"] in ("failed", "error"))
    total = sum(c.get("dur") or 0 for c in cases)

    return (_REPORT
            .replace("{{DEVICE}}", html.escape(lv.device))
            .replace("{{PLATFORM}}", html.escape(lv.platform))
            .replace("{{FIRST}}", logs[0]["t"] if logs else "-")
            .replace("{{LAST}}", logs[-1]["t"] if logs else "-")
            .replace("{{NOW}}", time.strftime("%Y-%m-%d %H:%M:%S"))
            .replace("{{LCOUNT}}", str(len(logs)))
            .replace("{{NCASE}}", str(len(cases)))
            .replace("{{NPASS}}", str(passed))
            .replace("{{NFAIL}}", str(failed))
            .replace("{{TOTAL}}", f"{total:.1f}s" if cases else "-")
            .replace("{{CASES}}", "".join(blocks) or '<div class="empty">没有用例</div>')).encode("utf-8")


_REPORT = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>applib-ui 报告 · {{DEVICE}}</title>
<style>
:root{--bg:#0a0c10;--panel:#141820;--line:#1f242d;--fg:#dfe5ee;--dim:#6f7a8d;
      --err:#ff6b6b;--warn:#f0b429;--ok:#3ddc84;--info:#5aa9ff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);
     font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:1100px;margin:0 auto;padding:26px 20px 60px}
h1{font-size:18px;margin:0 0 6px;letter-spacing:.2px}
.meta{color:var(--dim);font-size:12px;margin-bottom:18px}
.meta b{color:var(--fg);font-weight:500}
.stats{display:flex;gap:10px;margin-bottom:20px}
.stat{flex:1;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.stat span{display:block;font-size:11px;color:var(--dim);letter-spacing:.04em}
.stat b{font-size:20px;font-weight:500;font-variant-numeric:tabular-nums}
.stat.ok b{color:var(--ok)}
.stat.bad b{color:var(--err)}
section.case{background:var(--panel);border:1px solid var(--line);border-radius:12px;
     margin-bottom:12px;overflow:hidden}
section.case summary{display:flex;align-items:center;gap:10px;padding:10px 14px;
     cursor:pointer;list-style:none}
section.case summary::-webkit-details-marker{display:none}
section.case summary:hover{background:#171d26}
section.case details[open] summary{border-bottom:1px solid var(--line)}
.cid{color:var(--dim);font-size:11px;min-width:54px;font-variant-numeric:tabular-nums}
.cname{font-weight:500;word-break:break-all}
.badge{font-size:11px;padding:1px 7px;border-radius:5px;letter-spacing:.04em;flex:none}
.badge.ok{background:rgba(61,220,132,.12);color:var(--ok)}
.badge.bad{background:rgba(255,107,107,.12);color:var(--err)}
.badge.skip{background:#20262f;color:var(--dim)}
.badge.run{background:rgba(90,169,255,.12);color:var(--info)}
.cmeta{margin-left:auto;color:var(--dim);font-size:11px;font-variant-numeric:tabular-nums;flex:none}
.cbody{padding:6px 0 12px}
.logs{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12px}
.r{display:grid;grid-template-columns:58px 56px 1fr;gap:10px;padding:1px 14px}
.r:hover{background:#151a22}
.t{color:var(--dim);font-size:11px}
.l{text-align:right;font-weight:600;font-size:10.5px;color:var(--info)}
.m{white-space:pre-wrap;word-break:break-word}
.lv-WARNING{box-shadow:inset 2px 0 0 var(--warn)}
.lv-WARNING .l{color:var(--warn)}
.lv-WARNING .m{color:#ffe0a3}
.lv-ERROR,.lv-CRITICAL{box-shadow:inset 2px 0 0 var(--err)}
.lv-ERROR .l,.lv-CRITICAL .l{color:var(--err)}
.lv-ERROR .m,.lv-CRITICAL .m{color:#ffb3b3}
.lv-SUCCESS .l{color:var(--ok)}
.lv-DEBUG .l,.lv-TRACE .l{color:var(--dim)}
.lv-DEBUG .m,.lv-TRACE .m{color:var(--dim)}
.arts{display:flex;flex-wrap:wrap;gap:14px;padding:12px 14px}
figure{margin:0;width:200px;background:#0f131a;border:1px solid var(--line);
       border-radius:10px;overflow:hidden}
figure img,figure video{display:block;width:100%;height:180px;object-fit:cover;background:#000}
figcaption{padding:6px 9px;font-size:11px;color:var(--dim);word-break:break-all}
figcaption a{color:var(--info);text-decoration:none}
.empty{color:var(--dim);font-size:12px;padding:6px 14px}
</style>
</head>
<body><div class="wrap">
<h1>applib-ui 运行报告</h1>
<div class="meta">平台 <b>{{PLATFORM}}</b> · 设备 <b>{{DEVICE}}</b> · 日志 <b>{{LCOUNT}}</b> 条 ·
  时间 <b>{{FIRST}}</b> ~ <b>{{LAST}}</b> · 导出 <b>{{NOW}}</b></div>
<div class="stats">
  <div class="stat"><span>用例</span><b>{{NCASE}}</b></div>
  <div class="stat ok"><span>通过</span><b>{{NPASS}}</b></div>
  <div class="stat bad"><span>失败</span><b>{{NFAIL}}</b></div>
  <div class="stat"><span>总耗时</span><b>{{TOTAL}}</b></div>
</div>
{{CASES}}
</div></body>
</html>
"""


PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>applib-ui · {{DEVICE}}</title>
<style>
:root{--bg:#0a0c10;--panel:#141820;--line:#1f242d;--fg:#dfe5ee;--dim:#6f7a8d;
      --err:#ff6b6b;--warn:#f0b429;--ok:#3ddc84;--info:#5aa9ff}
*{box-sizing:border-box}
html,body{height:100%;overflow:hidden}
body{margin:0;display:flex;flex-direction:column;background:var(--bg);color:var(--fg);
     font:13px/1.55 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
header{flex:none;display:flex;align-items:center;gap:12px;height:46px;padding:0 18px;
       background:transparent;border-bottom:1px solid var(--line)}
.dot{width:7px;height:7px;border-radius:50%;background:var(--ok);box-shadow:0 0 7px var(--ok)}
.brand{font-weight:600;letter-spacing:.2px}
.tag{color:var(--dim);font-size:12px}
.tag b{color:var(--fg);font-weight:500}
#count,#timer{margin-left:auto;color:var(--dim);font-size:12px;font-variant-numeric:tabular-nums}
#timer{margin-left:18px}
#stop{margin-left:16px;padding:5px 12px;border-radius:7px;font:inherit;font-size:12px;
      color:#ff8f8f;background:rgba(255,107,107,.08);border:1px solid #4a2630;cursor:pointer;
      transition:background .15s,border-color .15s}
#stop:hover:not(:disabled){background:rgba(255,107,107,.18);border-color:#6b3440}
#stop:disabled{opacity:.45;cursor:default}
#stop.ended{color:#9fe8bd;background:rgba(61,220,132,.10);border-color:#2b5a41}
#stop.ended:hover:not(:disabled){background:rgba(61,220,132,.18);border-color:#3d7a58}
#ended{display:none;margin-left:12px;font-size:11px;color:var(--ok);letter-spacing:.04em}
#ended.on{display:inline}
#arts,#export{margin-left:10px;padding:5px 11px;border-radius:7px;font:inherit;font-size:12px;
      color:var(--fg);background:#1b212b;border:1px solid var(--line);cursor:pointer;
      transition:background .15s,border-color .15s}
#arts:hover,#export:hover{background:#222a36;border-color:#2f3947}
#arts b{color:var(--info);font-weight:600}
#drawer{position:fixed;top:46px;right:0;bottom:0;width:330px;background:var(--panel);
        border-left:1px solid var(--line);box-shadow:-16px 0 40px rgba(0,0,0,.45);
        display:flex;flex-direction:column;z-index:9}
#drawer[hidden]{display:none}
.dhead{display:flex;align-items:center;gap:10px;padding:12px 14px;border-bottom:1px solid var(--line);
       color:var(--dim);font-size:11px;letter-spacing:.1em;text-transform:uppercase}
.dhead span{margin-right:auto}
#dclose{background:none;border:0;color:var(--dim);font-size:18px;line-height:1;cursor:pointer;padding:0 4px}
#dclose:hover{color:var(--fg)}
#dbody{overflow:auto;padding:10px 12px;display:flex;flex-direction:column;gap:8px}
.art{display:flex;align-items:center;gap:10px;padding:8px;border:1px solid var(--line);
     border-radius:9px;text-decoration:none;color:var(--fg);background:#12161d}
.art:hover{border-color:#2f3947;background:#171d26}
.art img,.art .vico{width:56px;height:56px;border-radius:6px;object-fit:cover;background:#000;
     display:flex;align-items:center;justify-content:center;font-size:16px;color:var(--ok);flex:none}
.art .an{display:flex;flex-direction:column;gap:2px;min-width:0}
.art .an b{font-weight:500;font-size:12px;word-break:break-all}
.art .an small{color:var(--dim);font-size:11px}
.mlink{color:var(--info);text-decoration:none;border-bottom:1px dashed rgba(90,169,255,.5)}
.mlink:hover{color:#8cc4ff}
.empty{color:var(--dim);font-size:12px;padding:6px 2px}
main{flex:1;display:grid;grid-template-columns:minmax(260px,1fr) min(38%,360px);
     width:calc(100% - 32px);max-width:1180px;margin:12px auto 16px;min-height:0;
     background:var(--panel);border:1px solid var(--line);border-radius:14px;
     overflow:hidden;box-shadow:0 10px 32px rgba(0,0,0,.35)}
#logs{overflow:auto;padding:10px 12px;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
      font-size:12px;scrollbar-width:thin;min-width:0}
.case{margin-bottom:8px;border:1px solid var(--line);border-radius:10px;background:#10141b;overflow:hidden}
.case.session{background:transparent;border-color:#171d26}
.chead{display:flex;align-items:center;gap:8px;padding:6px 12px;background:#151a22;cursor:pointer;
       font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;font-size:12px}
.case.session .chead{background:transparent;color:var(--dim)}
.chead:hover{background:#171d26}
.chev{color:var(--dim);font-size:10px;width:10px;flex:none}
.cid{color:var(--dim);font-size:11px;min-width:44px;flex:none;font-variant-numeric:tabular-nums}
.cname{font-weight:500;word-break:break-all}
.cbadge{font-size:10.5px;padding:1px 6px;border-radius:4px;flex:none;letter-spacing:.04em}
.cbadge.ok{background:rgba(61,220,132,.12);color:var(--ok)}
.cbadge.bad{background:rgba(255,107,107,.12);color:var(--err)}
.cbadge.run{background:rgba(90,169,255,.12);color:var(--info)}
.cbadge.skip{background:#20262f;color:var(--dim)}
.cmeta{margin-left:auto;color:var(--dim);font-size:11px;flex:none;font-variant-numeric:tabular-nums}
.cbody{padding:4px 0 6px}
.case.collapsed .cbody{display:none}
.row{display:grid;grid-template-columns:58px 54px 1fr;gap:10px;padding:2px 8px;border-radius:4px}
.row:hover{background:#151a22}
.row.lv-ERROR,.row.lv-CRITICAL{box-shadow:inset 2px 0 0 var(--err)}
.row.lv-WARNING{box-shadow:inset 2px 0 0 var(--warn)}
.t{color:var(--dim);font-size:11px;line-height:1.75}
.lv{text-align:right;font-weight:600;font-size:10.5px;letter-spacing:.04em;line-height:1.85}
.m{white-space:pre-wrap;word-break:break-word}
.lv-ERROR .lv,.lv-CRITICAL .lv{color:var(--err)}
.lv-ERROR .m,.lv-CRITICAL .m{color:#ffb3b3}
.lv-WARNING .lv{color:var(--warn)}
.lv-WARNING .m{color:#ffe0a3}
.lv-SUCCESS .lv{color:var(--ok)}
.lv-INFO .lv{color:var(--info)}
.lv-DEBUG .lv,.lv-TRACE .lv{color:var(--dim)}
.lv-DEBUG .m,.lv-TRACE .m{color:var(--dim)}
aside{border-left:1px solid var(--line);display:flex;align-items:center;justify-content:center;
      padding:14px 18px 18px;min-width:0;min-height:0;overflow:hidden;position:relative}
#screen{max-width:100%;max-height:100%;width:auto;height:auto;object-fit:contain;display:block;
        border-radius:20px;box-shadow:0 12px 40px rgba(0,0,0,.55),0 0 0 1px #2a303a}
#novideo{display:none;color:var(--dim);font-size:12px;letter-spacing:.02em}
aside.no-video #screen{display:none}
aside.no-video #novideo{display:block}
</style>
</head>
<body>
<header>
  <span class="dot"></span>
  <span class="brand">applib-ui</span>
  <span class="tag">平台 <b>{{PLATFORM}}</b></span>
  <span class="tag">设备 <b>{{DEVICE}}</b></span>
  <span id="count">0 条</span>
  <span id="timer">00:00</span>
  <span id="ended">运行已结束 · 产物仍可查看</span>
  <button id="arts" type="button">产物 <b id="artn">0</b></button>
  <button id="export" type="button">导出报告</button>
  <button id="stop" type="button">停止测试</button>
</header>
<main>
  <section id="logs"></section>
  <aside id="stage">
    <img id="screen" src="{{VIDEO}}" alt="device screen">
    <div id="novideo">等待设备画面…</div>
  </aside>
</main>
<div id="drawer" hidden>
  <div class="dhead"><span>本次产物</span><button id="dclose" type="button">×</button></div>
  <div id="dbody"></div>
</div>
<script>
let last = 0, count = 0, stick = true, t0 = Date.now(), t1 = 0, ended = false;
const box = document.getElementById('logs');
const cnt = document.getElementById('count');
const timer = document.getElementById('timer');
const img = document.getElementById('screen');

box.addEventListener('scroll', () => {
  stick = box.scrollTop + box.clientHeight >= box.scrollHeight - 24;
});

const MEDIA_RE = /(videos|shots)\\/[^\\s"<>，,；;、]+\\.(mp4|webm|mov|jpg|jpeg|png)/gi;
function fillMsg(el, text) {
  const frag = document.createDocumentFragment();
  let idx = 0, m;
  MEDIA_RE.lastIndex = 0;
  while ((m = MEDIA_RE.exec(text))) {
    if (m.index > idx) frag.append(text.slice(idx, m.index));
    const a = document.createElement('a');
    a.className = 'mlink';
    a.href = '/media?path=' + encodeURIComponent(m[0]);
    a.target = '_blank';
    a.rel = 'noreferrer';
    a.textContent = m[0];
    frag.append(a);
    idx = m.index + m[0].length;
  }
  if (idx < text.length) frag.append(text.slice(idx));
  el.append(frag);
}

function markEnded() {
  if (ended) return;
  ended = true;
  document.getElementById('ended').classList.add('on');
  const b = document.getElementById('stop');
  b.textContent = '关闭看板';
  b.classList.add('ended');
  b.disabled = false;
  img.src = '/lastframe?t=' + Date.now();   // 流已停：切最后一帧静态图，别留个破图
}

const STATE_TEXT = {running: 'RUNNING', passed: 'PASSED', failed: 'FAILED', error: 'ERROR', skipped: 'SKIPPED'};
const STATE_CLS = {running: 'run', passed: 'ok', failed: 'bad', error: 'bad', skipped: 'skip'};
const cases = new Map();

function setCollapsed(c, val, byUser) {
  c.collapsed = val;
  c.el.classList.toggle('collapsed', val);
  c.chev.textContent = val ? '▸' : '▾';
  if (byUser) c.touched = true;
}

function ensureCase(cid, info) {
  let c = cases.get(cid);
  if (c) return c;
  const el = document.createElement('div');
  el.className = 'case' + (cid ? '' : ' session');
  const head = document.createElement('div'); head.className = 'chead';
  const chev = document.createElement('span'); chev.className = 'chev'; chev.textContent = '▾';
  const idSpan = document.createElement('span'); idSpan.className = 'cid';
  idSpan.textContent = cid ? ('#' + cid) : '会话';
  const nameSpan = document.createElement('span'); nameSpan.className = 'cname';
  nameSpan.textContent = (info && info.name) || '';
  const badge = document.createElement('span'); badge.className = 'cbadge';
  const meta = document.createElement('span'); meta.className = 'cmeta';
  head.append(chev, idSpan, nameSpan, badge, meta);
  const body = document.createElement('div'); body.className = 'cbody';
  el.append(head, body);
  c = {el: el, chev: chev, body: body, badge: badge, meta: meta, nameSpan: nameSpan,
       collapsed: false, touched: false, n: 0, dur: 0};
  cases.set(cid, c);
  head.addEventListener('click', () => setCollapsed(c, !c.collapsed, true));
  if (cid) box.append(el); else box.prepend(el);
  return c;
}

function paintMeta(c) {
  const parts = [];
  if (c.dur) parts.push(c.dur.toFixed(1) + 's');
  parts.push(c.n + ' 条');
  c.meta.textContent = parts.join(' · ');
}

function onCase(ev) {
  const c = ensureCase(ev.case, ev);
  if (ev.name) c.nameSpan.textContent = ev.name;
  if (ev.state) {
    c.badge.textContent = STATE_TEXT[ev.state] || ev.state;
    c.badge.className = 'cbadge ' + (STATE_CLS[ev.state] || '');
  }
  if (ev.dur) c.dur = ev.dur;
  if (ev.state === 'running') {
    setCollapsed(c, false, false);
  } else if ((ev.state === 'passed' || ev.state === 'skipped') && !c.touched) {
    setTimeout(() => { if (!c.touched) setCollapsed(c, true, false); }, 1500);
  }
  paintMeta(c);
}

function add(r) {
  if (r.msg === 'applib-ui stop.' && !t1) {   // 执行结束，计时停在收尾这一刻
    t1 = Date.now();
    markEnded();
  }
  const c = ensureCase(r.case || 0);
  const d = document.createElement('div');
  d.className = 'row lv-' + r.lv;
  const t = document.createElement('span'); t.className = 't'; t.textContent = r.t;
  const l = document.createElement('span'); l.className = 'lv'; l.textContent = r.lv;
  const m = document.createElement('span'); m.className = 'm';
  fillMsg(m, r.msg);
  d.append(t, l, m);
  c.body.appendChild(d);
  c.n++;
  paintMeta(c);
  cnt.textContent = (++count) + ' 条';
  if (stick) box.scrollTop = box.scrollHeight;
  while (count > 2000) {                 // 只淘汰最老的一行，不整块删卡片
    const first = box.querySelector('.cbody');
    if (!first || !first.firstChild) break;
    first.firstChild.remove();
    count--;
  }
}

function connect() {
  const es = new EventSource('/logs?since=' + last);
  es.onmessage = e => {
    try {
      const r = JSON.parse(e.data);
      last = r.i;
      if (r.ev === 'case') onCase(r); else add(r);
    } catch (_) {}
  };
  es.onerror = () => { es.close(); setTimeout(connect, 1000); };
}
connect();

setInterval(() => {
  const s = Math.floor(((t1 || Date.now()) - t0) / 1000);   // t1 置位后就不再走
  timer.textContent = String(Math.floor(s / 60)).padStart(2, '0') + ':' +
                      String(s % 60).padStart(2, '0');
}, 1000);

const VIDEO = '{{VIDEO}}';
const stage = document.getElementById('stage');
const stopBtn = document.getElementById('stop');

stopBtn.addEventListener('click', async () => {
  if (ended) {                       // 跑完了：这个按钮变成"关闭看板"
    stopBtn.disabled = true;
    stopBtn.textContent = '已关闭';
    try { await fetch('/close', {method: 'POST'}); } catch (_) {}
    return;
  }
  if (!confirm('确定停止本次测试吗？当前用例会先跑完并清理，然后退出。')) return;
  stopBtn.disabled = true;
  stopBtn.textContent = '正在停止…';
  try {
    const r = await fetch('/stop', {method: 'POST'});
    if (!r.ok) { stopBtn.textContent = '已结束'; }
  } catch (e) {
    stopBtn.textContent = '已断开';
  }
});
img.addEventListener('load', () => stage.classList.remove('no-video'));
img.addEventListener('error', () => {
  stage.classList.add('no-video');          // iOS 上 WDA 还没起来时会走到这里
  if (ended) return;                        // 跑完了：源已停，不再重连流
  setTimeout(() => { img.src = VIDEO + (VIDEO.includes('?') ? '&' : '?') + 't=' + Date.now(); }, 1500);
});

const artsBtn = document.getElementById('arts');
const artn = document.getElementById('artn');
const drawer = document.getElementById('drawer');
const dbody = document.getElementById('dbody');
const dclose = document.getElementById('dclose');
let artItems = [];

function sizeText(n) {
  const u = ['B', 'KB', 'MB', 'GB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i === 0 ? n : n.toFixed(1)) + ' ' + u[i];
}

function renderArts() {
  dbody.textContent = '';
  if (!artItems.length) {
    const e = document.createElement('div');
    e.className = 'empty';
    e.textContent = '本次运行还没有录屏或截图';
    dbody.append(e);
    return;
  }
  for (const it of artItems) {
    const url = '/media?path=' + encodeURIComponent(it.path);
    const a = document.createElement('a');
    a.className = 'art'; a.href = url; a.target = '_blank'; a.rel = 'noreferrer';
    if (it.kind === 'image') {
      const im = document.createElement('img'); im.src = url; im.alt = it.name;
      a.append(im);
    } else {
      const v = document.createElement('div'); v.className = 'vico'; v.textContent = '▶';
      a.append(v);
    }
    const box = document.createElement('div'); box.className = 'an';
    const b = document.createElement('b'); b.textContent = it.name;
    const s = document.createElement('small'); s.textContent = sizeText(it.size) + ' · ' + it.kind;
    box.append(b, s);
    a.append(box);
    dbody.append(a);
  }
}

async function loadArts() {
  try {
    const r = await fetch('/files', {cache: 'no-store'});
    const j = await r.json();
    artItems = j.items || [];
    artn.textContent = j.count;
    if (!drawer.hidden) renderArts();
  } catch (_) {}
}

artsBtn.addEventListener('click', () => {
  drawer.hidden = !drawer.hidden;
  if (!drawer.hidden) { loadArts(); renderArts(); }
});
dclose.addEventListener('click', () => { drawer.hidden = true; });
document.addEventListener('keydown', e => { if (e.key === 'Escape') drawer.hidden = true; });
document.getElementById('export').addEventListener('click', () => { location.href = '/export'; });
loadArts();
setInterval(loadArts, 3000);

</script>
</body>
</html>
"""
