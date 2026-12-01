from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from applib_ui.element import Elem
from applib_ui.running.conf import App


def test_ios_element_can_disappear_during_visibility_check(monkeypatch):
    monkeypatch.setattr(App, 'platform', 'ios')
    elem = Elem('button', ios=('name', 'button'))
    selector = Mock()
    selector.wait.return_value = True
    selector.get.side_effect = [None, SimpleNamespace(visible=True)]
    elem._driver = SimpleNamespace(d=Mock(return_value=selector))
    elem.pop_check = Mock()
    assert elem.find(timeout=0.1) is selector
    elem.pop_check.assert_called_once()
    selector.get.assert_called_with(timeout=0.1, raise_error=False)


def test_popup_only_clicks_first_match_and_stops_if_it_remains(monkeypatch):
    monkeypatch.setattr(App, 'platform', 'android')
    monkeypatch.setattr(App, 'pop_list', [('first', 'text', 'one'), ('second', 'text', 'two')])
    first, second = Mock(), Mock()
    first.wait.return_value = second.wait.return_value = True
    first.click_exists.return_value = True
    elem = Elem('target', android=('text', 'target'))
    elem._driver = SimpleNamespace(d=lambda **kw: first if kw['text'] == 'one' else second)
    monkeypatch.setattr(elem, '_wait_gone', lambda e: False)
    elem.pop_check()
    first.click_exists.assert_called_once()
    second.click_exists.assert_not_called()


def test_popup_rejects_image_locator(monkeypatch):
    monkeypatch.setattr(App, 'platform', 'android')
    elem = Elem('target', android=('text', 'target'))
    with pytest.raises(KeyError, match='不支持'):
        elem._match(('popup', 'image', 'close.png'))


def test_click_relocates_after_element_becomes_stale(monkeypatch):
    monkeypatch.setattr(App, 'platform', 'android')
    elem = Elem('target', android=('text', 'target'))
    stale, current = Mock(), Mock()
    stale.click.side_effect = RuntimeError('stale')
    elem.find = Mock(side_effect=[stale, current])
    elem.click(timeout=1)
    current.click.assert_called_once()
    assert elem.find.call_count == 2
