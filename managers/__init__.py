"""Manager 子包导出。"""

from fp_manager.managers.ads_manager import AdsBrowserManager
from fp_manager.managers.base import AbstractBrowserManager
from fp_manager.managers.bit_manager import BitBrowserManager
from fp_manager.managers.factory import BrowserManager
from fp_manager.managers.fp_manager import FpBrowserManager

__all__ = [
    "AbstractBrowserManager",
    "FpBrowserManager",
    "AdsBrowserManager",
    "BitBrowserManager",
    "BrowserManager",
]
