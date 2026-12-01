from unittest.mock import Mock

from click.testing import CliRunner

from applib_ui.cli import main
from applib_ui.debug import tree


def test_debug_cli_uses_browser_preference(monkeypatch):
    from applib_ui.debug import server
    serve = Mock()
    monkeypatch.setattr(server, 'serve', serve)
    monkeypatch.setenv('APPLIB_UI_DEBUG_OPEN', '0')
    result = CliRunner().invoke(main, ['debug'])
    assert result.exit_code == 0
    serve.assert_called_once_with(open_browser=False)


def test_android_tree_picks_unique_locator_and_generates_current_api():
    xml = '''<hierarchy><node class="android.widget.FrameLayout" bounds="[0,0][100,200]">
    <node class="android.widget.Button" text="Go" resource-id="app:id/go" bounds="[10,20][90,60]"/>
    </node></hierarchy>'''
    nodes = tree.parse_android(xml)
    index = tree.hit_test(nodes, 20, 30)
    result = tree.locate(nodes, index['i'], 'android')
    assert "android=('resourceId', 'app:id/go')" in result['snippet']
    assert 'adr=' not in result['snippet']
    compile(result['snippet'], '<snippet>', 'eval')
