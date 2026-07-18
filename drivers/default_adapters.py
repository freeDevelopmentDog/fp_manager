"""fp 默认 driver:基于 ``fp_manager.api.FpBrowser`` 实现。

如果你的新项目里 fp-manager 的 Python 客户端是稳定的,
可以直接 ``FpLocalDriver()`` 拿来用,不需要自己写底层适配。

如果你的 fp-manager 客户端来自其他来源(例如新版 NPM 客户端、自己 fork),
只要实现 ``FpDriver`` Protocol 并把它注入 ``FpBrowserManager(driver=...)`` 即可。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fp_manager.api import FpBrowser
from fp_manager.drivers.base import FpDriver
from fp_manager.exceptions import DriverError, ProfileNotFoundError

logger = logging.getLogger("fp_manager.fp_driver")


class FpLocalDriver(FpDriver):
    """fp-manager 本地 HTTP API 驱动的默认实现。

    真实 API 路径(对应 fp_manager.api.FpBrowser):
        create_and_open(proxy)  -> create + open,返回 BrowserSession
        open_browser(profile_id) -> 仅打开,返回 BrowserSession(含 remote_debug_port)
        close_browser(profile_id)
        delete_browser(profile_id)
        list_open()              -> 当前已打开
        list_browsers()          -> 所有 profile
        close_browser_force / kill_browser / kill_by_process_name
    """

    def __init__(self, fp_browser: FpBrowser | None = None) -> None:
        if fp_browser is None:
            fp_browser = FpBrowser()
        self._fp = fp_browser

    # ============================================================ create
    def create(
        self,
        proxy: Optional[Dict[str, Any]] = None,
        *,
        debug_port: Optional[int] = None,
    ) -> Optional[str]:
        """create + open 原子完成,返回 profile_id。

        Args:
            proxy:      代理配置(同 FpBrowser.create_and_open)
            debug_port: 可选,指定 remote_debug_port。如果不传,
                        fp-manager 会自动分配或使用实例默认值(通常 9222)。
                        建议由 FpBrowserManager 在 create 前从 PortPool 分配后传入,
                        以确保多线程场景下端口不冲突。
        """
        _saved_debug_port = getattr(self._fp, "debug_port", None)
        try:
            if debug_port is not None:
                self._fp.debug_port = int(debug_port)
            try:
                session = self._fp.create_and_open(proxy=proxy)
            except Exception as e:
                raise DriverError(
                    "fp create_and_open 失败: %s" % e, driver_name="fp_local"
                ) from e
            if not session:
                return None
            return str(getattr(session, "browser_id", None) or getattr(session, "id", None) or "")
        finally:
            if _saved_debug_port is not None:
                self._fp.debug_port = _saved_debug_port

    # ============================================================ open
    def open(self, profile_id: str) -> Optional[int]:
        """仅打开,返回 remote_debug_port。"""
        try:
            session = self._fp.open_browser(profile_id)
        except Exception as e:
            raise DriverError(
                "fp open_browser 失败: %s err=%s" % (profile_id, e),
                driver_name="fp_local",
            ) from e
        if not session:
            return None
        port = getattr(session, "remote_debug_port", None) or getattr(
            session, "debug_port", None
        )
        return int(port) if port else None

    # ============================================================ close
    def close(self, profile_id: str) -> bool:
        try:
            self._fp.close_browser(profile_id)
            return True
        except Exception as e:
            raise DriverError(
                "fp close_browser 失败: %s err=%s" % (profile_id, e),
                driver_name="fp_local",
            ) from e

    def close_force(self, profile_id: str) -> bool:
        # 优先 close_browser_force(fp 的统一兜底)
        try:
            fn = getattr(self._fp, "close_browser_force", None)
            if callable(fn):
                return bool(fn(profile_id))
        except Exception:
            pass
        # 再走底层 kill_browser(按 profile_id 进程树)
        try:
            self._fp.kill_browser(profile_id)
            return True
        except Exception as e:
            raise DriverError(
                "fp close_force 失败: %s err=%s" % (profile_id, e),
                driver_name="fp_local",
            ) from e

    # ============================================================ delete
    def delete(self, profile_ids: List[str]) -> int:
        ok = 0
        for pid in profile_ids:
            try:
                # FpBrowser 内部用 _api.delete_profile,adapter 直接调底层 client
                self._fp._api.delete_profile(pid)
                ok += 1
            except Exception as e:
                logger.warning("fp delete_profile 跳过 %s: %s", pid, e)
        return ok

    # ============================================================ query
    def query_started(self) -> List[str]:
        try:
            return [str(x) for x in (self._fp.list_open() or []) if x]
        except Exception as e:
            raise DriverError("fp list_open 失败: %s" % e, driver_name="fp_local") from e

    def query_all(self) -> List[Dict[str, Any]]:
        try:
            profiles = self._fp.list_browsers() or []
            return [self._profile_to_dict(p) for p in profiles]
        except Exception as e:
            raise DriverError("fp list_browsers 失败: %s" % e, driver_name="fp_local") from e

    def is_active(self, profile_id: str) -> bool:
        return profile_id in self.query_started()

    def get_port(self, profile_id: str) -> Optional[int]:
        """从 runtime 拉取真实 remote_debug_port。

        两种来源:
            1. profile 已 open → 重新调用 open_browser 拿 session.remote_debug_port
            2. 用 ``list_active_with_debug_port()`` 类型扩展(若 fp-manager 支持)
        """
        # 路径 1:open_browser 返回的 session 含 port(若已 open,这等价于 noop 拿回 session)
        try:
            session = self._fp.open_browser(profile_id)
            logger.debug(
                "[fp-adapter] get_port brid=%s → open_browser 返回 session=%s",
                profile_id,
                {"id": getattr(session, "browser_id", None), "remote_debug_port": getattr(session, "remote_debug_port", None), "debug_port": getattr(session, "debug_port", None)}
                if session else None,
            )
        except Exception as e:
            logger.debug("[fp-adapter] get_port brid=%s → open_browser 异常(忽略): %s", profile_id, e)
            session = None
        if session is not None:
            port = getattr(session, "remote_debug_port", None) or getattr(
                session, "debug_port", None
            )
            if port:
                logger.debug("[fp-adapter] get_port brid=%s → 路径1 命中 port=%s", profile_id, port)
                return int(port)

        # 路径 2:list_active_with_debug / sessions 列表
        for fn_name in ("list_active_with_debug_port", "list_sessions", "list_open_sessions"):
            fn = getattr(self._fp, fn_name, None)
            if callable(fn):
                try:
                    sessions = fn() or []
                    for s in sessions:
                        sid = str(
                            getattr(s, "browser_id", None)
                            or getattr(s, "profile_id", None)
                            or getattr(s, "id", None)
                            or ""
                        )
                        if sid == str(profile_id):
                            port = (
                                getattr(s, "remote_debug_port", None)
                                or getattr(s, "debug_port", None)
                            )
                            if port:
                                logger.debug("[fp-adapter] get_port brid=%s → 路径2(%s) 命中 port=%s", profile_id, fn_name, port)
                                return int(port)
                except Exception as e:  # noqa: BLE001
                    logger.debug("fp %s 失败: %s", fn_name, e)
        logger.debug("[fp-adapter] get_port brid=%s → 所有路径都未命中,返回 None", profile_id)
        return None

    # ============================================================ helpers
    @staticmethod
    def _profile_to_dict(profile: Any) -> Dict[str, Any]:
        """把 FpBrowser 返回的 profile 对象转成 dict,便于 manager 通用化处理。"""
        if isinstance(profile, dict):
            return dict(profile)
        out: Dict[str, Any] = {}
        for attr in ("id", "browser_id", "profile_id", "user_id", "name", "status", "created_at"):
            if hasattr(profile, attr):
                out[attr] = getattr(profile, attr)
        return out or {"id": str(profile)}
