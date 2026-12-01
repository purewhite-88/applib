# applib-ui

基于 pytest 的 Android / iOS 自动化测试库，提供设备驱动、页面对象、双平台元素定位、截图、录屏和 Allure 报告支持。Python 要求为 3.10 及以上。

## 安装

在业务测试项目的虚拟环境中安装对应平台的依赖：

```bash
python -m pip install 'applib-ui[android]'
# iOS
python -m pip install 'applib-ui[ios]'
# 双平台、图像识别及 OCR
python -m pip install 'applib-ui[android,ios,image,ocr]'
```

基础包安装命令为 `python -m pip install applib-ui`，Python 导入名为 `applib_ui`。

如需从源码开发安装：

```bash
python -m pip install -e '/path/to/applib-ui[android]'
# iOS
python -m pip install -e '/path/to/applib-ui[ios]'
# 双平台、图像识别及 OCR
python -m pip install -e '/path/to/applib-ui[android,ios,image,ocr]'
```

仅安装基础包 `python -m pip install -e /path/to/applib-ui` 即可使用 pytest 插件与通用工具。设备驱动和识别库按实际使用的功能安装。

Android 需要可用的 adb 及已授权设备，录屏使用设备自带的 `screenrecord`，不再依赖 scrcpy；iOS 需要 macOS、已签名且可运行的 WDA，以及现有 WDA 启动流程所需的 tidevice / go-ios 工具。iOS 录屏还需要 ffmpeg。

## 使用 pytest

