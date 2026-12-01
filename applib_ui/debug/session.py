"""调试会话：把两台设备的差异收在一处，对上层只暴露"截图 / 控件树 / 点按"

iOS 的隧道、WDA、端口转发全部复用 ``LocalWdaInit``，所以页面上选一台 iPhone
就等于把命令行的三步全做完了——这是相对 uiviewer 最实质的差别。
"""
import io
import threading
import time

from applib_ui.utils.log import logger

from . import tree as treelib


def _size(v):
    """window_size 在不同版本里返回 tuple / dict，统一成 (w, h)"""
    if isinstance(v, dict):
        return int(v.get("width", 0)), int(v.get("height", 0))
    if isinstance(v, (list, tuple)) and len(v) >= 2:
        return int(v[0]), int(v[1])
    return 0, 0


class Session:
    def __init__(self, platform: str, dev_id: str):
        self.platform = platform
        self.device_id = dev_id
        self.d = None                  # wda.Client / u2.Device
        self._wda_init = None          # iOS 才用得到
        self.win = (0, 0)              # 交互坐标系（安卓像素 / iOS 点）
        self.img = (0, 0)              # 截图像素
        self.scale = 1.0
        self.app = {}
        self._nodes = None             # 控件树缓存，刷新才重建
        self._lock = threading.RLock()

    # ---------- 连接 ----------
    def open(self):
        if self.platform == "android":
            import uiautomator2 as u2
            self.d = u2.connect(self.device_id)
        else:
            import wda
            from applib_ui.core.ios.local_wda import LocalWdaInit
            # 超时收紧：链路断了要尽快报错，不能像默认那样卡 180 秒
            if hasattr(wda, "HTTP_TIMEOUT"):
                wda.HTTP_TIMEOUT = 60
            logger.info(f"启动 WDA: {self.device_id}")
            self._wda_init = LocalWdaInit(self.device_id)
            _, _, _, url = self._wda_init.run()
            self.d = wda.Client(url)
            logger.info(f"WDA 就绪: {url}")
        self._refresh_meta()
        self._nodes = None
        return self.info()

    def _refresh_meta(self, capture=True):
        try:
            self.win = _size(self.d.window_size())
        except Exception:
            self.win = (0, 0)
        try:
            self.app = self.d.app_current() or {}
        except Exception:
            self.app = {}
        if capture:
            self.capture()

    def info(self):
        return {
            "platform": self.platform,
            "id": self.device_id,
            "win": list(self.win),
            "img": list(self.img),
            "scale": round(self.scale, 3),
            "home": self.is_home(),
            "app": {k: v for k, v in (self.app or {}).items() if isinstance(v, (str, int, float))},
        }

    def is_home(self):
        """
        当前是不是停在系统桌面

        **不能看 app_current**：iOS 上按了 Home 之后它依然返回上一个 App 的 bundleId
        （WDA 报的是它 attach 的那个 App），于是页面以为连着 App、截到的却是桌面 ——
        这就是"拾取到系统首页"的由来。控件树里出现 "Home screen icons" 才是可靠信号。
        """
        return bool(getattr(self, "_home", False))

    # ---------- 截图 ----------
    def capture(self) -> bytes:
        """截一张图，同时把 img/scale 校准好（比例尺由"截图像素 ÷ 窗口点"推出来）"""
        with self._lock:
            img = self.d.screenshot()
            if isinstance(img, (bytes, bytearray)):
                data = bytes(img)
                from PIL import Image
                with Image.open(io.BytesIO(data)) as im:
                    self.img = im.size
                    rgb = im.convert("RGB")
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=82)   # 页面只用来点选，JPEG 快得多
                data = buf.getvalue()
            else:
                self.img = img.size
                buf = io.BytesIO()
                img.convert("RGB").save(buf, format="JPEG", quality=82)
                data = buf.getvalue()
            if self.win[0]:
                self.scale = self.img[0] / self.win[0]
        return data

    # ---------- 控件树 ----------
    def tree(self, refresh=False):
        with self._lock:
            if self._nodes is None or refresh:
                t0 = time.time()
                if self.platform == "android":
                    self._nodes = treelib.parse_android(self.d.dump_hierarchy())
                else:
                    self._nodes = treelib.parse_ios(self.d.source(format="json"))
                self._home = treelib.looks_like_home(self._nodes, self.platform)
                logger.info(f"控件树: {len(self._nodes)} 个节点，{time.time() - t0:.1f}s"
                            + ("（系统桌面）" if self._home else ""))
            return self._nodes

    # ---------- 拾取 ----------
    def _to_point(self, fx, fy):
        """页面上的比例坐标 → 交互坐标（安卓像素 / iOS 点）"""
        x = fx * self.img[0] / (self.scale or 1)
        y = fy * self.img[1] / (self.scale or 1)
        return x, y

    def pick(self, fx, fy):
        nodes = self.tree()
        x, y = self._to_point(fx, fy)
        node = treelib.hit_test(nodes, x, y)
        if node is None:
            return {"ok": False, "msg": "这个位置没有控件"}
        res = treelib.locate(nodes, node["i"], self.platform)
        # 前端按比例画框：rect 是交互坐标，除以窗口尺寸
        nx, ny, nw, nh = node["rect"]
        res["box"] = [
            nx / self.win[0] if self.win[0] else 0,
            ny / self.win[1] if self.win[1] else 0,
            nw / self.win[0] if self.win[0] else 0,
            nh / self.win[1] if self.win[1] else 0,
        ]
        res["ok"] = True
        res["point"] = [round(fx, 4), round(fy, 4)]
        return res

    # ---------- 远程操作 ----------
    def tap(self, fx, fy):
        x, y = self._to_point(fx, fy)
        with self._lock:
            self.d.click(x, y)
        return True

    def swipe(self, fx1, fy1, fx2, fy2, duration=0.2):
        x1, y1 = self._to_point(fx1, fy1)
        x2, y2 = self._to_point(fx2, fy2)
        with self._lock:
            if self.platform == "android":
                self.d.swipe(x1, y1, x2, y2, duration=duration)
            else:
                self.d.swipe(x1, y1, x2, y2, duration)
        return True

    def press(self, name):
        with self._lock:
            self.d.press(name)
        return True

    # ---------- 关闭 ----------
    def close(self):
        if self.platform != "ios" or self._wda_init is None:
            self.d = None
            return
        # 顺序：WDA → relay → tunnel，反了会让 WDA 先去重连一个已经没了的隧道
        for name in ("kill_ios_wda", "kill_tidevice_relay", "kill_ios_tunnel"):
            try:
                getattr(self._wda_init, name)()
            except Exception as e:
                logger.warning(f"{name} 清理失败: {e}")
        self.d = None
        self._wda_init = None
