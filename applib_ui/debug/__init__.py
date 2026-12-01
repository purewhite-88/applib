"""设备调试台：applib-ui debug 或 python -m applib_ui.debug。"""


def register(group):
    """将 debug 子命令注册到 CLI。"""
    from .cli import debug as cmd
    if cmd.name not in getattr(group, "commands", {}):
        group.add_command(cmd)
    return group


def serve(port: int = 0, open_browser: bool = True) -> str:
    from .server import serve as _serve
    return _serve(port=port, open_browser=open_browser)


__all__ = ["register", "serve"]
