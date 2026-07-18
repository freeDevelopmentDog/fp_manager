"""debug_port 端口记账池。

原框架里 fp 的端口释放逻辑来自 ``common_br_concurrent_address/fp_browser.py`` 的
``release_port_for_profile`` / ``reconcile_fp_ports_from_runtime``(用模块级
``_USED_DEBUG_PORTS`` set 做记账,跨进程还要 reconcile)。

本包把它收敛成 ``PortPool`` 类,挂在 fp manager 上,业务侧无感知。

ads / bit 通常不使用端口池(它们各自有进程内 socket 复用机制),
如果你的新项目里 ads/bit 也需要端口记账,可以单独再起一个 ``PortPool`` 实例。
"""

from __future__ import annotations

import threading
from typing import Iterable, Optional, Set


class PortPool:
    """线程安全的 debug_port 记账池。

    设计要点
    --------
    - 单实例可在多个 manager 间共享(典型用法: 全局一个 ``PortPool``)。
    - ``acquire(port)`` 把端口标记为已用,失败返回 ``False``(已被占)。
    - ``release(port)`` 释放一个端口。
    - ``release_many(ports)`` 批量释放。
    - ``reconcile(runtime_ports)`` 把 Python 端 set 与底层 runtime 同步(丢弃
      任何 runtime 里没有、但本地却记账的端口)。

    这样等价于原框架 fp 的:
        release_port_for_profile / _USED_DEBUG_PORTS / reconcile_fp_ports_from_runtime
    """

    def __init__(self, *, name: str = "default") -> None:
        self._name = name
        self._used: Set[int] = set()
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return self._name

    # ------------------------------------------------------------------ acquire
    def acquire(self, port: int) -> bool:
        """标记 ``port`` 为已用。返回 ``True`` 表示成功,``False`` 表示已被占。"""
        with self._lock:
            if port in self._used:
                return False
            self._used.add(port)
            return True

    def acquire_one_from(self, ports: Iterable[int]) -> Optional[int]:
        """从候选列表里抢一个未被占用的端口,返回抢到的端口或 ``None``。"""
        with self._lock:
            for port in ports:
                if port not in self._used:
                    self._used.add(port)
                    return port
            return None

    # ------------------------------------------------------------------ release
    def release(self, port: int) -> bool:
        """释放 ``port``。返回 ``True`` 表示之前确实在池里。"""
        with self._lock:
            if port in self._used:
                self._used.discard(port)
                return True
            return False

    def release_many(self, ports: Iterable[int]) -> int:
        """批量释放。返回成功释放的数量。"""
        with self._lock:
            released = 0
            for port in ports:
                if port in self._used:
                    self._used.discard(port)
                    released += 1
            return released

    # ------------------------------------------------------------------ inspect
    def is_used(self, port: int) -> bool:
        with self._lock:
            return port in self._used

    def used_ports(self) -> Set[int]:
        """返回当前已用端口集合的拷贝。"""
        with self._lock:
            return set(self._used)

    # ------------------------------------------------------------------ reconcile
    def reconcile(self, runtime_ports: Iterable[int]) -> int:
        """以 ``runtime_ports`` 为准,把 Python 端 set 收紧到 runtime 实际占用的子集。

        返回被丢弃的端口数(典型场景: 进程崩溃后某些端口其实已释放)。
        """
        runtime = {int(p) for p in runtime_ports if p}
        with self._lock:
            stale = self._used - runtime
            self._used &= runtime
            return len(stale)
