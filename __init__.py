"""通用指纹浏览器管理包。

设计原则
========

1. **与既有框架完全解耦**:
   - 本包不依赖 ``common_br_concurrent`` / ``common_br_concurrent_address``。
   - 既有项目继续跑,代码一行不动。

2. **协议注入驱动**:
   - ``FpDriver`` / ``AdsDriver`` / ``BitDriver`` 是 ``Protocol`` 接口,
     新项目只要实现这套接口就能接入,不需要继承固定基类。

3. **业务侧只暴露 3 个核心方法**:
   - ``manager.create(proxy)`` - 创建并打开一个浏览器 profile
   - ``manager.get_port(brid)`` - 取得 debug_port(Selenium/Playwright 接入用)
   - ``manager.close(brid)`` - 关闭浏览器(必要时强关)

4. **后台守护清理**:
   - 业务侧只要 ``start_background_cleanup()`` 一次,
     孤儿进程扫描 / 未绑定 profile 清理 / 端口记账 reconcile
     都会在守护线程里自动跑。

5. **三种内置默认驱动**:
   - ``FpLocalDriver`` 基于本地 ``fp-manager`` 直接工作,
     无需自己写底层代码。
   - ``AdsLocalDriver`` 基于 AdsPower / SunBrowser HTTP API,
     默认连接 ``http://127.0.0.1:50325``,可通过构造参数改 base_url。
     ``create()`` 内部拆出 4 个可覆写钩子:
     ``_build_fingerprint_config()`` / ``_build_create_payload()`` /
     ``_send_create_request()`` / ``_parse_create_response()``,
     业务侧只需覆写其中一个即可定制创建行为,无需全量重写。
   - ``BitLocalDriver`` 基于 BitBrowser HTTP API,
     默认连接 ``http://127.0.0.1:54345``,可通过构造参数改 base_url。
     ``create()`` 内部拆出 2 个可覆写钩子:
     ``_build_create_payload()`` / ``_parse_create_response()``,
     业务侧只需覆写其中一个即可定制创建行为,无需全量重写。
   - 三者均内置,业务侧 ``BrowserManager.create(kind="fp"|"ads"|"bit")``
     即可直接使用,无任何外部依赖。
"""

from fp_manager.api import (
    FpBrowser,
    FpManagerClient,
    FpManagerError,
    ProxyConfig,
    ProxyKind,
    CreateProfileRequest,
    BrowserSession,
    ProxyInput,
    parse_proxy,
    TPS_TEMPLATE,
    TPS_STARTUP_URL,
    TPS_DEBUG_PORT,
)
from fp_manager.drivers.base import (
    AdsDriver,
    BitDriver,
    FpDriver,
)
from fp_manager.drivers.default_adapters import FpLocalDriver
from fp_manager.drivers.default_ads_driver import AdsLocalDriver
from fp_manager.drivers.default_bit_driver import BitLocalDriver
from fp_manager.exceptions import (
    BrowserManagerError,
    DriverError,
    InvalidProfileIdError,
    ProfileNotFoundError,
)
from fp_manager.logger_utils import (
    AshleyMadisonLogger,
    get_logger,
    setup_logging,
)
from fp_manager.managers.ads_manager import AdsBrowserManager
from fp_manager.managers.base import AbstractBrowserManager
from fp_manager.managers.bit_manager import BitBrowserManager
from fp_manager.managers.factory import BrowserManager
from fp_manager.managers.fp_manager import FpBrowserManager
from fp_manager.runtime.cleanup_loop import (
    start_background_cleanup,
    stop_background_cleanup,
    is_cleanup_running,
)
from fp_manager.runtime.port_pool import PortPool

__all__ = [
    # 顶层 API
    "BrowserManager",
    "start_background_cleanup",
    "stop_background_cleanup",
    "is_cleanup_running",
    "PortPool",
    # 日志
    "AshleyMadisonLogger",
    "get_logger",
    "setup_logging",
    # Manager
    "AbstractBrowserManager",
    "FpBrowserManager",
    "AdsBrowserManager",
    "BitBrowserManager",
    # Driver Protocol
    "FpDriver",
    "AdsDriver",
    "BitDriver",
    # Driver 默认实现
    "FpLocalDriver",
    "AdsLocalDriver",
    "BitLocalDriver",
    # 异常
    "BrowserManagerError",
    "DriverError",
    "InvalidProfileIdError",
    "ProfileNotFoundError",
    # FP Manager API（独立于 BrowserManager，可单独使用）
    "FpManagerClient",
    "FpManagerError",
    "ProxyConfig",
    "ProxyKind",
    "CreateProfileRequest",
    "BrowserSession",
    "ProxyInput",
    "parse_proxy",
    "TPS_TEMPLATE",
    "TPS_STARTUP_URL",
    "TPS_DEBUG_PORT",
]