安装后插件自动加载，无需在业务项目中编写 `pytest_plugins`。插件通过标准的 [pytest 插件入口](https://docs.pytest.org/en/stable/how-to/writing_plugins.html#making-your-plugin-installable-by-others)注册。

```python
# tests/test_app.py

def test_launch(app_driver):
    app_driver.start_app()
```

首次启动时可传入 `first_launch=True`，自动处理权限授权及引导跳过：

```python
app_driver.start_app(first_launch=True)
# TestCase 中也可使用
self.start_app(first_launch=True)
```

本地和 Sonic 远程驱动均支持。Android 在启动前通过 ADB 授予应用声明且尚未授予的运行时权限，
启动后等待最多 30 秒确认应用进入前台，再等待最多 15 秒点击 `Skip` 或“跳过”。
这不包括悬浮窗、无障碍等特殊权限。
iOS 定位优先选择“使用 App 时允许”，其他已识别的权限选择允许。
启动期间出现的可见 `Skip` 按钮会自动点击一次以跳过引导，随后继续处理权限弹窗。
连续 15 秒无权限弹窗或处理总计 60 秒后结束；应用内弹窗和未识别的系统弹窗保留待处理。
iOS 只处理启动期间实际弹出的权限，不会主动触发相机、相册等功能，也不会重置已拒绝的权限。

进入 Region 页面后，双端测试用例均可调用 `self.select_region()` 选择 `United States`。
方法先检查当前屏幕，未找到则向下滚动，最多滚动 5 次；仍未找到时抛出 `LookupError`。
选中后等待并点击地区变更确认框的 `OK`，等待超时会抛出元素查找异常。

```bash
pytest tests/test_app.py --app-platform android --app-device SERIAL --app-package com.example.app
pytest tests/test_app.py --app-platform ios --app-device UDID --app-package com.example.app
# 筛选、参数化和报告使用 pytest 自身的参数
pytest tests -k launch --app-platform android --app-device SERIAL --alluredir report
# 仅收集，不连接设备
pytest tests --collect-only --app-platform android
```

`app_driver` 是函数级 fixture，每条用例建立一个设备驱动，用例结束后停止未结束的录屏并释放连接。普通测试无需配置设备。`app_config` fixture 返回当前的 `App` 配置。

也可以在业务项目的 `pytest.ini` 中设置默认参数：

```ini
[pytest]
app_platform = android
app_device = SERIAL
app_package = com.example.app
```

三个命令行参数分别覆盖对应的 INI 配置。平台配置在用例收集前生效，供页面元素选择对应定位方式。会话结束后恢复运行前的配置，同一进程连续运行不会留下本次参数。一次 pytest 会话对应一个平台和一台设备；多设备请分别启动进程。

如果主动设置了 `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`，需要显式加 `-p applib_ui.pytest_plugin`；使用报告参数时还需加载 Allure 插件。

## 页面对象与测试类

```python
from applib_ui import Elem, Page, TestCase


class HomePage(Page):
    login = Elem(
        '登录',
        android=('text', '登录'),
        ios=('name', '登录'),
    )


class TestLogin(TestCase):
    def start(self):
        self.start_app()

    def test_login(self):
        HomePage(self.dr).login.click()
```

保留 `start_class` / `end_class`、`start` / `end` 扩展钩子，异常会交由 pytest 报告。驱动释放由 fixture 负责，`start` / `end` 失败时仍执行清理。新用例可以直接使用普通测试函数和 fixture，无需继承基类。

测试类中使用 `self.install_app(...)`，自动使用当前用例已经连接的设备，无需再次传入设备标识：

```python
from applib_ui import TestCase


class TestInstall(TestCase):
    def test_install(self):
        self.install_app('/path/to/app.apk')  # iOS 用例传入 .ipa
```

Android 安装期间会按文字完全匹配并点击“安装”“继续安装”“允许本次安装”“Install”，无需配置安装器包名。支持自定义文字列表和安装超时（默认 180 秒）：

```python
self.install_app(
    '/path/to/app.apk',
    confirm_texts=['安装', '继续安装', '确认安装'],
    timeout=120,
)
# 空列表关闭自动确认
self.install_app('/path/to/app.apk', confirm_texts=[])
```

确认仅在安装命令执行期间检查，安装结束、失败或超时后停止。成功以安装命令退出码和 `Success` 结果判断。超时会终止电脑上的安装命令，设备上的安装界面可能仍需手动处理。Android 主机需提供可执行的 `adb`；这些选项不用于 iOS 测试驱动。

也可直接导入独立函数，无需测试类、pytest 会话或预先创建驱动：

```python
from applib_ui import install_app

install_app('/path/to/app.apk', did='ANDROID_SERIAL')
install_app('/path/to/app.ipa', did='IOS_UDID')
# 仅连接一台对应平台设备时，可省略 did
install_app('/path/to/app.apk')
# Android 独立函数也支持自定义确认文字
install_app('/path/to/app.apk', did='ANDROID_SERIAL', confirm_texts=['安装', '继续安装'])
```

根据 `.apk` / `.ipa` 后缀自动选择平台，支持字符串和 `pathlib.Path` 本地文件路径。`did` 直接指定 Android serial 或 iOS UDID，不读取 pytest 的设备配置；省略时由底层工具选择设备，多设备请显式指定。安装不会自动卸载已有应用，失败时抛出异常。iOS IPA 需要有效签名及设备安装权限，安装流程不启动 WDA。测试中已有驱动时仍可调用 `app_driver.install_app(...)`；后续启动应用所需的包名仍通过 `--app-package` 配置。

平台专用接口分别从 `applib_ui.core.android`、`applib_ui.core.ios` 导入。专用 `TestCase` 要求配置匹配的平台，并会在每条用例开始前解锁设备。Sonic 远程连接可通过业务 `conftest.py` 设置 `App.sonic_host`、`App.sonic_user`、`App.sonic_pwd`；iOS 远程连接还需要设置 `App.sib_path`。

## 其他入口

```bash
applib-ui --version
applib-ui run tests --app-platform android --app-device SERIAL --app-package com.example.app
applib-ui start-wda -u UDID
applib-ui stop-wda -u UDID
applib-ui restart-wda -u UDID
```

`applib-ui run` 透传 pytest 参数并返回 pytest 退出码。程序调用方式：

```python
from applib_ui import main

exit_code = main(
    case_path='tests',
    report_path='report',  # 传 None 关闭此入口默认添加的 Allure 输出
    did='SERIAL',
    pkg='com.example.app',
    platform='android',
    pytest_args=['-k', 'login'],
)
raise SystemExit(exit_code)
```

## 设备调试台

```bash
applib-ui debug
# 不自动打开浏览器
APPLIB_UI_DEBUG_OPEN=0 applib-ui debug
# 等效入口
python -m applib_ui.debug
```

调试台只监听本机 `127.0.0.1`，在网页中选择 Android / iOS 设备。iOS 自动启动隧道、WDA 和端口转发。
支持截图拾取元素、查看控件树、点击、滑动和复制 `Elem(...)` 代码。生成的代码使用 `android=` / `ios=`，
未拾取的平台以 XPath TODO 占位，需要自行补齐。刷新会同时更新截图和控件树。
仅支持控件树定位，不生成 OCR / 图像定位；连接调试台时请勿同时在该设备运行用例。

## 实时看板与 HTML 报告

程序入口和 pytest 均可开启看板，默认关闭：

```python
from applib_ui import main

main('tests', did='SERIAL', pkg='com.example.app', platform='android', liveview=True)
# liveview='serve'：仅启动本地服务，不打开浏览器，结束后立即退出，适用于 CI
```

```bash
pytest tests --app-platform android --app-device SERIAL --app-liveview on
applib-ui run tests --app-platform android --app-device SERIAL --app-liveview serve
```

看板展示设备画面、按用例分组的日志、结果与耗时，并提供截图/录像查看、报告导出和停止测试。
停止会先等待当前用例清理，8 秒未结束则发送中断信号。看板不影响 pytest 的退出码。
`--collect-only` 不启动看板或连接设备。

开启看板后，运行结束自动在当前目录生成 `applib-ui-<设备>-<时间>.html`。
截图和录像从 `shots/`、`videos/` 收集，单个文件不超过 200 MiB 时内嵌到报告；
超出上限的文件以本地链接引用，分享报告时需同时提供对应文件。
交互模式结束后默认保留看板 300 秒，可以继续查看产物，或点击“关闭看板”退出。
`APPLIB_UI_LIVEVIEW_KEEP` 可调整保留秒数，`0` 表示等待手动关闭。

Android 录屏先写入设备 `/sdcard`，停止后通过 ADB 拉回并删除设备端文件。
长时间录屏依赖设备对 `screenrecord --time-limit 0` 的支持，需在目标设备验证。
双端本地与远程驱动及测试基类提供 `swipe_up(duration=0.5)` 快捷上滑方法。

## 配置与目录

- `applib_ui/core/android/`：Android 本地 / 远程驱动、元素及录屏。
- `applib_ui/core/ios/`：iOS 驱动、WDA、元素及录屏。
- `applib_ui/core/img/`、`applib_ui/core/ocr/`：图像及 OCR。
- `applib_ui/debug/`：网页设备调试台、控件树和定位代码生成。
- `applib_ui/running/liveview.py`：实时看板及 HTML 报告。
- `applib_ui/pytest_plugin.py`：pytest 参数、配置和 fixture。
- `applib_ui/running/`：程序入口及默认 YAML 配置。
- `applib_ui/utils/`：通用工具。

发布名和命令为 `applib-ui`，Python 导入名为 `applib_ui`，Android 目录和元素关键字统一为 `android`。升级业务用例时需同步修改导入和元素定义，不提供旧名称别名。

运行环境变量统一使用 `APPLIB_UI_` 前缀：`APPLIB_UI_WDA_TIMEOUT`、`APPLIB_UI_TUNNEL_PORT_BASE`、`APPLIB_UI_OCR_LANG`、`APPLIB_UI_OCR_FALLBACK_LANG`。iOS 端口注册、配对文件和日志使用 `~/.applib-ui/` 目录。

`order()`、`depend()` 仍分别依赖额外安装的 pytest-ordering、pytest-dependency；基础包不会自动安装这两个插件。数据参数化可直接用 `pytest.mark.parametrize` 或 `data()`。

## 开发验证

```bash
python -m pip install -e .
python -m pytest
```

仓库测试使用模拟驱动验证 pytest 接入、异常清理和退出码，不会连接设备。Android / iOS 真机行为需在具备上述设备环境的业务项目中验证。

本仓库未额外声明许可证。
