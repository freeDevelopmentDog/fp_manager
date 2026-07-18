"""Manager 抽象基类。

业务侧只关心 3 个方法:
    ``create(proxy)`` -> ``brid``
    ``get_port(brid)`` -> ``Optional[int]``
    ``close(brid)`` -> ``bool``

其余方法(query_*, delete_*, is_active_*) 全部由子类实现。

子类的统一职责:
    1. ``_do_create`` / ``_do_open`` / ``_do_close`` / ``_do_close_force`` / ``_do_delete``:
       直接调用底层 driver。
    2. ``cleanup_orphans`` / ``cleanup_closed_records``: 后台守护线程定期调用,
       子类根据自身 driver 的语义实现。
    3. 与 ``ThreadRegistry`` / ``PortPool`` 配合,提供"线程安全 + 端口记账 + 白名单"。
"""

from __future__ import annotations

import abc
import logging
import threading
import time
from typing import Any, Dict, List, Optional

from fp_manager.exceptions import (
    BrowserManagerError,
    DriverError,
    InvalidProfileIdError,
    ProfileNotFoundError,
)
from fp_manager.runtime.cleanup_loop import (
    register_manager,
    register_port_pool,
    register_thread_registry,
)
from fp_manager.runtime.port_pool import PortPool
from fp_manager.runtime.thread_registry import ThreadRegistry

logger = logging.getLogger("fp_manager.base")


