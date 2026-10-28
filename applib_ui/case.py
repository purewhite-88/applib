import time

import pytest

from .running.conf import App
from .utils.log import logger


class TestCase:
    """pytest 测试基类；也可以直接在测试函数中使用 app_driver fixture。"""

    dr = None

    def start_class(self):
        pass

    def end_class(self):
        pass

    @classmethod
    def setup_class(cls):
        cls().start_class()

    @classmethod
    def teardown_class(cls):
        cls().end_class()

    def start(self):
        pass

    def end(self):
        pass

    @pytest.fixture(autouse=True)
    def _app_lifecycle(self, app_driver):
        self.dr = app_driver
        try:
            if getattr(self, '_platform', None) is not None:
                self.dr.unlock()
            self.start()
            yield
        finally:
            self.end()

    @staticmethod
    def sleep(n: float):
        logger.info(f"暂停: {n}s")
        time.sleep(n)

    def shot(self, name: str, delay=0):
        if delay:
            self.sleep(delay)
        return self.dr.shot(name)

    def start_record(self, video_name='record'):
        """开始录屏"""
        return self.dr.start_record(video_name)

    def stop_record(self):
        """结束录屏并上传 allure"""
        return self.dr.stop_record()

    def install_app(self, app_path, **kwargs):
        """将 APK / IPA 安装到当前用例的设备，无需重复传入设备标识。"""
        return self.dr.install_app(app_path, **kwargs)

    def start_app(self, force=True, activity=None, use_monkey=False, *, first_launch=False):
        if first_launch and App.platform != 'ios':
            raise NotImplementedError('first_launch 自动授权目前仅支持 iOS')
        if force:
            self.stop_app()
        if App.platform == 'ios':
            if first_launch:
                self.dr.start_app(first_launch=True)
            else:
                self.dr.start_app()
        elif activity is not None:
            self.dr.start_app(activity=activity)
        elif use_monkey:
            self.dr.start_app(use_monkey=True)
        else:
            self.dr.start_app()

    def stop_app(self):
        self.dr.stop_app()

    def select_region(self):
        """在 Region 页面选择 United States，最多向下滚动 5 次。"""
        for attempt in range(6):
            if App.platform == 'ios':
                region = self.dr.d(name='United States', className='StaticText', visible=True)
            else:
                region = self.dr.d(text='United States')
            if region.click_exists(timeout=1):
                if App.platform == 'ios':
                    self.dr.d(name='OK', className='Button', visible=True).click(timeout=5)
                else:
                    self.dr.d(text='OK').click(timeout=5)
                logger.info('已选择并确认 Region: United States')
                return
            if attempt < 5:
                self.dr.d.swipe(0.5, 0.7, 0.5, 0.5, duration=0.5)
                time.sleep(0.5)
        raise LookupError('向下滚动 5 次后仍未找到 Region: United States')

    def back(self):
        self.dr.back()
