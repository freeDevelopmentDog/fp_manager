"""AdsBrowserManager:AdsPower / SunBrowser 管理。

参考 ``common_br_concurrent_address/br_concurrent_master_address.py`` 中
``finger_type == 'ads'`` 分支的所有清理逻辑收敛而来。

清理逻辑覆盖:
    - cleanup_orphans:以 driver.query_started() 为准,排除白名单后 taskkill 残留进程。
    - cleanup_closed_records:query_all 里 status != running 的 profile 自动 delete。
"""

from __future__ import annotations

import logging
import os
import subprocess
import time
from typing import Any, Dict, List, Optional

from fp_manager.exceptions import DriverError
from fp_manager.managers.base import AbstractBrowserManager

logger = logging.getLogger("fp_manager.ads")


class AdsBrowserManager(AbstractBrowserManager):
    KIND = "ads"

    def __init__(
        self,
        *,
        driver: Any,
        orphan_min_age_seconds: float = 30.0,
        process_name: str = "SunBrowser.exe",
        **kwargs: Any,
    ) -> None:
        super().__init__(driver=driver, **kwargs)
        self._orphan_min_age_seconds = orphan_min_age_seconds
        self._first_seen: Dict[str, float] = {}
        self._first_seen_lock = __import__("threading").RLock()
        self._process_name = process_name
        self.set_create_throttle(kwargs.get("create_min_interval_seconds", 3.0))

    # ============================================================ _do_*
    def _do_create(self, proxy: Optional[Dict[str, Any]]) -> Optional[str]:
        try:
            return self._driver.create(proxy)
        except DriverError:
            raise
        except Exception as e:  # noqa: BLE001
            raise DriverError("ads create 异常: %s" % e, driver_name="ads") from e

    def _do_get_port(self, brid: str) -> Optional[int]:
        """ads 通常端口不由 manager 记账,如果 driver 没实现 get_port 则返回 None。"""
        try:
            return self._driver.get_port(brid)
        except Exception:
            return None

    def _do_close(self, brid: str) -> bool:
        try:
            return bool(self._driver.close(brid))
        except Exception as e:  # noqa: BLE001
            logger.warning("ads close 异常: %s", e)
            return False

    def _do_close_force(self, brid: str) -> bool:
        # ads 没有强制关闭的 API,fallback 到精准进程杀死
        return self._kill_browser_processes(brid)

    def _do_delete(self, profile_ids: List[str]) -> int:
        try:
            return int(self._driver.delete(profile_ids))
        except Exception as e:  # noqa: BLE001
            logger.warning("ads delete 异常: %s", e)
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
            logger.warning("ads query_started 异常: %s", e)
            return []

    def _do_query_all(self) -> List[Dict[str, Any]]:
        # ads 的 query_all 不是所有 driver 都实现,提供兜底
        fn = getattr(self._driver, "query_all", None)
        if not callable(fn):
            return []
        try:
            return list(fn() or [])
        except Exception as e:  # noqa: BLE001
            logger.warning("ads query_all 异常: %s", e)
            return []

    # ============================================================ 进程清理(对应原 _kill_browser_profile_processes)
    def _kill_browser_processes(self, brid: str) -> bool:
        """taskkill /F /T 该 profile 对应的浏览器进程。

        仅 Windows 生效。非 Windows 直接返回 False。
        """
        if os.name != "nt":
            return False
        browser_id = str(brid or "").strip()
        if not browser_id:
            return False
        try:
            cmd = (
                "Get-CimInstance Win32_Process | "
                "Where-Object { $_.Name -eq '%s' -and "
                "($_.CommandLine -like '*%s*' -or $_.CommandLine -like '*%s*') } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
                % (self._process_name, browser_id, browser_id)
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", cmd],
                capture_output=True, timeout=30, check=False,
            )
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("ads _kill_browser_processes 失败 %s: %s", brid, e)
            return False

    # ============================================================ 清理
    def cleanup_orphans(self) -> int:
        """ads 孤儿浏览器清理。

        策略:
            1. 拉活线程(用 ``threading._active`` 真实判断 OS 线程是否仍在跑)
               + 顺手清掉死线程的脏绑定
            2. 拉 driver 列表
            3. 排除白名单 + first_seen/min_age
            4. 剩余通过 driver.close / _kill_browser_processes 兜底
        """
        try:
            live_thread_ids = self.thread_registry.live_thread_ids()
            _, alive_bound_ids = self.thread_registry.alive_thread_bound_browser_ids(live_thread_ids)
            try:
                dead = self.thread_registry.bound_thread_ids() - live_thread_ids
                for tid in list(dead):
                    self.thread_registry.unbind(tid)
                if dead:
                    logger.info("[ads] orphan cleanup 释放死线程绑定 %d 条", len(dead))
            except Exception as e:  # noqa: BLE001
                logger.debug("[ads] orphan cleanup 释放死线程绑定失败: %s", e)
        except Exception as e:  # noqa: BLE001
            logger.warning("[ads] orphan cleanup 拉活线程失败: %s", e)
            return 0

        bound_ids = {str(x) for x in alive_bound_ids if x}
        try:
            running_ids = self._do_query_started()
        except Exception as e:  # noqa: BLE001
            logger.warning("[ads] orphan cleanup 拉运行列表失败: %s", e)
            return 0

        killed = 0
        now = time.time()
        for brid in running_ids:
            brid = str(brid)
            if brid in bound_ids:
                continue
            if self.thread_registry.is_closing(brid):
                continue
            if self.thread_registry.is_pending(brid):
                continue
            with self._first_seen_lock:
                first_seen = self._first_seen.get(brid)
            if first_seen is None:
                with self._first_seen_lock:
                    self._first_seen[brid] = now
                continue
            if (now - first_seen) < self._orphan_min_age_seconds:
                continue
            if self._do_close_force(brid):
                killed += 1
            with self._first_seen_lock:
                self._first_seen.pop(brid, None)
        if killed:
            logger.info("[ads] orphan cleanup killed=%d", killed)
        return killed

    def cleanup_closed_records(self) -> int:
        """清理 driver 里"已关闭但未删除"的 profile 记录。"""
        profiles = self._do_query_all()
        if not profiles:
            return 0
        closed_ids: List[str] = []
        for p in profiles:
            if not isinstance(p, dict):
                continue
            status = p.get("status")
            # status in (0, '0', False, None) 通常表示已关
            if status in (0, "0", False, "false", "False", None):
                pid = str(p.get("user_id") or p.get("id") or p.get("profile_id") or "").strip()
                if pid:
                    closed_ids.append(pid)
        if not closed_ids:
            return 0
        deleted = self._do_delete(closed_ids)
        if deleted:
            logger.info("[ads] cleanup_closed_records deleted=%d", deleted)
        return int(deleted)
