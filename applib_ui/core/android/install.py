"""安装 APK，并在安装期间处理文字匹配的确认按钮。"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from urllib.request import urlopen


DEFAULT_CONFIRM_TEXTS = ('安装', '继续安装', '允许本次安装', 'Install')


def install_apk(device, apk_path, confirm_texts=None, timeout=180):
    """支持本地文件或 HTTP(S) 链接；confirm_texts=[] 可关闭自动确认。"""
    if timeout <= 0:
        raise ValueError('timeout 必须大于 0')
    texts = DEFAULT_CONFIRM_TEXTS if confirm_texts is None else confirm_texts
    if not isinstance(texts, (list, tuple)) or any(
        not isinstance(text, str) or not text.strip() for text in texts
    ):
        raise ValueError('confirm_texts 必须是非空文字组成的列表或元组')

    source = os.fspath(apk_path)
    with tempfile.TemporaryDirectory(prefix='applib-ui-install-') as directory:
        if source.startswith(('https://', 'http://')):
            path = Path(directory) / 'app.apk'
            with urlopen(source, timeout=timeout) as response, path.open('wb') as output:
                shutil.copyfileobj(response, output)
        else:
            path = Path(source).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(path)

        process = subprocess.Popen(
            ['adb', '-s', device.serial, 'install', '-r', str(path)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        deadline = time.monotonic() + timeout
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f'APK 安装超时（{timeout}s）: {path.name}')
                try:
                    output, _ = process.communicate(timeout=min(0.3, remaining))
                    break
                except subprocess.TimeoutExpired:
                    for text in texts:
                        if process.poll() is not None or time.monotonic() >= deadline:
                            break
                        if device(text=text).click_exists(timeout=0.2):
                            break
            if process.returncode != 0 or 'Success' not in output.splitlines():
                raise RuntimeError(f'APK 安装失败: {output.strip()}')
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
