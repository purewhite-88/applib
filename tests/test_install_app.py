import importlib
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from applib_ui import install_app
from applib_ui import device
from applib_ui import TestCase as AppTestCase


@pytest.mark.parametrize('suffix', ['apk', 'ipa'])
def test_case_install_app_uses_current_driver(suffix):
    case = AppTestCase()
    case.dr = Mock()
    path = Path(f'app build.{suffix}')
    assert case.install_app(path) is case.dr.install_app.return_value
    case.dr.install_app.assert_called_once_with(path)


def test_case_install_app_propagates_failure():
    case = AppTestCase()
    case.dr = Mock()
    case.dr.install_app.side_effect = RuntimeError('installation failed')
    with pytest.raises(RuntimeError, match='installation failed'):
        case.install_app('app.apk')


@pytest.mark.parametrize('did', [None, 'serial'])
def test_standalone_android_install(monkeypatch, tmp_path, did):
    import sys
    from types import SimpleNamespace

    connect = Mock()
    monkeypatch.setitem(sys.modules, 'uiautomator2', SimpleNamespace(connect=connect))
    installer = Mock()
    monkeypatch.setattr('applib_ui.core.android.install.install_apk', installer)
    path = tmp_path / 'app build.apk'
    path.touch()
    assert install_app(path, did=did) is installer.return_value
    connect.assert_called_once_with(did)
    installer.assert_called_once_with(connect.return_value, path, confirm_texts=None, timeout=180)


@pytest.mark.parametrize('did', [None, 'udid'])
@pytest.mark.parametrize('fails', [False, True])
def test_standalone_ios_install(monkeypatch, tmp_path, did, fails):
    path = tmp_path / 'app build.ipa'
    path.touch()
    run = Mock()
    monkeypatch.setattr(device.subprocess, 'run', run)
    command = ['tidevice'] + (['-u', did] if did is not None else []) + ['install', str(path)]
    if fails:
        run.side_effect = subprocess.CalledProcessError(1, command)
        with pytest.raises(subprocess.CalledProcessError):
            install_app(path, did=did)
    else:
        install_app(path, did=did)
    run.assert_called_once_with(command, check=True, timeout=180)


@pytest.mark.parametrize('filename, error', [
    ('missing.apk', FileNotFoundError),
    ('missing.ipa', FileNotFoundError),
    ('app.zip', ValueError),
])
def test_standalone_rejects_invalid_file(tmp_path, filename, error):
    with pytest.raises(error):
        install_app(tmp_path / filename)


@pytest.mark.parametrize('module_name', [
    'applib_ui.core.android.driver',
    'applib_ui.core.android.remote_driver',
])
@pytest.mark.parametrize('fails', [False, True])
def test_android_install_once_without_package_or_uninstall(monkeypatch, module_name, fails):
    pytest.importorskip('uiautomator2')
    module = importlib.import_module(module_name)
    cls = module.RemoteDriver if module_name.endswith('remote_driver') else module.Driver
    driver = cls.__new__(cls)
    driver.d = Mock()
    driver.package = None
    path = Path('app build.apk')
    installer = Mock()
    monkeypatch.setattr(module, 'install_apk', installer)
    if fails:
        installer.side_effect = RuntimeError('installation failed')
        with pytest.raises(RuntimeError, match='installation failed'):
            driver.install_app(path)
    else:
        driver.install_app(path)
    installer.assert_called_once_with(driver.d, path, confirm_texts=None, timeout=180)
    driver.d.app_uninstall.assert_not_called()


@pytest.mark.parametrize('remote', [False, True])
@pytest.mark.parametrize('fails', [False, True])
def test_ios_install_handles_spaces_and_reports_failure(monkeypatch, remote, fails):
    pytest.importorskip('wda')
    module = importlib.import_module(
        'applib_ui.core.ios.remote_driver' if remote else 'applib_ui.core.ios.driver'
    )
    cls = module.RemoteDriver if remote else module.Driver
    driver = cls.__new__(cls)
    driver.udid = 'test-udid'
    driver.bundle_id = None
    driver.sib_path = '/tools with spaces/sib'
    driver.uninstall_app = Mock()
    command = ([driver.sib_path, '-u', driver.udid, 'app', 'install', '-p'] if remote
               else ['tidevice', '-u', driver.udid, 'install']) + ['app build.ipa']
    run = Mock()
    monkeypatch.setattr(module.subprocess, 'run', run)
    if fails:
        run.side_effect = subprocess.CalledProcessError(1, command)
        with pytest.raises(subprocess.CalledProcessError):
            driver.install_app(Path('app build.ipa'), bundle_id='com.example.app')
        assert driver.bundle_id is None
    else:
        driver.install_app(Path('app build.ipa'), bundle_id='com.example.app')
        assert driver.bundle_id == 'com.example.app'
    run.assert_called_once_with(command, check=True)
    driver.uninstall_app.assert_not_called()


