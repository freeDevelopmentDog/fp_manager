"""BitBrowser 默认 driver。

参考 BitBrowser 本地 HTTP API,常用端点:

    POST /browser/update        -> 创建或更新 profile,返回 data.id
    POST /browser/open          -> 启动,返回 data.http(从中取端口)
    POST /browser/close         -> 关闭窗口
    POST /browser/delete        -> 删除 profile
    POST /browser/list          -> 分页列出所有 profile,每条含 status 字段

设计目标:

- 只依赖 ``requests`` + 标准库,无任何项目私有依赖
- BASE_URL / timeout / 分页参数 / 指纹内核版本全部构造参数化
- 全部失败通过 ``fp_manager.exceptions.DriverError`` 上报
- 方法名严格与 ``BitDriver`` Protocol 一致(create / open / close / delete / query_all)
- ``create()`` 内部拆出 2 个可覆写钩子:``_build_create_payload()`` / ``_parse_create_response()``

(``is_active`` / ``query_started`` / ``get_port`` 在 BitBrowserManager 内部基于
``query_all`` 的 status 字段推导,driver 这里保持职责单一,只负责 HTTP 调用。)
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, List, Optional

from fp_manager.drivers.base import BitDriver
from fp_manager.exceptions import DriverError

logger = logging.getLogger("fp_manager.bit_driver")

DEFAULT_BASE_URL = "http://127.0.0.1:54345"
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_LIST_PAGE_SIZE = 100
DEFAULT_LIST_MAX_PAGES = 50


class BitLocalDriver(BitDriver):
    """BitBrowser 本地 HTTP API 驱动的默认实现。

    用法::

        mgr = BrowserManager.create(kind="bit")                     # 用本地默认 base_url
        mgr = BrowserManager.create(
            kind="bit",
            driver=BitLocalDriver(base_url="http://10.0.0.5:54345"),
        )

    proxy 字段约定(与原 ``createBrowserNew`` 一致):
        {"host": "...", "port": "...", "username": "...", "password": "...", "no_proxy": False}
        或 {"no_proxy": True} 表示不使用代理。
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        list_page_size: int = DEFAULT_LIST_PAGE_SIZE,
        list_max_pages: int = DEFAULT_LIST_MAX_PAGES,
        core_version: str = "148",
        default_name: str = "fp_manager",
    ) -> None:
        self._base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self._timeout = float(timeout)
        self._list_page_size = int(list_page_size)
        self._list_max_pages = int(list_max_pages)
        self._core_version = str(core_version)
        self._default_name = default_name
        try:
            import requests  # type: ignore
        except Exception as e:  # pragma: no cover
            raise DriverError(
                "BitLocalDriver 需要 requests,请 pip install requests: %s" % e,
                driver_name="bit_local",
            ) from e
        self._requests = requests

    # ============================================================ http helpers
    def _post(self, path: str, json_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = self._base_url + path
        try:
            resp = self._requests.post(
                url=url,
                data=json.dumps(json_data or {}),
                headers={"Content-Type": "application/json"},
                timeout=self._timeout,
            )
            return resp.json()
        except Exception as e:  # noqa: BLE001
            raise DriverError(
                "bit HTTP 请求失败 %s: %s" % (path, e), driver_name="bit_local"
            ) from e

    def _post_with_retry(
        self,
        path: str,
        json_data: Optional[Dict[str, Any]] = None,
        retries: int = 3,
        retry_interval: float = 1.0,
    ) -> Dict[str, Any]:
        last_error: Optional[Exception] = None
        for attempt in range(max(1, int(retries or 1))):
            try:
                payload = self._post(path, json_data)
                if isinstance(payload, dict):
                    return payload
                last_error = DriverError(
                    "bit %s 返回非 dict: %r" % (path, payload), driver_name="bit_local"
                )
            except Exception as e:  # noqa: BLE001
                last_error = e
            if attempt < max(1, int(retries or 1)) - 1:
                time.sleep(max(0.2, float(retry_interval or 0.2)))
        if last_error is not None:
            raise last_error
        return {}

    def _is_success(self, payload: Dict[str, Any]) -> bool:
        # BitBrowser 返回结构通常是 {"success": true, "data": {...}, "msg": "..."}
        if not isinstance(payload, dict):
            return False
        if "success" in payload:
            return bool(payload.get("success"))
        # 兜底:如果没 success 字段但有 data,也算成功
        return "data" in payload

    # ============================================================ BitDriver
    # ---- public:业务侧通过 manager.create() 间接调用 ----
    def create(self, proxy: Optional[Dict[str, Any]] = None) -> Optional[str]:
        """创建 profile 并打开,返回 profile_id。

        内部流程(全部走钩子,业务侧可覆写):
            1. _build_create_payload()   -> 拼请求参数 dict
            2. _post_with_retry()        -> 发 HTTP(走内置重试逻辑)
            3. _parse_create_response()   -> 从 response 提取 browser_id

        失败 raise DriverError,成功返回 str。
        """
        proxy = proxy or {}
        payload_dict = self._build_create_payload(proxy)
        try:
            response = self._post_with_retry("/browser/update", payload_dict, retries=3)
        except Exception as e:  # noqa: BLE001
            raise DriverError("bit create 失败: %s" % e, driver_name="bit_local") from e
        if not self._is_success(response):
            raise DriverError(
                "bit create 失败: success=False msg=%s" % response.get("msg"),
                driver_name="bit_local",
            )
        browser_id = self._parse_create_response(response)
        if browser_id is None:
            raise DriverError(
                "bit create 失败: response 中无 id", driver_name="bit_local",
            )
        return browser_id

    # ---- hook 1:构造完整请求 body ----
    def _build_create_payload(self, proxy: Dict[str, Any]) -> Dict[str, Any]:
        """构造 /browser/update 的完整请求 body。

        Args:
            proxy: create() 传入的 proxy dict

        Returns:
            直接发给 BitBrowser API 的完整 body dict

        业务侧覆写示例(加自定义内核)::

            def _build_create_payload(self, proxy):
                body = super()._build_create_payload(proxy)
                body["browserFingerPrint"]["coreVersion"] = "148"
                body["browserFingerPrint"]["extraConfig"] = {"cpu": "Intel i7"}
                return body
        """
        no_proxy = bool(proxy.get("no_proxy", False))
        json_data: Dict[str, Any] = {
            "name": self._default_name,
            "remark": "",
            "browserFingerPrint": {
                "coreVersion": self._core_version,
            },
        }
        if no_proxy:
            json_data.update(
                {
                    "proxyMethod": 2,
                    "proxyType": "noproxy",
                    "host": "",
                    "port": "",
                    "proxyUserName": "",
                    "proxyPassword": "",
                }
            )
        else:
            json_data.update(
                {
                    "proxyMethod": 2,
                    "proxyType": "http",
                    "host": str(proxy.get("host", "") or ""),
                    "port": str(proxy.get("port", "") or ""),
                    "proxyUserName": str(proxy.get("username", "") or ""),
                    "proxyPassword": str(proxy.get("password", "") or ""),
                }
            )
        return json_data

    # ---- hook 2:解析响应 ----
    def _parse_create_response(self, payload: Dict[str, Any]) -> Optional[str]:
        """从 BitBrowser 创建响应中提取 browser_id。

        Args:
            payload: _post_with_retry 返回的完整 response dict

        Returns:
            browser_id str 或 None(解析失败)

        业务侧覆写示例(新版本返回字段变化)::

            def _parse_create_response(self, payload):
                data = payload.get("data") or {}
                bid = data.get("seq") or data.get("id")
                return str(bid) if bid else None
        """
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return None
        browser_id = data.get("id") or data.get("seq")
        return str(browser_id) if browser_id else None

    def open(self, profile_id: str) -> Optional[int]:
        if not profile_id:
            raise DriverError("bit open: profile_id 为空", driver_name="bit_local")
        json_data = {"id": str(profile_id)}
        # 原 bit_api 是重试 3 次,内部失败返回 None
        payload = self._post_with_retry("/browser/open", json_data, retries=3)
        if not self._is_success(payload):
            logger.warning("bit open 失败: %s", payload.get("msg") if isinstance(payload, dict) else payload)
            raise DriverError(
                "bit open 失败: success=False msg=%s" % payload.get("msg"),
                driver_name="bit_local",
            )
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise DriverError(
                "bit open 失败: response 中无 data", driver_name="bit_local"
            )
        http_addr = data.get("http") or data.get("ws")
        if not http_addr:
            raise DriverError(
                "bit open 失败: response.data 中无 http/ws", driver_name="bit_local"
            )
        # data.http 形如 "127.0.0.1:12345",取端口
        try:
            port = int(str(http_addr).rsplit(":", 1)[-1])
        except Exception as e:  # noqa: BLE001
            raise DriverError(
                "bit open 失败: 无法从 %r 解析端口: %s" % (http_addr, e),
                driver_name="bit_local",
            ) from e
        return port

    def close(self, profile_id: str) -> bool:
        if not profile_id:
            return False
        try:
            payload = self._post_with_retry(
                "/browser/close", {"id": str(profile_id)}, retries=3
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("bit close 失败 %s: %s", profile_id, e)
            return False
        return self._is_success(payload)

    def close_force(self, profile_id: str) -> bool:
        # Bit 没有原生强制接口,与 close 相同
        return self.close(profile_id)

    def delete(self, profile_ids: List[str]) -> int:
        ok_count = 0
        for pid in profile_ids or []:
            if not pid:
                continue
            try:
                payload = self._post_with_retry(
                    "/browser/delete", {"id": str(pid)}, retries=3
                )
            except Exception as e:  # noqa: BLE001
                logger.warning("bit delete %s 失败: %s", pid, e)
                continue
            if self._is_success(payload):
                ok_count += 1
        return ok_count

    def query_all(self) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        for page in range(self._list_max_pages):
            page_list: Optional[List[Any]] = None
            try:
                payload = self._post_with_retry(
                    "/browser/list",
                    {"page": page, "pageSize": self._list_page_size},
                    retries=3,
                )
            except Exception as e:  # noqa: BLE001
                logger.warning("bit query_all 第 %d 页失败: %s", page, e)
                break
            if not isinstance(payload, dict):
                break
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, dict):
                page_list = data.get("list") or []
            else:
                page_list = []
            if not page_list:
                break
            for item in page_list:
                if isinstance(item, dict):
                    result.append(dict(item))
            if len(page_list) < self._list_page_size:
                break
        return result

    def is_api_reachable(self, retries: int = 1, retry_interval: float = 1.0) -> bool:
        attempts = max(1, int(retries or 1))
        for attempt in range(attempts):
            try:
                payload = self._post_with_retry(
                    "/browser/list",
                    {"page": 0, "pageSize": 1},
                    retries=1,
                    retry_interval=retry_interval,
                )
                if isinstance(payload, dict) and ("data" in payload or "success" in payload):
                    return True
            except Exception:
                pass
            if attempt < attempts - 1:
                time.sleep(max(0.2, float(retry_interval or 0.2)))
        return False
