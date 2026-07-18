"""异常定义。"""

from typing import Optional


class BrowserManagerError(RuntimeError):
    """包内所有异常的基类。"""


class DriverError(BrowserManagerError):
    """底层指纹浏览器 driver 调用失败。"""

    def __init__(self, message: str, *, driver_name: Optional[str] = None):
        super().__init__(message)
        self.driver_name = driver_name


class ProfileNotFoundError(BrowserManagerError):
    """profile_id 在底层 driver 中查询不到。"""


class InvalidProfileIdError(BrowserManagerError):
    """profile_id 为空 / 非字符串。"""
