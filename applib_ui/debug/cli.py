"""``applib-ui debug`` 子命令"""
import os

import click


@click.command("debug", help="打开设备调试台：页面里选设备，实时截图 + 元素拾取 + 生成 Elem")
def debug():
    from .server import serve
    # APPLIB_UI_DEBUG_OPEN=0 只起服务、不弹浏览器（远程机器 / CI 用得上）
    serve(open_browser=os.environ.get("APPLIB_UI_DEBUG_OPEN", "1") != "0")


if __name__ == "__main__":
    debug()
