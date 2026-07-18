"""Manager 工厂:对外统一 ``BrowserManager.create(driver=..., kind=...)``。"""

from __future__ import annotations

from typing import Any, Optional

from fp_manager.drivers.base import AdsDriver, BitDriver, FpDriver
from fp_manager.drivers.default_adapters import FpLocalDriver
from fp_manager.drivers.default_ads_driver import AdsLocalDriver
from fp_manager.drivers.default_bit_driver import BitLocalDriver
from fp_manager.exceptions import BrowserManagerError
from fp_manager.managers.ads_manager import AdsBrowserManager
from fp_manager.managers.base import AbstractBrowserManager
from fp_manager.managers.bit_manager import BitBrowserManager
from fp_manager.managers.fp_manager import FpBrowserManager


class BrowserManager:
    """统一入口。

    用法::

        mgr = BrowserManager.create(driver=my_fp_driver, kind="fp")
        mgr = BrowserManager.create(driver=my_ads_driver, kind="ads")
        mgr = BrowserManager.create(driver=my_bit_driver, kind="bit")

    三种 kind 均支持不传 driver:会使用内置默认实现
    (``FpLocalDriver`` / ``AdsLocalDriver`` / ``BitLocalDriver``)。
    业务侧如需自定义 base_url / 指纹参数等,直接传入 driver 实例即可。
    """

    @staticmethod
    def create(
        *,
        kind: str,
        driver: Optional[Any] = None,
        **kwargs: Any,
    ) -> AbstractBrowserManager:
        kind = (kind or "").lower().strip()
        if kind == "fp":
            if driver is None:
                driver = FpLocalDriver()
            if not isinstance(driver, FpDriver):
                # 不强制 isinstance,因为 Protocol 是结构化类型;只打 warning
                import warnings
                warnings.warn(
                    "传入的 driver 不是 FpDriver Protocol,可能调用失败"
                )
            return FpBrowserManager(driver=driver, **kwargs)
        if kind == "ads":
            if driver is None:
                driver = AdsLocalDriver()
            if not isinstance(driver, AdsDriver):
                import warnings
                warnings.warn(
                    "传入的 driver 不是 AdsDriver Protocol,可能调用失败"
                )
            return AdsBrowserManager(driver=driver, **kwargs)
        if kind == "bit":
            if driver is None:
                driver = BitLocalDriver()
            if not isinstance(driver, BitDriver):
                import warnings
                warnings.warn(
                    "传入的 driver 不是 BitDriver Protocol,可能调用失败"
                )
            return BitBrowserManager(driver=driver, **kwargs)
        raise BrowserManagerError(
            "未知的 kind=%s,支持: fp / ads / bit" % kind
        )
