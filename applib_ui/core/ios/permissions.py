"""处理首次启动时出现的 iOS 系统权限弹窗及 Skip 引导按钮。"""

import time
import xml.etree.ElementTree as ET

from applib_ui.utils.log import logger


ALLOW_BUTTONS = (
    'Allow While Using App', '使用App时允许', '使用 App 时允许',
    'Allow Full Access', 'Allow Access to All Photos', '允许完全访问', '允许访问所有照片',
    '无线局域网与蜂窝网络', 'WLAN & Cellular', 'Wi-Fi & Cellular',
    'Allow', '允许', 'OK', '好',
)


def grant_launch_permissions(client):
    """等待权限弹窗，连续 15 秒无弹窗或总计 60 秒后结束。"""
    deadline = time.monotonic() + 60
    idle_deadline = time.monotonic() + 15
    skipped_intro = False
    while time.monotonic() < min(deadline, idle_deadline):
        if client.alert.exists:
            source = ET.fromstring(client.source())
            if source.get('bundleId') != 'com.apple.springboard':
                logger.info('首次启动授权结束：当前弹窗不是 iOS 系统弹窗')
                return
            buttons = client.alert.buttons()
            button = next((name for name in ALLOW_BUTTONS if name in buttons), None)
            if button is None:
                logger.info(f'首次启动授权结束：未识别的系统弹窗按钮 {buttons}')
                return
            logger.info(f'iOS 首次启动授权: {button}')
            client.alert.click(button)
            idle_deadline = time.monotonic() + 15
        elif not skipped_intro and client(
            name='Skip', className='Button', visible=True,
        ).click_exists():
            logger.info('iOS 首次启动：点击 Skip 跳过引导')
            skipped_intro = True
            idle_deadline = time.monotonic() + 15
        time.sleep(0.5)
