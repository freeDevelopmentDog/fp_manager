"""fp-manager 本地 HTTP API 客户端。

与指纹浏览器管理器完全解耦，可独立导入使用。

Example::

    from fp_manager.api import FpManagerClient, CreateProfileRequest, ProxyConfig

    api = FpManagerClient("http://127.0.0.1:17890")
    api.ping()

    profile_id = api.create_profile(CreateProfileRequest(
        name="TPS-001",
        template="truepeoplesearch",
        proxy=ProxyConfig.http("host", 10000, "user", "pass"),
    ))
    session = api.start_browser(profile_id)
    print(session.remote_debug_port)
    api.stop_browser(profile_id)
    api.delete_profile(profile_id)
"""

from fp_manager.api.client import FpManagerClient, FpManagerError
from fp_manager.api.models import (
    BrowserSession,
    CreateProfileRequest,
    ProxyConfig,
    ProxyKind,
)
from fp_manager.api.browser import (
    FpBrowser,
    ProxyInput,
    TPS_DEBUG_PORT,
    TPS_STARTUP_URL,
    TPS_TEMPLATE,
    parse_proxy,
)

__all__ = [
    # Client
    "FpManagerClient",
    "FpManagerError",
    # Models
    "ProxyConfig",
    "ProxyKind",
    "CreateProfileRequest",
    "BrowserSession",
    # Browser
    "FpBrowser",
    "ProxyInput",
    "parse_proxy",
    "TPS_TEMPLATE",
    "TPS_STARTUP_URL",
    "TPS_DEBUG_PORT",
]
