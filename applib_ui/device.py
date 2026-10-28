"""设备安装工具及 pytest 驱动生命周期。"""

from pathlib import Path
import subprocess

from .running.conf import App


def install_app(app_path, did=None, *, confirm_texts=None, timeout=180):
    """安装本地 APK / IPA；多设备时用 did 指定 Android serial 或 iOS UDID。"""
    path = Path(app_path).expanduser()
    suffix = path.suffix.lower()
    if suffix not in ('.apk', '.ipa'):
        raise ValueError('安装文件必须是 .apk 或 .ipa')
    if not path.is_file():
        raise FileNotFoundError(path)

    if suffix == '.apk':
        import uiautomator2 as u2

        from .core.android.install import install_apk

        return install_apk(u2.connect(did), path, confirm_texts=confirm_texts, timeout=timeout)

    command = ['tidevice']
    if did is not None:
        command.extend(['-u', did])
    command.extend(['install', str(path)])
    subprocess.run(command, check=True, timeout=timeout)


def create_driver():
    if App.platform not in ('android', 'ios'):
        raise ValueError('请通过 --app-platform 或 app_platform 配置 android / ios')
    if not App.did:
        raise ValueError('请通过 --app-device 或 app_device 配置设备标识')

    if App.platform == 'android':
        if App.sonic_host:
            from .core.android.remote_driver import RemoteDriver

            return RemoteDriver(
                serial=App.did, package=App.pkg, sonic_host=App.sonic_host,
                sonic_user=App.sonic_user, sonic_pwd=App.sonic_pwd,
            )
        from .core.android.driver import Driver

        return Driver(serial=App.did, package=App.pkg)

    if App.sonic_host:
        from .core.ios.remote_driver import RemoteDriver

        return RemoteDriver(
            udid=App.did, bundle_id=App.pkg, sib_path=App.sib_path,
            sonic_host=App.sonic_host, sonic_user=App.sonic_user, sonic_pwd=App.sonic_pwd,
        )
    from .core.ios.driver import Driver
    from .core.ios.local_wda import LocalWdaInit

    LocalWdaInit(App.did).kill_wda_server()
    driver = Driver(udid=App.did, bundle_id=App.pkg)
    try:
        if not driver.ensure_alive():
            raise RuntimeError('iOS WDA 连接不可用')
    except BaseException:
        driver.close()
        raise
    return driver


def release_driver(driver):
    try:
        stop_record = getattr(driver, 'stop_record', None)
        if stop_record is not None:
            stop_record()
    finally:
        close = getattr(driver, 'close', None)
        if close is not None:
            close()
