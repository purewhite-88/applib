import time
import concurrent.futures
from .running.conf import App
from .utils.log import logger

# 弹窗检测走控件树，不支持截图类定位（这两个键透传给 d(**kwargs) 只会抛 TypeError）
_POP_UNSUPPORTED_KEYS = frozenset({"ocr", "image"})


class Elem(object):
    """
    IOS原生元素定义
    https://github.com/openatx/facebook-wda
    """

    def __init__(self,
                 title,
                 android=None,
                 ios=None
                 ):
        """
        @param tag: 元素名称，方便后续维护
        """
        self._driver = None
        self.tag = title
        if not self.tag:
            raise KeyError('title不能为空')
        self.loc_key = None
        self.loc_value = None
        if App.platform == 'ios':
            self.loc_key, self.loc_value = ios
        else:
            self.loc_key, self.loc_value = android


    def __get__(self, instance, owner):
        """po模式中element初始化不需要带driver的关键"""
        if instance is None:
            return None

        self._driver = instance.driver
        return self

    def _match(self, loc_elem):
        """
        判断弹窗是否存在（**只判断，不点击**）

        并发跑它就是为了这一步纯查询；点击统一由 pop_check 在主线程做，
        否则同一帧画面会让多个线程各自决定"这个存在"然后一起点下去
        @return: (描述, 元素句柄)；没匹配到返回 None
        """
        try:
            loc_title, loc_key, loc_value = loc_elem
        except Exception:
            raise KeyError('弹窗定位方式格式错误，应该是("元素描述", "key", "value")')
        # ocr / image 是截图识别，透传给 d(**kwargs) 只会抛一个难懂的 TypeError
        if loc_key in _POP_UNSUPPORTED_KEYS:
            raise KeyError(f"弹窗定位不支持 {loc_key!r}，只支持控件树定位"
                           f"（resourceId / label / text / className / xpath 等）")

        if loc_key == 'xpath':
            _element = self._driver.d.xpath(loc_value)
        else:
            _element = self._driver.d(**{loc_key: loc_value})

        try:
            if App.platform == 'ios':
                # 注意：wda 的 wait()/get() 返回的是 Element，而 Element 没有 click_exists / exists，
                # 所以这里必须返回 Selector 本身，否则 pop_check 的点击和"确认消失"会静默失效。
                # 用 exists 而不是 wait(0.1)：未命中时 get() 会 sleep(0.5)，exists 是纯查询。
                if _element.exists:
                    current = _element.get(timeout=0.1, raise_error=False)
                    # 与 find() 对齐：存在但不可见的元素不能点，否则可能点到上层覆盖物
                    if current is not None and current.visible:
                        return loc_title, _element
            elif _element.wait(timeout=0.1):
                return loc_title, _element
        except Exception as e:
            # 弹窗检测只是兜底：元素在两次请求之间消失、session 抖动都属于正常情况，
            # 不能让它从 executor.map 冒出去打断 find()
            logger.debug(f"弹窗 {loc_title} 查询异常，按未命中处理: {e}")
        return None

    @staticmethod
    def _wait_gone(element, timeout=2) -> bool:
        """
        点击之后确认元素真的消失了
        少这一步的话：定位器匹配到的是页面上的常驻元素（比如正文里的"关闭"两个字），
        点不掉、下一轮又命中，就会一直点下去
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if not element.exists:
                    return True
            except Exception:
                return True      # 查不到（控件树异常/页面已变）就当它消失了
            time.sleep(0.1)
        return False

    def pop_check(self, timeout=3):
        """
        弹窗兜底：并发"只查询"，命中后由当前线程点掉第一个，直到连续 timeout 轮都没命中

        两个硬上限（max_rounds / max_clicks）是必须的：命中时 flag 会被重置，
        只靠 flag 的话，一旦匹配到常驻元素就永远退不出这个循环
        """
        loc_list = App.pop_list
        # 弹窗设置为None时，不走后续检测逻辑
        if not loc_list:
            return

        logger.info(f"开始弹窗检测: {loc_list}")
        max_clicks = max(timeout, 1)
        max_rounds = max_clicks * 2
        flag, rounds, clicks = timeout, 0, 0

        while flag > 0 and rounds < max_rounds and clicks < max_clicks:
            rounds += 1
            logger.info(f"检测弹窗中: {loc_list}")
            # 并发只做查询（只读），结果顺序与 loc_list 一致，所以 hits[0] 就是优先级最高的那个
            with concurrent.futures.ThreadPoolExecutor() as executor:
                hits = [item for item in executor.map(self._match, loc_list) if item]

            if not hits:
                logger.info("未检测到弹窗或蒙层")
                flag -= 1
                time.sleep(1)
                continue

            loc_title, element = hits[0]
            if len(hits) > 1:
                # 只点第一个（按 pop_list 的顺序），其余只记录：同一屏连点一串很容易点错
                logger.warning(f"同时匹配到 {len(hits)} 个弹窗 {[h[0] for h in hits]}，"
                               f"只点第一个：{loc_title}")
            else:
                logger.info(f"检测到弹窗: {loc_title}")

            try:
                clicked = element.click_exists(timeout=0.1)
            except Exception as e:
                logger.warning(f"点击 {loc_title} 失败（可能已消失）: {e}")
                flag -= 1
                continue
            if not clicked:
                logger.warning(f"{loc_title} 在点击前已消失，跳过")
                flag -= 1
                continue

            clicks += 1
            if not self._wait_gone(element):
                logger.warning(f"点击 {loc_title} 后元素仍在，可能是页面上常驻的元素而不是弹窗，"
                               f"停止检测（已点击 {clicks} 次）")
                break

            flag = timeout
            time.sleep(0.2)

        logger.info(f"结束检测（轮数={rounds}, 点击={clicks}）")

    @staticmethod
    def _found(element, timeout=5) -> bool:
        """
        元素是否"找到"：存在，且（iOS）可见

        iOS 的 visible 必须走 get() 取到 Element 再判断，不能直接用 ` selector.visible`：
        Selector 的 __getattr__ 会调 get() 且用默认 timeout=10 + raise_error=True，
        元素不存在时先卡 10 秒、再抛 WDAElementNotFoundError —— find 的重试机制就废了。
        所以顺序必须是"先判存在，再判可见"。
        """
        if not element.wait(timeout=timeout):
            return False
        if App.platform != 'ios':
            return True
        try:
            current = element.get(timeout=0.1, raise_error=False)
            return bool(current is not None and current.visible)
        except Exception as e:
            # 查询期间元素消失 / session 抖动：按"没找到"处理，交给重试
            logger.debug(f"iOS 可见性判断异常，按不可见处理: {e}")
            return False

    def find(self, timeout=5, retry=True, error_screen=True):
        """
        针对元素定位失败的情况，抛出KError异常
        @param timeout:
        @param n: 重试次数
        ["允许", "同意"]
        @return:
        """
        if 'xpath' == self.loc_key:
            _element = self._driver.d.xpath(self.loc_value)
        else:
            _element = self._driver.d(**{self.loc_key:self.loc_value})


        if self._found(_element, timeout):
            logger.info(f"查找成功")
            return _element
        else:
            logger.info(f"查找失败")
            if retry:
                # 加入重试机制
                for i in range(3):
                    logger.info(f"第{i + 1}次重试")
                    # 进行蒙层及弹窗处理
                    self.pop_check()
                    if self._found(_element, timeout):
                        logger.info(f"第{i + 1}次重试成功")
                        return _element
                    else:
                        logger.info(f"第{i + 1}次重试失败")
                # 重试失败
                logger.info("3次重试失败")

        if error_screen:
            self._driver.shot(f"{self.tag}_查找失败")
        raise Exception(f"{self.tag}, 查找失败")



    def get_text(self, timeout=5):
        logger.info(f"获取{self.tag}的文本")
        return self.find(timeout=timeout).text

    def exists(self, timeout=5, retry=False):
        """
        判断元素是否存在当前页面
        @param timeout:
        @return:
        """
        logger.info(f"判断{self.tag}是否存在")
        try:
            self.find(timeout=timeout, retry=retry, error_screen=False)
        except:
            logger.info(f"元素{self.tag}不存在")
            return False
        else:
            logger.info(f"元素{self.tag}存在")
            return True

    def clear(self):
        logger.info(f'清空输入框：{self.tag}')
        self.find().clear_text()

    def click(self, timeout=5):
        """
        单击
        @param: timeout，每次重试超时时间
        """
        if 'image' in self.loc_key:
            from .core.img.element import ImgElem

            ImgElem(self._driver, file=self.loc_value).click()
            return

        if 'ocr' in self.loc_key:
            from .core.ocr.element import OcrElem

            OcrElem(self._driver, keyword=self.loc_value).click()
            return

        logger.info(f'点击{self.tag}')
        try:
            self.find(timeout=timeout).click()
        except Exception:
            logger.warning(f'{self.tag}点击时未找到，重试一次')
            self.find(timeout=timeout).click()
        logger.info("点击完成")

    def click_exists(self, timeout=5):
        """
        存在才进行点击操作，暂时不支持image和ocr识别
        """
        if self.exists(timeout=timeout):
            logger.info(f"{self.tag}存在，进行点击")
            self.click(timeout=timeout)
        else:
            logger.info(f"{self.tag}不存在，跳过点击操作")

    def input(self, text, timeout=5):
        """输入内容"""
        logger.info(f"定位到{self.tag}并输入: {text}")
        self.find(timeout=timeout).set_text(text)
        logger.info("输入完成")



