class AbstractBrowserManager(abc.ABC):
    """所有 manager 的统一接口。"""

    KIND: str = "abstract"

    def __init__(
        self,
        *,
        driver: Any,
        port_pool: Optional[PortPool] = None,
        thread_registry: Optional[ThreadRegistry] = None,
        close_timeout_seconds: float = 15.0,
        close_retries: int = 2,
        auto_register_cleanup: bool = True,
    ) -> None:
        if driver is None:
            raise BrowserManagerError("driver 不能为 None")
        self._driver = driver
        self._close_timeout = close_timeout_seconds
        self._close_retries = close_retries

        self._ports = port_pool or PortPool(name=self.KIND)
        self._registry = thread_registry or ThreadRegistry()
        self._create_lock = threading.Lock()
        self._last_create_at: float = 0.0
        self._create_min_interval: float = 0.0  # 子类可调

        # brid → debug_port 缓存(关闭/删除时清掉)
        self._brid_to_port: Dict[str, int] = {}
        self._brid_lock = threading.RLock()

        if auto_register_cleanup:
            register_port_pool(self._ports)
            register_thread_registry(self._registry)
            register_manager(self)

    # ============================================================ 业务核心接口
    def create(self, proxy: Optional[Dict[str, Any]] = None) -> Optional[str]:
        """创建并打开浏览器 profile,返回 profile_id。

        流程:
            1. 拿到当前线程 id,记入 ThreadRegistry
            2. 调用底层 driver._do_create
            3. 把 brid 加入 pending 白名单(防 race condition)
            4. 把 brid 加入线程绑定

        注意:在 _do_create 之后立刻把 brid 写入 _first_seen,这样 cleanup
        守护线程在 Chrome 还没来得及向 fp-manager 上报"已启动"之前,
        不会误删这个新 profile(受 _orphan_min_age_seconds 保护)。
        """
        thread_id = threading.get_ident()
        with self._create_lock:
            now = time.time()
            wait_seconds = self._create_min_interval - (now - self._last_create_at)
            if wait_seconds > 0:
                logger.debug("[%s] 等待创建节流 %.1fs", self.KIND, wait_seconds)
                time.sleep(wait_seconds)
            brid = self._do_create(proxy)
            self._last_create_at = time.time()

        if not brid:
            return None

        # 在 _do_create 之后、open_browser 之前写入 _first_seen:
        #   - 消除 _do_create 成功 → Chrome 启动 → fp-manager 上报 之间的竞态窗口
        #   - 即使 Chrome 启动后被 cleanup 看到,也会因 first_seen+min_age 被跳过
        #   - cleanup_orphans 对 running_ids 里的 brid 走 is_pending/is_closing 路径
        ts = time.time()
        with self._first_seen_lock:
            self._first_seen[str(brid)] = ts
        logger.debug("[%s] create brid=%s 已写入 _first_seen (ts=%.3f, 防 cleanup 误删)", self.KIND, brid, ts)

        self._registry.add_pending(brid)
        self._registry.bind(thread_id, brid)
        return brid

    def get_port(self, brid: str) -> Optional[int]:
        """取得 brid 的 debug_port。优先返回缓存,缓存失效时回源到 driver。"""
        if not brid:
            raise InvalidProfileIdError("brid 不能为空")
        with self._brid_lock:
            cached = self._brid_to_port.get(brid)
        if cached:
            return cached
        port = self._do_get_port(brid)
        if port:
            with self._brid_lock:
                self._brid_to_port[brid] = port
            self._ports.acquire(port)
        return port

    def close(self, brid: str) -> bool:
        """关闭浏览器。失败时自动回退到 ``close_force``。"""
        if not brid:
            raise InvalidProfileIdError("brid 不能为空")
        thread_id = threading.get_ident()
        # 主动关闭白名单,防止后台清理误杀
        self._registry.add_closing(brid)
        try:
            ok = self._do_close(brid)
            if not ok:
                logger.info("[%s] close 失败,fallback 到 close_force brid=%s", self.KIND, brid)
                ok = self._do_close_force(brid)
            return bool(ok)
        finally:
            # 释放端口记账与缓存
            with self._brid_lock:
                port = self._brid_to_port.pop(brid, None)
            if port is not None:
                self._ports.release(port)
            self._registry.unbind(thread_id)
            # 保留 closing 白名单一段时间,让后台清理线程看到它处于主动关闭状态
            self._registry.remove_closing(brid)

    # ============================================================ 查询接口
    def is_active(self, brid: str) -> bool:
        if not brid:
            return False
        return self._do_is_active(brid)

    def query_started(self) -> List[str]:
        return self._do_query_started()

    def query_all(self) -> List[Dict[str, Any]]:
        return self._do_query_all()

    def delete(self, profile_ids: List[str]) -> int:
        return self._do_delete(profile_ids)

    # ============================================================ 后台清理钩子
    def cleanup_orphans(self) -> int:
        """扫描脱离线程绑定的孤儿浏览器并强关。子类按需覆盖。"""
        return 0

    def cleanup_closed_records(self) -> int:
        """清理"已关但未删"的 profile 记录。子类按需覆盖。"""
        return 0

    def cleanup_timed_out_running(self) -> int:
        """回收运行超时的浏览器。子类按需覆盖。"""
        return 0

    # ============================================================ 抽象方法
    @abc.abstractmethod
    def _do_create(self, proxy: Optional[Dict[str, Any]]) -> Optional[str]:
        ...

    @abc.abstractmethod
    def _do_get_port(self, brid: str) -> Optional[int]:
        ...

    @abc.abstractmethod
    def _do_close(self, brid: str) -> bool:
        ...

    @abc.abstractmethod
    def _do_close_force(self, brid: str) -> bool:
        ...

    @abc.abstractmethod
    def _do_delete(self, profile_ids: List[str]) -> int:
        ...

    @abc.abstractmethod
    def _do_is_active(self, brid: str) -> bool:
        ...

    @abc.abstractmethod
    def _do_query_started(self) -> List[str]:
        ...

    @abc.abstractmethod
    def _do_query_all(self) -> List[Dict[str, Any]]:
        ...

    # ============================================================ 暴露的 runtime 钩子
    @property
    def port_pool(self) -> PortPool:
        return self._ports

    @property
    def thread_registry(self) -> ThreadRegistry:
        return self._registry

    def set_create_throttle(self, min_interval_seconds: float) -> None:
        """设置两次 create 之间的最小间隔,防止指纹浏览器被风控。"""
        self._create_min_interval = max(0.0, float(min_interval_seconds))

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} kind={self.KIND}>"
