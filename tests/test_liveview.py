import json
import urllib.request
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from applib_ui.running import liveview as lv


@pytest.fixture
def view(monkeypatch):
    frames = Mock()
    frames.current.return_value = b'jpeg'
    monkeypatch.setattr(lv, '_AndroidFrames', Mock(return_value=frames))
    view = lv.LiveView('android', 'serial', open_browser=False)
    view.attach_logs()
    yield view
    view.stop()


def test_local_server_exports_report_and_serves_media(view, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    view.start()
    (tmp_path / 'shots').mkdir()
    (tmp_path / 'shots/screen.png').write_bytes(b'fake-png')
    with urllib.request.urlopen(view.url + '/state') as r:
        assert json.load(r)['device'] == 'serial'
    with urllib.request.urlopen(view.url + '/files') as r:
        assert json.load(r)['count'] == 1
    with urllib.request.urlopen(view.url + '/media?path=shots/screen.png') as r:
        assert r.read() == b'fake-png'
    lv.case_start('case <one>')
    lv.logger.info('test log <escaped>')
    lv.case_end('passed', 0.2)
    view.finish()
    with urllib.request.urlopen(view.url + '/lastframe') as r:
        assert r.read() == b'jpeg'
    with urllib.request.urlopen(view.url + '/export') as r:
        body = r.read()
        assert b'case &lt;one&gt;' in body
        assert b'test log &lt;escaped&gt;' in body
        assert b'ZmFrZS1wbmc=' in body


def test_media_cannot_escape_through_symlink(view, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'shots').mkdir()
    (tmp_path / 'outside.png').write_bytes(b'private')
    (tmp_path / 'shots/link.png').symlink_to(tmp_path / 'outside.png')
    assert view.resolve_media('shots/link.png') is None
    assert view.resolve_media('shots/../outside.png') is None
    assert view.scan_media() == []


def test_case_reports_include_teardown_failures_and_setup_skips(view):
    plugin = lv._CasePlugin()
    item = SimpleNamespace(name='test_one', nodeid='test.py::test_one')
    plugin.pytest_runtest_setup(item)
    for when, failed in [('setup', False), ('call', False), ('teardown', True)]:
        plugin.pytest_runtest_logreport(SimpleNamespace(when=when, failed=failed, skipped=False, duration=0.1))
    assert lv._CASES[1]['state'] == 'error'
    plugin.pytest_runtest_setup(item)
    plugin.pytest_runtest_logreport(SimpleNamespace(when='setup', failed=False, skipped=True, duration=0.1))
    plugin.pytest_runtest_logreport(SimpleNamespace(when='teardown', failed=False, skipped=False, duration=0.1))
    assert lv._CASES[2]['state'] == 'skipped'


def test_stop_waits_for_teardown(view, monkeypatch):
    monkeypatch.setattr(view, '_force_stop_later', lambda: None)
    assert not view.request_stop()
    view.arm()
    assert view.request_stop()
    assert not view.request_stop()
    item = SimpleNamespace(session=SimpleNamespace(shouldstop=False))
    view.stop_plugin.pytest_runtest_teardown(item, None)
    assert item.session.shouldstop


def test_pytest_liveview_exports_and_closes_without_device(pytester, monkeypatch):
    monkeypatch.setattr(lv, '_AndroidFrames', Mock(return_value=Mock()))
    pytester.makepyfile('def test_ok(): pass')
    result = pytester.runpytest('--app-platform', 'android', '--app-device', 'fake', '--app-liveview', 'serve')
    result.assert_outcomes(passed=1)
    assert list(pytester.path.glob('applib-ui-*.html'))
    assert lv._CASES[1]['state'] == 'passed'
    assert lv._CURRENT_CASE == 0


def test_collect_only_does_not_start_liveview(pytester, monkeypatch):
    factory = Mock(side_effect=AssertionError('must not connect'))
    monkeypatch.setattr(lv, 'LiveView', factory)
    pytester.makepyfile('def test_ok(): pass')
    result = pytester.runpytest('--collect-only', '--app-liveview', 'serve')
    assert result.ret == 0
    factory.assert_not_called()
