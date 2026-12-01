"""
安卓录屏：走设备自带的 screenrecord，录完 adb pull 回本地。

为什么不再用 scrcpy：
- `--no-window` 下偶发 SIGSEGV（returncode=-11），一崩用例就红；
- 要占本机 27183-27199 共 17 个端口，泄漏一个少一个，跑到第 16 次必挂；
- 还依赖本机二进制、OpenGL 和 ffmpeg。
screenrecord 是系统自带（Android 4.4+）、不占本地端口，代价是文件先写设备、要 pull 回来。

关键参数 `--time-limit 0`：去掉默认的 180 秒上限，可以一直录到我们发信号为止，
所以不需要分段录制再拼接。
"""
import os
import shutil
import shlex
import signal
import subprocess
import tempfile
import time
import uuid

import allure

from applib_ui.utils.log import logger

# 设备端落地目录：/sdcard 不需要额外权限，pull 完立即删
_REMOTE_DIR = "/sdcard"
# 码率：静止画面实际码率远低于它，4M 与原 scrcpy 配置持平
_BIT_RATE = "4000000"
# 等设备端文件出现（编码器初始化 + 首个分片落盘）
_START_TIMEOUT = 10
_START_RETRY = 2
# kill -2 之后要等 screenrecord 把 moov 写完，否则 pull 回来的文件放不了
_STOP_WAIT = 1.5


class AdbRecorder:
    """一台设备一个实例；start / stop 必须配对，stop 负责 pull 并清理设备端文件"""

    def __init__(self, serial: str):
        self.serial = serial
        self.file_path = None      # 本地目标路径
        self.remote = None         # 设备端路径
        self.proc = None           # 一直挂着的 `adb shell screenrecord`
        self._log_file = None

    # ---------- adb 小工具 ----------
    def _adb(self, *args, timeout=15):
        return subprocess.run(["adb", "-s", self.serial, *args],
                              capture_output=True, text=True, timeout=timeout)

    def _shell(self, cmd, timeout=15):
        return self._adb("shell", cmd, timeout=timeout)

    def _remote_size(self) -> int:
        out = self._shell(f"stat -c %s {shlex.quote(self.remote)} 2>/dev/null || echo 0").stdout.strip()
        try:
            return int(out or 0)
        except ValueError:
            return 0

    def _device_pid(self):
        """设备端 screenrecord 的 pid；没有则 None"""
        out = self._shell("pidof screenrecord").stdout.strip()
        for pid in out.split():
            if pid.isdigit() and self.remote:
                args = self._shell(f"cat /proc/{pid}/cmdline").stdout.split('\x00')
                if self.remote in args:
                    return pid
        return None

    def _popen(self, cmd):
        self._close_log()
        self._log_file = tempfile.TemporaryFile()
        return subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=self._log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    def _read_log(self) -> str:
        if self._log_file is None:
            return ""
        self._log_file.seek(0)
        return self._log_file.read().decode("utf-8", "replace")

    def _close_log(self):
        if self._log_file is not None:
            try:
                self._log_file.close()
            except OSError:
                pass
            self._log_file = None

    # ---------- 录制 ----------
    def start(self, file_path: str) -> bool:
        if not shutil.which("adb"):
            raise FileNotFoundError("未找到 adb，请确认 platform-tools 已加入 PATH")

        self.file_path = file_path
        self.remote = f"{_REMOTE_DIR}/applib-ui-{uuid.uuid4().hex}.mp4"
        cmd = ["adb", "-s", self.serial, "shell", shlex.join([
            "screenrecord", "--time-limit", "0", "--bit-rate", _BIT_RATE, self.remote,
        ])]

        for attempt in range(1, _START_RETRY + 1):
            if os.path.exists(file_path):
                os.remove(file_path)
            self._shell(f"rm -f {self.remote}")
            self.proc = self._popen(cmd)

            deadline = time.time() + _START_TIMEOUT
            started = False
            while time.time() < deadline:
                if self.proc.poll() is not None:
                    break
                if self._remote_size() > 0:
                    started = True
                    break
                time.sleep(0.3)

            if started:
                logger.info(f"录屏已开始({attempt}/{_START_RETRY}): {file_path}"
                            f"（设备端 {self.remote}）")
                return True

            err = self._read_log().strip()
            logger.warning(f"第 {attempt}/{_START_RETRY} 次启动录屏失败："
                           f"{err.splitlines()[0] if err else '设备端文件未写入'}")
            self._stop_device()
            if attempt < _START_RETRY:
                time.sleep(0.5)

        logger.error(f"screenrecord 没起来，本次不会生成录屏文件：{self._read_log()[-400:] or '(无输出)'}")
        self._shell(f"rm -f {self.remote}")
        self.proc = None
        self.remote = None
        self._close_log()
        return False

    def stop(self):
        """停录制 → 等 moov 落盘 → pull 回本地 → 删设备端文件"""
        if self.proc is None and not self.remote:
            return None
        self._stop_device()
        # screenrecord 收到 SIGINT 后才会写 moov，早了 pull 回来就是坏文件
        time.sleep(_STOP_WAIT)
        try:
            ok = self._pull() if self.remote else False
        finally:
            try:
                if self.remote:
                    self._shell(f"rm -f {self.remote}")
            finally:
                self.proc = None
                self.remote = None
                self._close_log()

        if ok and self.file_path and os.path.getsize(self.file_path) > 0:
            logger.info(f"录屏保存至: {self.file_path}")
            logger.info("录屏上传allure报告")
            allure.attach.file(
                self.file_path,
                attachment_type=allure.attachment_type.MP4,
                name=self.file_path,
            )
            return self.file_path

        logger.error("录屏文件为空或不存在（screenrecord 可能被系统杀掉，或设备存储不可写）")
        return None

    def _stop_device(self):
        """给设备端 screenrecord 发 SIGINT，并确保本地那个 adb shell 也退出"""
        pid = self._device_pid()
        if pid:
            self._shell(f"kill -2 {pid}")
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                logger.warning("adb shell 未退出，强制结束本地进程")
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass

    def _pull(self) -> bool:
        parent = os.path.dirname(os.path.abspath(self.file_path))
        os.makedirs(parent, exist_ok=True)
        try:
            result = self._adb("pull", self.remote, self.file_path, timeout=120)
        except subprocess.TimeoutExpired:
            logger.error("adb pull 超时（文件过大或设备卡住）")
            return False
        if result.returncode != 0:
            logger.error(f"adb pull 失败: {result.stderr.strip()[:200]}")
            return False
        return os.path.exists(self.file_path) and os.path.getsize(self.file_path) > 0
