"""BitBrowserManager:BitBrowser 管理。

参考 ``common_br_concurrent_address/br_concurrent_master_address.py`` 中
``finger_type == 'bit'`` 分支 + ``_cleanup_all_closed_bit_profiles``。

清理逻辑覆盖:
    - cleanup_orphans:以 query_all 里 status != 0 的活跃 profile 为准。
    - cleanup_closed_records:status == 0 的 profile 自动 delete。
"""

from __future__ import annotations

import logging
import os
import subprocess
import time
from typing import Any, Dict, List, Optional

from fp_manager.exceptions import DriverError
from fp_manager.managers.base import AbstractBrowserManager

logger = logging.getLogger("fp_manager.bit")


class BitBrowserManager(AbstractBrowserManager):
    KIND = "bit"

    def __init__(
        self,
        *,
        driver: Any,
        orphan_min_age_seconds: float = 30.0,
        process_names: Optional[List[str]] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(driver=driver, **kwargs)
        self._orphan_min_age_seconds = orphan_min_age_seconds
        self._first_seen: Dict[str, float] = {}
        self._first_seen_lock = __import__("threading").RLock()
        self._process_names = process_names or [
            "BitBrowser.exe",
            "bitbrowser.exe",
            "BitBrowser Global.exe",
        ]
        self.set_create_throttle(kwargs.get("create_min_interval_seconds", 3.0))

    # ============================================================ _do_*
    def _do_create(self, proxy: Optional[Dict[str, Any]]) -> Optional[str]:
        try:
            return self._driver.create(proxy)
        except DriverError:
            raise
        except Exception as e:  # noqa: BLE001
            raise DriverError("bit create 异常: %s" % e, driver_name="bit") from e

    def _do_get_port(self, brid: str) -> Optional[int]:
        try:
            return self._driver.get_port(brid)
        except Exception:
            return None

    def _do_close(self, brid: str) -> bool:
        try:
            return bool(self._driver.close(brid))
        except Exception as e:  # noqa: BLE001
            logger.warning("bit close 异常: %s", e)
            return False

    def _do_close_force(self, brid: str) -> bool:
        return self._kill_browser_processes(brid)

    def _do_delete(self, profile_ids: List[str]) -> int:
        try:
            return int(self._driver.delete(profile_ids))
        except Exception as e:  # noqa: BLE001
            logger.warning("bit delete 异常: %s", e)
            return 0

    def _do_is_active(self, brid: str) -> bool:
        # bit 没有 query_started,需要在 query_all 里找 status != 0
        for p in self._do_query_all():
            if not isinstance(p, dict):
                continue
            pid = str(p.get("id") or p.get("user_id") or p.get("profile_id") or "")
            if pid == str(brid):
                status = p.get("status")
                if status not in (0, "0", False, "false", "False", None):
                    return True
                return False
        return False

    def _do_query_started(self) -> List[str]:
        started: List[str] = []
        for p in self._do_query_all():
            if not isinstance(p, dict):
                continue
            status = p.get("status")
            if status in (0, "0", False, "false", "False", None):
                continue
            pid = str(p.get("id") or p.get("user_id") or p.get("profile_id") or "")
            if pid:
                started.append(pid)
        return started

    def _do_query_all(self) -> List[Dict[str, Any]]:
        try:
            return list(self._driver.query_all() or [])
        except Exception as e:  # noqa: BLE001
            logger.warning("bit query_all 异常: %s", e)
            return []

    # ============================================================ 进程清理
    def _kill_browser_processes(self, brid: str) -> bool:
        if os.name != "nt":
            return False
        browser_id = str(brid or "").strip()
        if not browser_id:
            return False
        try:
            names_clause = " -or ".join(
                "$_.Name -eq '%s'" % n for n in self._process_names
            )
            cmd = (
                "Get-CimInstance Win32_Process | "
                "Where-Object { (%s) -and "
                "($_.CommandLine -like '*%s*' -or $_.ExecutablePath -like '*%s*') } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
                % (names_clause, browser_id, browser_id)
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", cmd],
                capture_output=True, timeout=30, check=False,
            )
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("bit _kill_browser_processes 失败 %s: %s", brid, e)
            return False

    # ============================================================ 清理
    def cleanup_orphans(self) -> int:
        """bit 孤儿清理。

        bit 与 ads/fp 不同:它的 driver 没有"已打开列表",只有 query_all(status)。
        所以这里以"绑定 brid 不在 query_all 的活跃状态里"为孤儿判定。
        """
        try:
            live_thread_ids = self.thread_registry.live_thread_ids()
            _, alive_bound_ids = self.thread_registry.alive_thread_bound_browser_ids(live_thread_ids)
            try:
                dead = self.thread_registry.bound_thread_ids() - live_thread_ids
                for tid in list(dead):
                    self.thread_registry.unbind(tid)
                if dead:
                    logger.info("[bit] orphan cleanup 释放死线程绑定 %d 条", len(dead))
            except Exception as e:  # noqa: BLE001
                logger.debug("[bit] orphan cleanup 释放死线程绑定失败: %s", e)
        except Exception as e:  # noqa: BLE001
            logger.warning("[bit] orphan cleanup 拉活线程失败: %s", e)
            return 0
        bound_ids = {str(x) for x in alive_bound_ids if x}

        try:
            running_ids = self._do_query_started()
        except Exception as e:  # noqa: BLE001
            logger.warning("[bit] orphan cleanup 拉活跃列表失败: %s", e)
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
            logger.info("[bit] orphan cleanup killed=%d", killed)
        return killed

    def cleanup_closed_records(self) -> int:
        """清理 bit 里 status == 0 的 profile。"""
        profiles = self._do_query_all()
        if not profiles:
            return 0
        closed_ids: List[str] = []
        for p in profiles:
            if not isinstance(p, dict):
                continue
            status = p.get("status")
            if status in (0, "0", False, "false", "False", None):
                pid = str(p.get("id") or p.get("user_id") or p.get("profile_id") or "").strip()
                if pid:
                    closed_ids.append(pid)
        if not closed_ids:
            return 0
        deleted = self._do_delete(closed_ids)
        if deleted:
            logger.info("[bit] cleanup_closed_records deleted=%d", deleted)
        return int(deleted)
