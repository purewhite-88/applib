from unittest.mock import Mock

import pytest

from applib_ui import TestCase as AppTestCase
from applib_ui.running.conf import App


@pytest.mark.parametrize('platform', ['android', 'ios'])
@pytest.mark.parametrize('swipes', [0, 3, 5])
def test_select_region_clicks_when_found(monkeypatch, platform, swipes):
    monkeypatch.setattr(App, 'platform', platform)
    monkeypatch.setattr('applib_ui.case.time.sleep', Mock())
    case = AppTestCase()
    case.dr = Mock()
    region = Mock()
    confirm = Mock()
    case.dr.d.side_effect = lambda **locator: (
        confirm if locator.get('name', locator.get('text')) == 'OK' else region
    )
    region.click_exists.side_effect = [False] * swipes + [True]
    case.select_region()
    locator = ({'name': 'United States', 'className': 'StaticText', 'visible': True}
               if platform == 'ios' else {'text': 'United States'})
    assert case.dr.d.call_count == swipes + 2
    assert case.dr.d.call_args_list[-2].kwargs == locator
    case.dr.d.assert_called_with(**(
        {'name': 'OK', 'className': 'Button', 'visible': True}
        if platform == 'ios' else {'text': 'OK'}
    ))
    confirm.click.assert_called_once_with(timeout=5)
    assert case.dr.d.swipe.call_count == swipes
    if swipes:
        case.dr.d.swipe.assert_called_with(0.5, 0.7, 0.5, 0.5, duration=0.5)


@pytest.mark.parametrize('platform', ['android', 'ios'])
def test_select_region_stops_after_five_swipes(monkeypatch, platform):
    monkeypatch.setattr(App, 'platform', platform)
    monkeypatch.setattr('applib_ui.case.time.sleep', Mock())
    case = AppTestCase()
    case.dr = Mock()
    case.dr.d.return_value.click_exists.return_value = False
    with pytest.raises(LookupError, match='United States'):
        case.select_region()
    assert case.dr.d.swipe.call_count == 5
    assert case.dr.d.return_value.click_exists.call_count == 6
