"""AdsPower / SunBrowser 默认 driver。

参考 SunBrowser / AdsPower 本地 HTTP API,常用端点:

    POST /api/v2/browser-profile/create/  -> 返回 data.profile_id
    GET  /api/v1/user/list               -> 返回 data.list(分页)
    GET  /api/v1/browser/local-active    -> 返回 data.list(已启动列表)
    POST /api/v1/browser/start           -> 返回 data.debug_port
    POST /api/v1/browser/stop            -> 关闭浏览器
    POST /api/v1/user/delete             -> 删除 profile
    GET  /api/v1/group/list              -> 返回 data.list(分组)

设计目标:

- 只依赖 ``requests`` + 标准库,无任何项目私有依赖
- BASE_URL / timeout / 分组名 / 指纹 seed 全部构造参数化
- 全部失败通过 ``fp_manager.exceptions.DriverError`` 上报
- 方法名严格与 ``AdsDriver`` Protocol 一致(create / open / close / delete / query_started / query_all / is_active)
"""

from __future__ import annotations

import logging
import random
import threading
import time
from typing import Any, Dict, List, Optional

from fp_manager.drivers.base import AdsDriver
from fp_manager.exceptions import DriverError

logger = logging.getLogger("fp_manager.ads_driver")

DEFAULT_BASE_URL = "http://127.0.0.1:50325"
DEFAULT_TIMEOUT_SECONDS = 60.0


