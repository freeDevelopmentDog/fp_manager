"""线程 ↔ profile_id 绑定关系 + closing/pending 白名单。

对应原框架 name 版的:
    - ``_closing_browser_ids`` + ``_add_closing_browser`` / ``_purge_expired_closing_browsers``
    - ``_pending_creating_browser_ids`` (race condition 兜底)
    - ``_get_alive_thread_bound_browser_ids``

跟 address 版的:
    - ``_register_closing_browser`` / ``_is_closing_browser`` / ``_unregister_closing_browser``
    - ``_register_pending_creating_browser`` / ``_is_pending_creating_browser``

本类把两套收敛成统一的 TTL 风格 API,带后台守护线程自动过期清理。
"""

from __future__ import annotations

import threading
import time
from typing import Dict, Iterable, List, Optional, Set, Tuple


class ThreadRegistry:
    """管理线程 ↔ brid 的绑定关系 + 两套 TTL 白名单。"""

    def __init__(
        self,
        *,
        closing_ttl_seconds: float = 60.0,
        pending_ttl_seconds: float = 60.0,
        cleanup_interval_seconds: float = 30.0,
    ) -> None:
        self._closing_ttl = closing_ttl_seconds
        self._pending_ttl = pending_ttl_seconds
        self._cleanup_interval = cleanup_interval_seconds

        # 线程 ↔ brid 绑定关系(线程 → brid)
        self._thread_browser: Dict[int, Optional[str]] = {}
        # brid → 线程(反向索引,方便 O(1) 查某个 brid 是哪个线程持有)
        self._brid_to_thread: Dict[str, int] = {}

        # closing 白名单: brid → 过期时间戳
        self._closing: Dict[str, float] = {}
        # pending 白名单: brid → 过期时间戳
        self._pending: Dict[str, float] = {}

        self._lock = threading.RLock()

    # ============================================================ thread ↔ brid
    def bind(self, thread_id: int, brid: str) -> None:
        """线程持有 brid。重复 bind 会替换之前的绑定(同时解除旧 brid 反向索引)。"""
        with self._lock:
            old = self._thread_browser.get(thread_id)
            if old and old != brid:
                self._brid_to_thread.pop(old, None)
            self._thread_browser[thread_id] = brid
            if brid:
                self._brid_to_thread[brid] = thread_id

    def unbind(self, thread_id: int) -> None:
        """线程释放 brid(主动 close 后调用)。"""
        with self._lock:
            brid = self._thread_browser.pop(thread_id, None)
            if brid:
                self._brid_to_thread.pop(brid, None)

    def get_bound_browser(self, thread_id: int) -> Optional[str]:
        with self._lock:
            return self._thread_browser.get(thread_id)

    def get_bound_thread(self, brid: str) -> Optional[int]:
        with self._lock:
            return self._brid_to_thread.get(brid)

    def alive_thread_ids(self) -> Set[int]:
        """返回当前 self 已知的所有 thread_id(调用方负责过滤 is_alive())。

        Deprecated: 仅返回曾经 ``bind`` 过的线程 id,不能反映线程是否真正存活。
        需要"是否仍然存活"应使用 ``is_alive_thread(thread_id)`` 或
        ``live_thread_ids()``。本方法保留为兼容别名,行为等价于 ``bound_thread_ids()``。
        """
        with self._lock:
            return set(self._thread_browser.keys())

    def bound_thread_ids(self) -> Set[int]:
        """所有曾 bind 过 brid 的线程 id(可能含已死线程)。"""
        with self._lock:
            return set(self._thread_browser.keys())

    def is_alive_thread(self, thread_id: int) -> bool:
        """检查 ``thread_id`` 对应的 OS 线程是否仍在跑。

        依赖 :mod:`threading` 的 ``_active`` 表(``threading._active``):
            - thread_obj 在线程真正退出后会从该表里被移除
            - daemon 线程通常会在 ``__bootstrap`` 里调用 ``_thread._delete``
        因此这是线程死了的标准检测方式,跨平台可用(Windows/Linux/macOS 都支持)。

        注意:
            - 短时间 tick 后线程就结束、回调本函数时,如果线程没及时从 _active 中移除,
              可能短暂返回 True。这与原框架 ``is_alive()`` 行为一致。
        """
        try:
            import threading as _threading
            return thread_id in _threading._active  # type: ignore[attr-defined]
        except Exception:
            return True

    def live_thread_ids(self) -> Set[int]:
        """过滤出当前真正活着的线程 id(剔除已死线程)。"""
        known = self.bound_thread_ids()
        return {tid for tid in known if self.is_alive_thread(tid)}

    def alive_thread_bound_browser_ids(
        self, alive_thread_ids: Iterable[int]
    ) -> Tuple[Set[int], Set[str]]:
        """根据传入的"活线程 id 集合",返回 (活线程集合, 活线程所持 brid 集合)。"""
        alive_set = set(int(t) for t in alive_thread_ids)
        with self._lock:
            alive_threads: Set[int] = set()
            bound_ids: Set[str] = set()
            for tid, brid in self._thread_browser.items():
                if tid in alive_set:
                    alive_threads.add(tid)
                    if brid:
                        bound_ids.add(brid)
        return alive_threads, bound_ids

    # ============================================================ closing 白名单
    def add_closing(self, brid: str, ttl_seconds: Optional[float] = None) -> None:
        """把 brid 加入 closing 白名单(防止清理线程误杀正在主动关闭的浏览器)。"""
        if not brid:
            return
        ttl = ttl_seconds if ttl_seconds is not None else self._closing_ttl
        with self._lock:
            self._closing[brid] = time.time() + ttl

    def remove_closing(self, brid: str) -> None:
        if not brid:
            return
        with self._lock:
            self._closing.pop(brid, None)

    def is_closing(self, brid: str) -> bool:
        """brid 是否在 closing 白名单的 TTL 内。过期项会惰性清理。"""
        if not brid:
            return False
        now = time.time()
        with self._lock:
            expires_at = self._closing.get(brid)
            if expires_at is None:
                return False
            if now > expires_at:
                self._closing.pop(brid, None)
                return False
            return True

    # ============================================================ pending 白名单
    def add_pending(self, brid: str, ttl_seconds: Optional[float] = None) -> None:
        """race condition 兜底(create→mark_open 之间的窗口不能被清理线程误杀)。"""
        if not brid:
            return
        ttl = ttl_seconds if ttl_seconds is not None else self._pending_ttl
        with self._lock:
            self._pending[brid] = time.time() + max(10.0, ttl)

    def remove_pending(self, brid: str) -> None:
        if not brid:
            return
        with self._lock:
            self._pending.pop(brid, None)

    def is_pending(self, brid: str) -> bool:
        if not brid:
            return False
        now = time.time()
        with self._lock:
            expires_at = self._pending.get(brid)
            if expires_at is None:
                return False
            if now > expires_at:
                self._pending.pop(brid, None)
                return False
            return True

    # ============================================================ bulk
    def purge_expired(self) -> Tuple[int, int]:
        """清理 closing / pending 过期项。返回 (closing_removed, pending_removed)。"""
        now = time.time()
        with self._lock:
            closing_removed = sum(
                1 for k, v in list(self._closing.items()) if now > v or self._closing.pop(k, None) is None
            )
            pending_removed = sum(
                1 for k, v in list(self._pending.items()) if now > v or self._pending.pop(k, None) is None
            )
        return closing_removed, pending_removed

    # ============================================================ snapshot
    def snapshot(self) -> Dict[str, object]:
        """返回内部状态的一份快照(用于调试/日志)。"""
        with self._lock:
            return {
                "thread_browser": dict(self._thread_browser),
                "brid_to_thread": dict(self._brid_to_thread),
                "closing_count": len(self._closing),
                "pending_count": len(self._pending),
            }

    # ============================================================ bindings list
    def list_bound_browsers(self) -> List[str]:
        with self._lock:
            return [b for b in self._thread_browser.values() if b]