def test_case_passes_installation_options():
    case = AppTestCase()
    case.dr = Mock()
    case.install_app('app.apk', confirm_texts=['继续安装'], timeout=60)
    case.dr.install_app.assert_called_once_with('app.apk', confirm_texts=['继续安装'], timeout=60)


@pytest.fixture
def apk_installer(monkeypatch, tmp_path):
    import sys
    from applib_ui.core.android import install as android_install

    apk = tmp_path / 'app build.apk'
    apk.touch()
    processes = []
    commands = []
    popen = subprocess.Popen

    def launch(code):
        def start(command, **kwargs):
            commands.append(command)
            process = popen([sys.executable, '-c', code], **kwargs)
            processes.append(process)
            return process
        monkeypatch.setattr(android_install.subprocess, 'Popen', start)

    return android_install, apk, processes, commands, launch


def test_installation_confirms_text_while_installer_waits(apk_installer, tmp_path):
    installer, apk, processes, commands, launch = apk_installer
    marker = tmp_path / 'confirmed'
    launch('import time; from pathlib import Path; '
           f'p = Path({str(marker)!r})\n'
           'while not p.exists(): time.sleep(0.01)\n'
           'print("Success")')
    d = Mock()
    d.serial = 'target-device'
    seen = []

    def selector(**kwargs):
        seen.append(kwargs)
        element = Mock()
        def click(timeout):
            assert processes[0].poll() is None
            if kwargs['text'] == '继续安装':
                marker.touch()
                return True
            return False
        element.click_exists.side_effect = click
        return element

    d.side_effect = selector
    installer.install_apk(d, apk)
    assert marker.exists()
    assert {'text': '安装'} in seen and {'text': '继续安装'} in seen
    assert all(set(item) == {'text'} for item in seen)
    assert commands == [['adb', '-s', 'target-device', 'install', '-r', str(apk)]]
    assert processes[0].returncode == 0


def test_installation_without_popup_does_not_click(apk_installer):
    installer, apk, processes, commands, launch = apk_installer
    launch('print("Success")')
    d = Mock(serial='device')
    installer.install_apk(d, apk)
    d.assert_not_called()


@pytest.mark.parametrize('code', ['print("Failure [INSTALL_FAILED_ABORTED]"); exit(1)',
                                 'print("not installed")'])
def test_installation_checks_actual_result(apk_installer, code):
    installer, apk, processes, commands, launch = apk_installer
    launch(code)
    with pytest.raises(RuntimeError, match='安装失败'):
        installer.install_apk(Mock(serial='device'), apk)
    assert processes[0].poll() is not None


def test_timeout_kills_and_reaps_installer(apk_installer):
    installer, apk, processes, commands, launch = apk_installer
    launch('import time; time.sleep(30)')
    with pytest.raises(TimeoutError, match='安装超时'):
        installer.install_apk(Mock(serial='device'), apk, timeout=0.05)
    assert processes[0].poll() is not None


def test_selector_failure_kills_and_reaps_installer(apk_installer):
    installer, apk, processes, commands, launch = apk_installer
    launch('import time; time.sleep(30)')
    d = Mock(serial='device', side_effect=RuntimeError('UI disconnected'))
    with pytest.raises(RuntimeError, match='UI disconnected'):
        installer.install_apk(d, apk)
    assert processes[0].poll() is not None


def test_custom_texts_and_disable_confirmation(apk_installer):
    installer, apk, processes, commands, launch = apk_installer
    launch('import time; time.sleep(0.4); print("Success")')
    d = Mock(serial='device')
    installer.install_apk(d, apk, confirm_texts=[])
    d.assert_not_called()
    d.return_value.click_exists.return_value = False
    installer.install_apk(d, apk, confirm_texts=['确认安装'])
    assert d.call_args_list
    assert all(call.kwargs == {'text': '确认安装'} for call in d.call_args_list)


@pytest.mark.parametrize('texts', ['安装', [''], [None]])
def test_invalid_confirmation_configuration(apk_installer, texts):
    installer, apk, processes, commands, launch = apk_installer
    with pytest.raises(ValueError, match='confirm_texts'):
        installer.install_apk(Mock(), apk, confirm_texts=texts)
    assert processes == []


def test_apk_url_is_downloaded_and_temporary_file_removed(apk_installer, monkeypatch):
    from io import BytesIO

    installer, apk, processes, commands, launch = apk_installer
    download = Mock(return_value=BytesIO(b'apk contents'))
    monkeypatch.setattr(installer, 'urlopen', download)
    launch('print("Success")')
    installer.install_apk(Mock(serial='device'), 'https://example.org/app.apk')
    download.assert_called_once_with('https://example.org/app.apk', timeout=180)
    assert not Path(commands[0][-1]).exists()


def test_missing_apk_does_not_start_installer(apk_installer):
    installer, apk, processes, commands, launch = apk_installer
    apk.unlink()
    with pytest.raises(FileNotFoundError):
        installer.install_apk(Mock(), apk)
    assert processes == []
