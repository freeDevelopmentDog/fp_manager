"""Driver Protocol 定义。

每种指纹浏览器各自一个 Protocol:
- ``FpDriver``  - fp-manager / fp_browser
- ``AdsDriver`` - SunBrowser / AdsPower
- ``BitDriver`` - BitBrowser

业务侧只需实现这几个方法即可,不需要继承固定基类。
"""

from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


@runtime_checkable
class FpDriver(Protocol):
    """fp-manager 驱动接口(参考 common_br_concurrent_address/fp_browser.py)。"""

    def create(self, proxy: Optional[Dict[str, Any]] = None) -> Optional[str]:
        """创建 profile 并打开,返回 profile_id。失败返回 None。"""
        ...

    def open(self, profile_id: str) -> Optional[int]:
        """如果 profile 未打开则打开,返回 debug_port。失败返回 None。"""
        ...

    def close(self, profile_id: str) -> bool:
        """正常关闭,等待浏览器自然退出。"""
        ...

    def close_force(self, profile_id: str) -> bool:
        """强制关闭,API 关不掉时使用 taskkill。"""
        ...

    def delete(self, profile_ids: List[str]) -> int:
        """批量删除 profile(若在运行则先关闭),返回成功数量。"""
        ...

    def query_started(self) -> List[str]:
        """列出当前已打开的所有 profile_id。"""
        ...

    def query_all(self) -> List[Dict[str, Any]]:
        """列出所有 profile(包含未打开)。"""
        ...

    def is_active(self, profile_id: str) -> bool:
        """profile_id 是否在 running 列表里。"""
        ...

    def get_port(self, profile_id: str) -> Optional[int]:
        """从底层 runtime 拉取 profile 的 remote_debug_port。"""
        ...


@runtime_checkable
class AdsDriver(Protocol):
    """AdsPower / SunBrowser 驱动接口(参考 common_br_concurrent_address 的调用)。"""

    def create(self, proxy: Optional[Dict[str, Any]] = None) -> Optional[str]:
        """创建 profile 并打开,返回 profile_id。失败返回 None。"""
        ...

    def open(self, profile_id: str) -> Optional[int]:
        """如果 profile 未打开则打开,返回 debug_port。失败返回 None。"""
        ...

    def close(self, profile_id: str) -> bool:
        """关闭浏览器。"""
        ...

    def delete(self, profile_ids: List[str]) -> int:
        """批量删除 profile(若在运行则先关闭),返回成功数量。"""
        ...

    def query_started(self) -> List[str]:
        """列出当前已打开的所有 profile_id。"""
        ...

    def is_active(self, profile_id: str) -> bool:
        """profile_id 是否在运行。"""
        ...


@runtime_checkable
class BitDriver(Protocol):
    """BitBrowser 驱动接口(参考 common_br_concurrent_address 调用 mylife.bit_api)。"""

    def create(self, proxy: Optional[Dict[str, Any]] = None) -> Optional[str]:
        """创建 profile 并打开,返回 profile_id。失败返回 None。"""
        ...

    def open(self, profile_id: str) -> Optional[int]:
        """如果 profile 未打开则打开,返回 debug_port。失败返回 None。"""
        ...

    def close(self, profile_id: str) -> bool:
        """关闭浏览器。"""
        ...

    def delete(self, profile_ids: List[str]) -> int:
        """批量删除 profile(若在运行则先关闭),返回成功数量。"""
        ...

    def query_all(self) -> List[Dict[str, Any]]:
        """列出所有 profile;每条带 status 字段(0=已关)。"""
        ...