class AdsLocalDriver(AdsDriver):
    """AdsPower / SunBrowser 本地 HTTP API 驱动的默认实现。

    用法::

        mgr = BrowserManager.create(kind="ads")                     # 用本地默认 base_url
        mgr = BrowserManager.create(
            kind="ads",
            driver=AdsLocalDriver(base_url="http://10.0.0.5:50325"),
        )

    行为契约:

        - ``create`` 成功返回 ``profile_id``(str),失败 ``raise DriverError``。
        - ``open`` 成功返回 ``debug_port``(int),失败 ``raise DriverError``。
        - ``close`` 返回 bool(API 返回成功 + 已停止)。
        - ``delete`` 返回成功删除数量(int)。
        - ``query_started`` 返回当前已打开 profile_id 列表(str)。
        - ``is_active`` 返回 bool(若底层 API 不可达且没有缓存列表,默认 True
          避免误杀,语义与原 ``ads_api.is_ads_browser_active`` 一致)。
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        group_name: str = "fp_manager",
        fingerprint_seed: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self._timeout = float(timeout)
        self._group_name = group_name
        self._fingerprint_seed = fingerprint_seed or {}
        self._health_lock = threading.Lock()
        self._health: Dict[str, Any] = {
            "consecutive_failures": 0,
            "last_error_type": "",
            "last_error_message": "",
            "last_failure_at": 0.0,
            "last_success_at": 0.0,
        }
        # 延迟导入,允许使用者自定义 HTTP 客户端
        try:
            import requests  # type: ignore
        except Exception as e:  # pragma: no cover
            raise DriverError(
                "AdsLocalDriver 需要 requests,请 pip install requests: %s" % e,
                driver_name="ads_local",
            ) from e
        self._requests = requests

    # ============================================================ health
    def get_health(self) -> Dict[str, Any]:
        with self._health_lock:
            return dict(self._health)

    def reset_health(self) -> None:
        with self._health_lock:
            self._health["consecutive_failures"] = 0
            self._health["last_error_type"] = ""
            self._health["last_error_message"] = ""
            self._health["last_failure_at"] = 0.0
            self._health["last_success_at"] = time.time()

    # ============================================================ http helpers
    def _request_json(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        retries: int = 1,
        retry_interval: float = 1.0,
    ) -> Dict[str, Any]:
        url = self._base_url + path
        attempts = max(1, int(retries or 1))
        last_payload: Dict[str, Any] = {}
        last_error_type = ""
        last_error_message = ""
        for attempt in range(attempts):
            try:
                if method.lower() == "get":
                    resp = self._requests.get(
                        url=url, params=params, timeout=self._timeout
                    )
                else:
                    resp = self._requests.post(
                        url=url, json=json_body, timeout=self._timeout
                    )
                try:
                    payload = resp.json()
                except Exception as e:
                    payload = {}
                    last_error_type = "parse"
                    last_error_message = "response not json: %s" % e
                if isinstance(payload, dict) and payload.get("code") in (0, "0"):
                    self._mark_success()
                    return payload
                if isinstance(payload, dict):
                    last_payload = payload
                    last_error_type = "business"
                    last_error_message = str(payload.get("msg") or "")
                else:
                    last_payload = {}
            except self._requests.exceptions.Timeout as e:
                last_payload = {}
                last_error_type = "timeout"
                last_error_message = str(e)
            except self._requests.exceptions.ConnectionError as e:
                last_payload = {}
                last_error_type = "connection"
                last_error_message = str(e)
            except self._requests.exceptions.RequestException as e:
                last_payload = {}
                last_error_type = "request"
                last_error_message = str(e)
            except Exception as e:  # noqa: BLE001
                last_payload = {}
                last_error_type = "exception"
                last_error_message = str(e)

            msg = str(last_payload.get("msg") or "") if isinstance(last_payload, dict) else ""
            if "Too many request per second" in msg and attempt < attempts - 1:
                last_error_type = "rate_limit"
                last_error_message = msg
                time.sleep(max(0.5, retry_interval) * (attempt + 1))
                continue
            if not last_payload and attempt < attempts - 1:
                time.sleep(max(0.5, retry_interval))
                continue
            break
        self._mark_failure(last_error_type or "empty", last_error_message or str(last_payload.get("msg") or ""))
        return last_payload

    def _mark_success(self) -> None:
        with self._health_lock:
            self._health["consecutive_failures"] = 0
            self._health["last_error_type"] = ""
            self._health["last_error_message"] = ""
            self._health["last_success_at"] = time.time()

    def _mark_failure(self, error_type: str, error_message: str) -> None:
        with self._health_lock:
            self._health["consecutive_failures"] += 1
            self._health["last_error_type"] = str(error_type or "")
            self._health["last_error_message"] = str(error_message or "")
            self._health["last_failure_at"] = time.time()

    # ============================================================ groups
    def _query_groups(self) -> Optional[str]:
        payload = self._request_json(
            "get", "/api/v1/group/list", retries=4, retry_interval=1.0
        )
        try:
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, dict):
                groups = data.get("list") or []
                for g in groups:
                    if not isinstance(g, dict):
                        continue
                    gid = g.get("group_id")
                    if gid:
                        return str(gid)
        except Exception as e:  # noqa: BLE001
            logger.debug("ads _query_groups 解析失败: %s", e)
        return None

    def _ensure_group(self) -> Optional[str]:
        gid = self._query_groups()
        if gid:
            return gid
        # 没有就创建一个
        try:
            payload = self._request_json(
                "post",
                "/api/v1/group/create",
                json_body={"group_name": self._group_name},
                retries=2,
                retry_interval=1.0,
            )
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, dict):
                gid = data.get("group_id") or data.get("id")
                if gid:
                    return str(gid)
        except Exception as e:  # noqa: BLE001
            logger.warning("ads _ensure_group create 失败: %s", e)
        # 兜底:再次查询
        return self._query_groups()

    # ============================================================ AdsDriver
    # ---- public:业务侧通过 manager.create() 间接调用 ----
    def create(self, proxy: Optional[Dict[str, Any]] = None) -> Optional[str]:
        """创建 profile 并打开,返回 profile_id。

        内部流程(全部走钩子,业务侧可覆写任一环节):
            1. _ensure_group()        -> 拿到 group_id
            2. _build_create_payload() -> 拼请求参数 dict
            3. _send_create_request()  -> 发 HTTP,拿 raw response
            4. _parse_create_response() -> 从 response 提取 profile_id

        失败 raise DriverError,成功返回 str。
        """
        group_id = self._ensure_group()
        if not group_id:
            self._mark_failure("data", "group_id missing")
            raise DriverError("ads create 失败: 没有可用的 group_id", driver_name="ads_local")

        proxy = proxy or {}
        fingerprint_config = self._build_fingerprint_config()
        payload = self._build_create_payload(proxy, group_id, fingerprint_config)
        response = self._send_create_request("/api/v2/browser-profile/create/", payload)
        profile_id = self._parse_create_response(response)
        if profile_id is None:
            self._mark_failure("data", "profile_id missing")
            raise DriverError(
                "ads create 失败: response 中无 profile_id (%s)"
                % (response.get("msg") if isinstance(response, dict) else ""),
                driver_name="ads_local",
            )
        return profile_id

    # ---- hook 1:构造指纹配置(seed + 随机) ----
    def _build_fingerprint_config(self) -> Dict[str, Any]:
        """构造 fingerprint_config dict。

        默认随机生成 hardware_concurrency / device_memory / media_devices_num。
        业务侧可在子类覆写,或通过构造参数 fingerprint_seed 注入固定值。
        """
        fp = dict(self._fingerprint_seed) if self._fingerprint_seed else {}
        fp.setdefault("do_not_track", "true")
        fp.setdefault(
            "random_ua",
            {
                "ua_system_version": ["Windows 10", "Windows 11"],
                "ua_browser": ["chrome"],
            },
        )
        fp.setdefault("hardware_concurrency", random.choice([2, 4, 6, 8, 16]))
        fp.setdefault("device_memory", random.choice([2, 4, 6, 8, 16, 32]))
        fp.setdefault(
            "media_devices_num",
            {
                "audioinput_num": str(random.randint(1, 9)),
                "videoinput_num": str(random.randint(1, 9)),
                "audiooutput_num": str(random.randint(1, 9)),
            },
        )
        return fp

    # ---- hook 2:构造完整请求 body ----
    def _build_create_payload(
        self,
        proxy: Dict[str, Any],
        group_id: str,
        fingerprint_config: Dict[str, Any],
    ) -> Dict[str, Any]:
        """构造 /api/v2/browser-profile/create/ 的完整请求 body。

        Args:
            proxy:        create() 传入的 proxy dict,可能含 host/port/username/password/no_proxy
            group_id:     已确认可用的 group_id
            fingerprint_config: _build_fingerprint_config() 产出的指纹配置 dict

        Returns:
            直接发给 AdsPower API 的完整 body dict

        业务侧覆写示例(加自定义内核)::

            def _build_create_payload(self, proxy, group_id, fp):
                body = super()._build_create_payload(proxy, group_id, fp)
                body["fingerprint_config"]["browser_kernel_config"] = {
                    "type": "chrome",
                    "version": "120",
                }
                return body
        """
        no_proxy = bool(proxy.get("no_proxy", False))
        if no_proxy:
            user_proxy_config = {
                "proxy_type": "noproxy",
                "proxy_host": "",
                "proxy_port": "",
                "proxy_user": "",
                "proxy_password": "",
                "proxy_soft": "other",
            }
        else:
            user_proxy_config = {
                "proxy_type": proxy.get("proxy_type", "http"),
                "proxy_host": proxy.get("host", ""),
                "proxy_port": proxy.get("port", ""),
                "proxy_user": proxy.get("username", ""),
                "proxy_password": proxy.get("password", ""),
                "proxy_soft": "other",
            }

        return {
            "name": self._group_name,
            "group_id": group_id,
            "country": "us",
            "user_proxy_config": user_proxy_config,
            "fingerprint_config": fingerprint_config,
        }

    # ---- hook 3:发 HTTP ----
    def _send_create_request(
        self,
        path: str,
        payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        """真正发 HTTP POST 到 AdsPower API。

        默认走 _request_json 重试逻辑。
        业务侧可覆写以改路径/改 HTTP 方法/换客户端::

            def _send_create_request(self, path, payload):
                # AdsPower v3 换了路径
                return self._request_json(
                    "post", "/api/v3/profiles",
                    json_body=payload, retries=4,
                )
        """
        return self._request_json(
            "post",
            path,
            json_body=payload,
            retries=4,
            retry_interval=1.0,
        )

    # ---- hook 4:解析响应 ----
    def _parse_create_response(self, payload: Dict[str, Any]) -> Optional[str]:
        """从 AdsPower 创建响应中提取 profile_id。

        Args:
            payload: _send_create_request 返回的完整 response dict

        Returns:
            profile_id str 或 None(解析失败)

        业务侧覆写示例(新版本字段名变化)::

            def _parse_create_response(self, payload):
                data = payload.get("data") or {}
                # v3 改成返回 data.uuid
                bid = data.get("uuid") or data.get("profile_id")
                return str(bid) if bid else None
        """
        try:
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, dict):
                profile_id = (
                    data.get("profile_id")
                    or data.get("user_id")
                    or data.get("id")
                )
                if profile_id:
                    return str(profile_id)
        except Exception as e:  # noqa: BLE001
            logger.debug("ads _parse_create_response 解析失败: %s", e)
        return None

    def open(self, profile_id: str) -> Optional[int]:
        if not profile_id:
            raise DriverError("ads open: profile_id 为空", driver_name="ads_local")
        payload = self._request_json(
            "get",
            "/api/v1/browser/start",
            params={"user_id": str(profile_id)},
            retries=4,
            retry_interval=1.0,
        )
        try:
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, dict):
                port = data.get("debug_port") or data.get("remote_debug_port")
                if port:
                    return int(port)
        except Exception as e:  # noqa: BLE001
            logger.debug("ads open 解析失败: %s", e)
        self._mark_failure("data", "debug_port missing")
        raise DriverError(
            "ads open 失败: response 中无 debug_port (%s)"
            % (payload.get("msg") if isinstance(payload, dict) else ""),
            driver_name="ads_local",
        )

    def close(self, profile_id: str) -> bool:
        if not profile_id:
            return False
        payload = self._request_json(
            "post",
            "/api/v1/browser/stop",
            json_body={"user_id": str(profile_id)},
            retries=2,
            retry_interval=1.0,
        )
        ok = isinstance(payload, dict) and payload.get("code") in (0, "0")
        if not ok:
            return False
        # 等待真正退出(最多 15s)
        return self._wait_stopped(str(profile_id), timeout_seconds=15.0, poll_interval=1.0)

    def close_force(self, profile_id: str) -> bool:
        # ads API 没有强制接口,退化为 close + wait
        try:
            return self.close(profile_id)
        except Exception as e:  # noqa: BLE001
            logger.warning("ads close_force 失败 %s: %s", profile_id, e)
            return False

    def delete(self, profile_ids: List[str]) -> int:
        ids = [str(x) for x in (profile_ids or []) if x]
        if not ids:
            return 0
        payload = self._request_json(
            "post",
            "/api/v1/user/delete",
            json_body={"user_ids": ids},
            retries=4,
            retry_interval=1.0,
        )
        ok = isinstance(payload, dict) and payload.get("code") in (0, "0")
        return len(ids) if ok else 0

    def query_started(self) -> List[str]:
        payload = self._request_json(
            "get", "/api/v1/browser/local-active", retries=5, retry_interval=1.0
        )
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return []
        items = data.get("list") or []
        result: List[str] = []
        for item in items:
            if isinstance(item, dict):
                bid = item.get("user_id") or item.get("id") or item.get("profile_id")
            else:
                bid = item
            if bid:
                result.append(str(bid))
        return result

    def query_all(self) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        page = 1
        page_size = 100
        max_pages = 50
        for _ in range(max_pages):
            payload = self._request_json(
                "get",
                "/api/v1/user/list",
                params={"page": page, "page_size": page_size},
                retries=3,
                retry_interval=1.0,
            )
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, dict):
                break
            items = data.get("list") or []
            if not items:
                break
            for item in items:
                if isinstance(item, dict):
                    result.append(dict(item))
            if len(items) < page_size:
                break
            page += 1
        return result

    def is_active(self, profile_id: str) -> bool:
        if not profile_id:
            return False
        try:
            started = self.query_started()
        except Exception:
            started = []
        # 与原 ads_api 一致:若底层 API 不可达且 started 为空,但 health 显示连续失败,
        # 则保守返回 True(避免误杀)
        if not started:
            health = self.get_health()
            if int(health.get("consecutive_failures") or 0) > 0:
                et = str(health.get("last_error_type") or "")
                if et in ("connection", "timeout", "request", "exception", "empty"):
                    return True
            return False
        return str(profile_id) in [str(x) for x in started]

    # ============================================================ wait helpers
    def _wait_stopped(
        self, profile_id: str, timeout_seconds: float, poll_interval: float
    ) -> bool:
        deadline = time.time() + max(1.0, timeout_seconds)
        while time.time() < deadline:
            try:
                if not self.is_active(profile_id):
                    return True
            except Exception:
                return True
            time.sleep(max(0.2, poll_interval))
        return not self.is_active(profile_id)
