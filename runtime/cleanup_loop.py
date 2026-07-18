"""后台守护清理循环。

把原框架 name / address 共同的清理动作收敛成统一守护线程:

    process_close_browser_thread 等价物:
        1. 定时调用 ThreadRegistry.purge_expired() 清理 TTL 过期项
        2. 定时调用 PortPool.reconcile() 跨进程同步端口记账
        3. 定时调用 manager.cleanup_orphans() 扫描脱离线程绑定的孤儿浏览器
        4. 定时调用 manager.cleanup_closed_records() 清理"已关但未删"的 profile 记录

业务侧只需要 ``start_background_cleanup()`` 一次即可,所有注册的 manager
会自动被纳入清理范围。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Iterable, List, Optional

from fp_manager.exceptions import BrowserManagerError
from fp_manager.runtime.thread_registry import ThreadRegistry
from fp_manager.runtime.port_pool import PortPool

logger = logging.getLogger("fp_manager.cleanup_loop")


class _CleanupRegistry:
    """全局单例:跟踪所有已注册的 manager / port_pool / thread_registry。"""

    _instance: Optional["_CleanupRegistry"] = None
    _instance_lock = threading.Lock()

    def __init__(self) -> None:
        self.managers: List["object"] = []  # 避免循环 import,使用 Protocol 风格 duck typing
        self.port_pools: List[PortPool] = []
        self.thread_registries: List[ThreadRegistry] = []
        self._lock = threading.RLock()

    @classmethod
    def instance(cls) -> "_CleanupRegistry":
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def register_manager(self, manager: object) -> None:
        with self._lock:
            if manager not in self.managers:
                self.managers.append(manager)

    def unregister_manager(self, manager: object) -> None:
        with self._lock:
            try:
                self.managers.remove(manager)
            except ValueError:
                pass

    def register_port_pool(self, pool: PortPool) -> None:
        with self._lock:
            if pool not in self.port_pools:
                self.port_pools.append(pool)

    def register_thread_registry(self, reg: ThreadRegistry) -> None:
        with self._lock:
            if reg not in self.thread_registries:
                self.thread_registries.append(reg)


def register_manager(manager: object) -> None:
    """业务侧使用的 manager 实例应调用本函数注册进全局清理列表。"""
    _CleanupRegistry.instance().register_manager(manager)


def register_port_pool(pool: PortPool) -> None:
    _CleanupRegistry.instance().register_port_pool(pool)


def register_thread_registry(reg: ThreadRegistry) -> None:
    _CleanupRegistry.instance().register_thread_registry(reg)


# ====================================================================== loop
_state = {
    "thread": None,
    "stop_event": None,
    "interval": 30.0,
    "started_at": 0.0,
    "running": False,
}
_state_lock = threading.Lock()


def is_cleanup_running() -> bool:
    with _state_lock:
        return _state["running"]


def _loop(
    stop_event: threading.Event,
    interval: float,
    *,
    idle_sleep: float = 1.0,
) -> None:
    """守护主循环。

    每个 tick 跑一组清理动作;任一动作抛异常都不会让循环退出(只记日志)。
    """
    logger.info("[cleanup] 后台守护线程已启动 interval=%.1fs", interval)
    while not stop_event.is_set():
        try:
            tick_start = time.monotonic()

            registry = _CleanupRegistry.instance()
            with registry._lock:
                managers = list(registry.managers)
                pools = list(registry.port_pools)
                regs = list(registry.thread_registries)

            # 1) closing / pending TTL 过期清理
            for reg in regs:
                try:
                    c_removed, p_removed = reg.purge_expired()
                    if c_removed or p_removed:
                        logger.debug(
                            "[cleanup] purge_expired closing=%d pending=%d",
                            c_removed, p_removed,
                        )
                except Exception as e:  # noqa: BLE001
                    logger.warning("[cleanup] purge_expired 异常: %s", e)

            # 2) 端口 reconcile
            for pool in pools:
                try:
                    pool.reconcile(pool.used_ports())
                except Exception as e:  # noqa: BLE001
                    logger.warning("[cleanup] port reconcile 异常: %s", e)

            # 3) 孤儿浏览器清理
            for mgr in managers:
                try:
                    fn = getattr(mgr, "cleanup_orphans", None)
                    if callable(fn):
                        fn()
                except Exception as e:  # noqa: BLE001
                    logger.warning("[cleanup] cleanup_orphans 异常: %s", e)

            # 4) 已关 profile 记录清理
            for mgr in managers:
                try:
                    fn = getattr(mgr, "cleanup_closed_records", None)
                    if callable(fn):
                        fn()
                except Exception as e:  # noqa: BLE001
                    logger.warning("[cleanup] cleanup_closed_records 异常: %s", e)

            # 5) 全局超时运行中的浏览器强制回收
            for mgr in managers:
                try:
                    fn = getattr(mgr, "cleanup_timed_out_running", None)
                    if callable(fn):
                        fn()
                except Exception as e:  # noqa: BLE001
                    logger.warning("[cleanup] cleanup_timed_out_running 异常: %s", e)

            elapsed = time.monotonic() - tick_start
            sleep_for = max(0.0, interval - elapsed)
            # 用 stop_event.wait 替代 sleep,这样 stop 时能立刻响应
            stop_event.wait(sleep_for if sleep_for < idle_sleep else sleep_for)
        except Exception as e:  # noqa: BLE001
            logger.exception("[cleanup] 主循环异常: %s", e)
            stop_event.wait(interval)

    logger.info("[cleanup] 后台守护线程已退出")


def start_background_cleanup(
    *,
    interval_seconds: float = 30.0,
    daemon: bool = True,
) -> threading.Thread:
    """启动后台守护清理线程(进程级别,全应用只启一次)。

    Args:
        interval_seconds: 两次清理动作之间的最小间隔(秒),默认 30s。
        daemon: 是否守护线程(进程退出时随主线程退出)。

    多次调用本函数是幂等的:仅第一次真正启动,后续调用只更新 interval 并直接返回。
    """
    with _state_lock:
        if _state["running"] and _state["thread"] is not None and _state["thread"].is_alive():
            _state["interval"] = interval_seconds
            logger.info("[cleanup] 已运行中,本次调用只更新 interval=%.1fs", interval_seconds)
            return _state["thread"]  # type: ignore[return-value]

        stop_event = threading.Event()
        thread = threading.Thread(
            target=_loop,
            args=(stop_event, interval_seconds),
            name="fp_manager.cleanup",
            daemon=daemon,
        )
        _state.update(
            {
                "thread": thread,
                "stop_event": stop_event,
                "interval": interval_seconds,
                "started_at": time.time(),
                "running": True,
            }
        )
        thread.start()
        return thread


def stop_background_cleanup(*, timeout: float = 5.0) -> bool:
    """停止后台守护线程。返回 ``True`` 表示成功停止。"""
    with _state_lock:
        thread: Optional[threading.Thread] = _state["thread"]
        stop_event: Optional[threading.Event] = _state["stop_event"]
        if thread is None or stop_event is None:
            return True

    stop_event.set()
    thread.join(timeout=timeout)
    with _state_lock:
        _state["running"] = False
        if not thread.is_alive():
            _state["thread"] = None
            _state["stop_event"] = None
            return True
    return False
