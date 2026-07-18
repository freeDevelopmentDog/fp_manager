"""FpBrowserManager:fp-manager 指纹浏览器管理。

参考 ``common_br_concurrent_address/br_concurrent_master_address.py`` 中
``finger_type == 'fp'`` 分支的所有逻辑收敛而来。

清理逻辑覆盖:
    - cleanup_orphans:4 重过滤(bound + closing + pending + min_age),与
      ``common_br_concurrent/br_concurrent_master.py:_cleanup_orphan_fp_processes`` 一致。
    - cleanup_closed_records:已关但未删的 profile 自动 delete,
      与 ``_cleanup_all_closed_fp_profiles`` 一致。
"""

from __future__ import annotations

import logging
import time
import threading
from typing import Any, Dict, List, Optional, Set

from fp_manager.exceptions import BrowserManagerError, DriverError
from fp_manager.managers.base import AbstractBrowserManager

logger = logging.getLogger("fp_manager.fp")

# fp-manager 本地 Chrome remote_debug_port 候选范围(左闭右闭)
DEFAULT_FP_PORT_RANGE = range(9222, 9322)  # 9222-9321,共 100 个


class FpBrowserManager(AbstractBrowserManager):
    KIND = "fp"

    def __init__(
        self,
        *,
        driver: Any,
        orphan_min_age_seconds: float = 30.0,
        port_range: Optional[range] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(driver=driver, **kwargs)
        self._orphan_min_age_seconds = orphan_min_age_seconds
        self._first_seen: Dict[str, float] = {}
        self._first_seen_lock = __import__("threading").RLock()
        self.set_create_throttle(kwargs.get("create_min_interval_seconds", 3.0))
        self._port_range = port_range or DEFAULT_FP_PORT_RANGE

    # ============================================================ _do_*
    def _do_create(self, proxy: Optional[Dict[str, Any]]) -> Optional[str]:
        # 1. 从 PortPool 分配一个空闲端口
        port = self._ports.acquire_one_from(self._port_range)
        if port is None:
            logger.error(
                "[fp] _do_create: 端口池已满, range=%s 已用=%s",
                list(self._port_range),
                sorted(self._ports.used_ports()),
            )
            raise DriverError(
                "fp create 失败: 没有可用的 debug_port (range=%s)" % list(self._port_range),
                driver_name="fp",
            )
        brid: Optional[str] = None
        try:
            brid = self._driver.create(proxy, debug_port=port)
        except DriverError:
            raise
        except Exception as e:  # noqa: BLE001
            raise DriverError("fp create 异常: %s" % e, driver_name="fp") from e
        finally:
            # 无论成功失败都释放端口: 成功时 brid 已在运行,port 由 chrome 持有;
            # 失败时更没有理由继续占着
            self._ports.release(port)
        if brid:
            logger.debug("[fp] create brid=%s", brid)
        return brid

    def _do_get_port(self, brid: str) -> Optional[int]:
        # 优先查缓存(_do_create 已写,命中则不走 driver 额外调用)
        with self._brid_lock:
            cached = self._brid_to_port.get(str(brid))
        if cached:
            logger.debug("[fp] _do_get_port brid=%s → 缓存命中 port=%s", brid, cached)
            return cached
        # 缓存未命中,从 driver 回源
        try:
            port = self._driver.get_port(brid)
            logger.debug(
                "[fp] _do_get_port brid=%s → driver.get_port 返回 port=%s",
                brid, port,
            )
            if port:
                with self._brid_lock:
                    self._brid_to_port[str(brid)] = port
                self._ports.acquire(port)
            return port
        except DriverError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.warning("fp get_port 异常: %s", e)
            return None

    def _do_close(self, brid: str) -> bool:
        try:
            return bool(self._driver.close(brid))
        except Exception as e:  # noqa: BLE001
            logger.warning("fp close 异常: %s", e)
            return False

    def _do_close_force(self, brid: str) -> bool:
        try:
            return bool(self._driver.close_force(brid))
        except Exception as e:  # noqa: BLE001
            logger.warning("fp close_force 异常: %s", e)
            return False

    def _do_delete(self, profile_ids: List[str]) -> int:
        try:
            return int(self._driver.delete(profile_ids))
        except Exception as e:  # noqa: BLE001
            logger.warning("fp delete 异常: %s", e)
            return 0

    def _do_is_active(self, brid: str) -> bool:
        try:
            return bool(self._driver.is_active(brid))
        except Exception:
            return False

    def _do_query_started(self) -> List[str]:
        try:
            return [str(x) for x in (self._driver.query_started() or [])]
        except Exception as e:  # noqa: BLE001
            logger.warning("fp query_started 异常: %s", e)
            return []

    def _do_query_all(self) -> List[Dict[str, Any]]:
        try:
            return list(self._driver.query_all() or [])
        except Exception as e:  # noqa: BLE001
            logger.warning("fp query_all 异常: %s", e)
            return []

    # ============================================================ 清理
    def cleanup_orphans(self) -> int:
        """fp 孤儿进程清理(对应原框架的 4 重过滤)。

        1. 拉活线程 + 其绑定的 brid(``live_thread_ids`` —— 用 ``threading._active``
           检测 OS 线程是否仍在跑,**这是与本框架前几版的本质差异**)
        2. 顺手清掉死线程在 ``ThreadRegistry`` 里的脏绑定
        3. 从 driver 拉所有正在运行的 brid
        4. 排除 closing / pending 白名单
        5. 排除 first_seen + min_age 内的"刚启动"浏览器
        6. 剩余的就是孤儿,逐个 ``close_force``
        """
        try:
            live_thread_ids = self.thread_registry.live_thread_ids()
            _, alive_bound_ids = self.thread_registry.alive_thread_bound_browser_ids(live_thread_ids)
            # 清理死线程的脏绑定(防止 _thread_browser 越长越大)
            try:
                dead = self.thread_registry.bound_thread_ids() - live_thread_ids
                for tid in list(dead):
                    self.thread_registry.unbind(tid)
                if dead:
                    logger.info("[fp] orphan cleanup 释放死线程绑定 %d 条", len(dead))
            except Exception as e:  # noqa: BLE001
                logger.debug("[fp] orphan cleanup 释放死线程绑定失败: %s", e)
        except Exception as e:  # noqa: BLE001
            logger.warning("[fp] orphan cleanup 拉活线程失败: %s", e)
            return 0

        bound_ids: Set[str] = {str(x) for x in alive_bound_ids if x}
        logger.debug(
            "[fp] cleanup_orphans start: bound_ids=%s", sorted(bound_ids),
        )
        try:
            running_ids = self._do_query_started()
        except Exception as e:  # noqa: BLE001
            logger.warning("[fp] orphan cleanup 拉运行列表失败: %s", e)
            return 0
        logger.debug(
            "[fp] cleanup_orphans running_ids=%s (fp-manager query_started)",
            sorted(running_ids),
        )

        killed = 0
        now = time.time()
        for brid in running_ids:
            brid = str(brid)
            if brid in bound_ids:
                logger.debug("[fp] cleanup_orphans skip %s (in bound_ids)", brid)
                continue
            if self.thread_registry.is_closing(brid):
                logger.debug("[fp] cleanup_orphans skip %s (is_closing)", brid)
                continue
            if self.thread_registry.is_pending(brid):
                logger.debug("[fp] cleanup_orphans skip %s (is_pending)", brid)
                continue
            with self._first_seen_lock:
                first_seen = self._first_seen.get(brid)
            if first_seen is None:
                with self._first_seen_lock:
                    self._first_seen[brid] = now
                logger.debug("[fp] cleanup_orphans skip %s (first_seen=None, 记录并等下个 tick, now=%.3f)", brid, now)
                continue
            age = now - first_seen
            age = now - first_seen
            if age < self._orphan_min_age_seconds:
                logger.debug(
                    "[fp] cleanup_orphans skip %s (age=%.1fs < %.0fs, 窗口期内, first_seen=%.3f)",
                    brid, age, self._orphan_min_age_seconds, first_seen,
                )
                continue
            logger.info("[fp] cleanup_orphans 准备强杀 %s (age=%.1fs >= %.0fs, first_seen=%.3f)", brid, age, self._orphan_min_age_seconds, first_seen)
            try:
                if self._do_close_force(brid):
                    killed += 1
            except Exception as e:  # noqa: BLE001
                logger.warning("[fp] orphan close_force 失败 %s: %s", brid, e)
            with self._first_seen_lock:
                self._first_seen.pop(brid, None)
        if killed:
            logger.info("[fp] orphan cleanup killed=%d", killed)
        return killed

    def cleanup_closed_records(self) -> int:
        """清理"driver 已不在 running,但 query_all 里仍存在"的 profile 记录。

        保护刚创建还未向 fp-manager 上报的 profile(Chrome 启动有几秒延迟):
        ``_first_seen`` 里 30s 内的新 profile 不会被删除,等下一个 tick 再判断。

        等价于原 ``_cleanup_all_closed_fp_profiles`` 的安全路径:
        只删 running_ids 集合之外的 profile。
        """
        try:
            all_profiles = self._do_query_all()
        except Exception as e:  # noqa: BLE001
            logger.warning("[fp] cleanup_closed_records query_all 失败: %s", e)
            return 0
        logger.debug(
            "[fp] cleanup_closed_records all_profiles=%s",
            [{"id": p.get("id")} for p in all_profiles if isinstance(p, dict)],
        )

        try:
            running_ids = set(self._do_query_started())
        except Exception:
            running_ids = set()
        logger.debug(
            "[fp] cleanup_closed_records running_ids=%s (fp-manager query_started)",
            sorted(running_ids),
        )

        closed_ids: List[str] = []
        now = time.time()
        for p in all_profiles:
            if not isinstance(p, dict):
                continue
            pid = str(p.get("id") or p.get("profile_id") or p.get("user_id") or "").strip()
            if not pid:
                continue
            if pid in running_ids:
                logger.debug("[fp] cleanup_closed_records skip %s (in running_ids)", pid)
                continue

            # 新增:检查 fp-manager 自身的 createdAt 时间戳。
            # 如果 profile 是在最近 _orphan_min_age_seconds 内创建的,
            # 说明可能是 cleanup 自己触发的重建(close → fp-manager 自动新建),
            # 或者是另一个客户端同时创建的,不应该删除。
            fp_created_at = p.get("createdAt") or p.get("created_at")
            if fp_created_at:
                # fp-manager 返回的是毫秒时间戳,转秒
                fp_created_sec = float(fp_created_at) / 1000.0
                fp_age = now - fp_created_sec
                if fp_age < self._orphan_min_age_seconds:
                    logger.debug(
                        "[fp] cleanup_closed_records skip %s (fp createdAt=%.1fs < %.0fs, 可能是cleanup自身重建)",
                        pid, fp_age, self._orphan_min_age_seconds,
                    )
                    continue

            with self._first_seen_lock:
                first_seen = self._first_seen.get(pid)
            if first_seen is not None and (now - first_seen) < self._orphan_min_age_seconds:
                logger.debug(
                    "[fp] cleanup_closed_records skip %s (age=%.1fs < %.0fs, 等 Chrome 上报)",
                    pid, now - first_seen, self._orphan_min_age_seconds,
                )
                continue
            if first_seen is None:
                logger.info("[fp] cleanup_closed_records 准备删除 %s (not in _first_seen, 进程重启后的旧记录)", pid)
            else:
                age = now - first_seen
                logger.info(
                    "[fp] cleanup_closed_records 准备删除 %s (age=%.1fs >= %.0fs, _first_seen创建时间=%.3f)",
                    pid, age, self._orphan_min_age_seconds, first_seen,
                )
            closed_ids.append(pid)

        if not closed_ids:
            return 0
        # 先关闭 Chrome 进程,再删 profile 记录。否则 Chrome 还在跑,
        # fp-manager 会认为 profile 活跃,下次 create 时走幂等路径复用旧 Chrome
        for pid in closed_ids:
            try:
                self._do_close_force(pid)
            except Exception as e:  # noqa: BLE001
                logger.debug("[fp] cleanup_closed_records close_force %s 失败: %s", pid, e)
        deleted = self._do_delete(closed_ids)
        if deleted:
            logger.info("[fp] cleanup_closed_records deleted=%d", deleted)
        return int(deleted)
