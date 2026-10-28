import importlib
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from applib_ui import TestCase as AppTestCase
from applib_ui.core.ios import permissions
from applib_ui.running.conf import App


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=0)

    def sleep(seconds):
        clock.now += seconds

    monkeypatch.setattr(permissions, 'time', SimpleNamespace(
        monotonic=lambda: clock.now, sleep=sleep,
    ))
    return clock


def test_grants_consecutive_system_permissions(clock):
    prompts = [
        ['Allow Once', 'Allow While Using App', 'Don’t Allow'],
        ['Don’t Allow', 'Allow'],
        ['不允许', '允许'],
    ]
    alert = SimpleNamespace(exists=True, buttons=Mock(side_effect=lambda: prompts[0]))

    def click(button):
        prompts.pop(0)
        alert.exists = bool(prompts)

    alert.click = Mock(side_effect=click)
    client = Mock(alert=alert, source=Mock(
        return_value='<XCUIElementTypeApplication bundleId="com.apple.springboard"/>',
    ))
    client.return_value.click_exists.return_value = False
    permissions.grant_launch_permissions(client)
    assert [call.args[0] for call in alert.click.call_args_list] == [
        'Allow While Using App', 'Allow', '允许',
    ]


@pytest.mark.parametrize('bundle_id, buttons', [
    ('com.example.app', ['OK']),
    ('com.apple.springboard', ['Cancel', 'Delete']),
])
def test_does_not_accept_unrelated_alerts(clock, bundle_id, buttons):
    alert = SimpleNamespace(exists=True, buttons=Mock(return_value=buttons), click=Mock())
    client = SimpleNamespace(alert=alert, source=Mock(
        return_value=f'<XCUIElementTypeApplication bundleId="{bundle_id}"/>',
    ))
    permissions.grant_launch_permissions(client)
    alert.click.assert_not_called()


def test_no_alert_finishes_after_waiting(clock):
    client = Mock(alert=SimpleNamespace(exists=False))
    client.return_value.click_exists.return_value = False
    permissions.grant_launch_permissions(client)
    assert clock.now == 15
    client.source.assert_not_called()


def test_skip_is_clicked_once_and_following_permission_is_granted(clock):
    alert = SimpleNamespace(exists=False, buttons=Mock(return_value=['Allow']))

    def skip():
        alert.exists = True
        return True

    def allow(button):
        alert.exists = False

    alert.click = Mock(side_effect=allow)
    client = Mock(alert=alert, source=Mock(
        return_value='<XCUIElementTypeApplication bundleId="com.apple.springboard"/>',
    ))
    client.return_value.click_exists.side_effect = skip
    permissions.grant_launch_permissions(client)
    client.assert_called_once_with(name='Skip', className='Button', visible=True)
    client.return_value.click_exists.assert_called_once_with()
    alert.click.assert_called_once_with('Allow')


def test_repeated_alert_is_bounded(clock):
    alert = SimpleNamespace(exists=True, buttons=Mock(return_value=['Allow']), click=Mock())
    client = SimpleNamespace(alert=alert, source=Mock(
        return_value='<XCUIElementTypeApplication bundleId="com.apple.springboard"/>',
    ))
    permissions.grant_launch_permissions(client)
    assert clock.now == 60


@pytest.mark.parametrize('first_launch', [False, True])
def test_case_passes_first_launch_only_when_requested(monkeypatch, first_launch):
    monkeypatch.setattr(App, 'platform', 'ios')
    case = AppTestCase()
    case.dr = Mock()
    case.start_app(first_launch=first_launch)
    case.dr.stop_app.assert_called_once_with()
    case.dr.start_app.assert_called_once_with(**({'first_launch': True} if first_launch else {}))


def test_android_first_launch_is_explicitly_unsupported(monkeypatch):
    monkeypatch.setattr(App, 'platform', 'android')
    case = AppTestCase()
    case.dr = Mock()
    with pytest.raises(NotImplementedError, match='iOS'):
        case.start_app(first_launch=True)
    case.dr.stop_app.assert_not_called()


@pytest.mark.parametrize('module_name, class_name', [
    ('applib_ui.core.ios.driver', 'Driver'),
    ('applib_ui.core.ios.remote_driver', 'RemoteDriver'),
])
@pytest.mark.parametrize('first_launch', [False, True])
def test_drivers_grant_only_after_launch(monkeypatch, module_name, class_name, first_launch):
    pytest.importorskip('wda')
    module = importlib.import_module(module_name)
    driver = object.__new__(getattr(module, class_name))
    driver.bundle_id = 'com.example.app'
    driver.d = Mock()
    calls = Mock()
    calls.attach_mock(driver.d.app_start, 'launch')
    grant = Mock()
    calls.attach_mock(grant, 'grant')
    monkeypatch.setattr(module, 'grant_launch_permissions', grant)
    driver.start_app(first_launch=first_launch)
    assert [call[0] for call in calls.mock_calls] == (
        ['launch', 'grant'] if first_launch else ['launch']
    )
