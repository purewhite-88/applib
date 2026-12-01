from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from applib_ui.core.android import recorder


@pytest.fixture
def recording(monkeypatch):
    monkeypatch.setattr(recorder.time, 'sleep', lambda _: None)
    monkeypatch.setattr(recorder.shutil, 'which', lambda _: '/tools/adb')
    r = recorder.AdbRecorder('serial')
    r._shell = Mock(return_value=SimpleNamespace(stdout=''))
    r._popen = Mock(return_value=Mock())
    r._popen.return_value.poll.return_value = None
    return r


def test_start_uses_device_recording_numeric_bitrate_and_unique_path(recording, tmp_path):
    recording._remote_size = Mock(return_value=42)
    assert recording.start(str(tmp_path / 'file with spaces.mp4'))
    cmd = recording._popen.call_args.args[0]
    assert cmd[:4] == ['adb', '-s', 'serial', 'shell']
    assert '--bit-rate 4000000' in cmd[4]
    assert '--time-limit 0' in cmd[4]
    assert recording.remote.startswith('/sdcard/applib-ui-')


def test_stop_only_targets_its_own_device_process(recording):
    recording.remote = '/sdcard/own.mp4'
    def shell(cmd):
        return SimpleNamespace(stdout={
            'pidof screenrecord': '123 456',
            'cat /proc/123/cmdline': 'screenrecord\x00/sdcard/other.mp4\x00',
            'cat /proc/456/cmdline': 'screenrecord\x00/sdcard/own.mp4\x00',
        }.get(cmd, ''))
    recording._shell.side_effect = shell
    recording._stop_device()
    assert ('kill -2 456',) in [c.args for c in recording._shell.call_args_list]
    assert ('kill -2 123',) not in [c.args for c in recording._shell.call_args_list]


def test_stop_pulls_attaches_and_is_idempotent(recording, tmp_path, monkeypatch):
    path = tmp_path / 'video.mp4'
    recording.file_path = str(path)
    recording.remote = '/sdcard/own.mp4'
    recording._stop_device = Mock()
    def pull():
        path.write_bytes(b'video')
        return True
    recording._pull = pull
    attach = Mock()
    monkeypatch.setattr(recorder.allure.attach, 'file', attach)
    assert recording.stop() == str(path)
    assert recording.stop() is None
    attach.assert_called_once()
    recording._shell.assert_called_once_with('rm -f /sdcard/own.mp4')
    assert recording.remote is None


def test_pull_failure_still_cleans_remote_file_and_log(recording):
    recording.remote = '/sdcard/own.mp4'
    recording._stop_device = Mock()
    recording._pull = Mock(side_effect=RuntimeError('disconnected'))
    recording._log_file = Mock()
    log = recording._log_file
    with pytest.raises(RuntimeError, match='disconnected'):
        recording.stop()
    recording._shell.assert_called_once_with('rm -f /sdcard/own.mp4')
    log.close.assert_called_once()
    assert recording.remote is None


def test_start_failure_releases_log_and_remote_file(recording, tmp_path):
    recording._remote_size = Mock(return_value=0)
    recording._popen.return_value.poll.return_value = 1
    recording._stop_device = Mock()
    assert not recording.start(str(tmp_path / 'bad.mp4'))
    assert recording._popen.call_count == 2
    assert recording.remote is None
    assert recording.proc is None
