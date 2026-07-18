from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

from fp_manager.api.models import BrowserSession, CreateProfileRequest, ProxyConfig


class FpManagerError(RuntimeError):
    """Raised when fp-manager API returns code != 0."""

    def __init__(self, msg: str, code: int = -1, data: Any = None):
        super().__init__(msg)
        self.code = code
        self.data = data


class FpManagerClient:
    """ADS-style Python client for fp-manager local HTTP API."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:17890",
        api_key: str = "",
        timeout: float = 120.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip()
        self.timeout = timeout

    # ------------------------------------------------------------------ HTTP
    def _request(
        self,
        method: str,
        path: str,
        *,
        query: Optional[dict[str, Any]] = None,
        body: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        params = {k: str(v) for k, v in (query or {}).items() if v is not None}
        if self.api_key:
            params.setdefault("api_key", self.api_key)
        qs = urllib.parse.urlencode(params)
        url = f"{self.base_url}{path}"
        if qs:
            url = f"{url}?{qs}"

        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read().decode("utf-8"))
            except Exception:
                raise FpManagerError(f"HTTP {e.code}: {e.reason}") from e
        except urllib.error.URLError as e:
            raise FpManagerError(
                f"无法连接 fp-manager API ({self.base_url}): {e.reason}. "
                "请确认 fp-manager 已启动且设置里已启用本地 API。"
            ) from e

        code = int(payload.get("code", -1))
        msg = str(payload.get("msg", ""))
        data_obj = payload.get("data")
        if code != 0:
            if "token" in msg.lower() or "expired" in msg.lower() or code == 401:
                raise FpManagerError(
                    f"FP Manager Token 已过期或无效: {msg}\n"
                    "请打开 FP Manager GUI 重新扫码登录。",
                    code=code,
                    data=data_obj
                )
            raise FpManagerError(msg or "api error", code=code, data=data_obj)
        return data_obj if isinstance(data_obj, dict) else {"value": data_obj}

    def _get(self, path: str, **query: Any) -> dict[str, Any]:
        return self._request("GET", path, query=query or None)

    def _post(self, path: str, body: Optional[dict[str, Any]] = None, **query: Any) -> dict[str, Any]:
        return self._request("POST", path, query=query or None, body=body)

    # ------------------------------------------------------------------ API
    def ping(self) -> dict[str, Any]:
        """Health check."""
        return self._get("/api/v1/ping")

    def list_profiles(self) -> list[dict[str, Any]]:
        """List all browser profiles."""
        data = self._get("/api/v1/profile/list")
        return list(data.get("list") or [])

    def list_users(self) -> list[dict[str, Any]]:
        """ADS alias for list_profiles."""
        data = self._get("/api/v1/user/list")
        return list(data.get("list") or [])

    def create_profile(
        self,
        req: CreateProfileRequest | None = None,
        *,
        name: str = "New Profile",
        template: str = "",
        proxy: ProxyConfig | None = None,
        startup_url: str = "",
        remote_debug_port: int = 0,
        coherent_render: bool = False,
        notes: str = "",
    ) -> str:
        """Create a browser profile. Returns profile id (user_id)."""
        if req is None:
            req = CreateProfileRequest(
                name=name,
                template=template,
                proxy=proxy,
                startup_url=startup_url,
                remote_debug_port=remote_debug_port,
                coherent_render=coherent_render,
                notes=notes,
            )
        data = self._post("/api/v1/profile/create", body=req.to_api())
        return str(data.get("id") or data.get("userId") or "")

    def create_user(self, req: CreateProfileRequest, **kwargs: Any) -> str:
        """ADS alias for create_profile."""
        if kwargs:
            req = CreateProfileRequest(**{**req.__dict__, **kwargs})
        data = self._post("/api/v1/user/create", body=req.to_api())
        return str(data.get("id") or data.get("userId") or "")

    def delete_profile(self, profile_id: str) -> list[str]:
        """Stop (if running) and delete one profile."""
        data = self._post(
            "/api/v1/profile/delete",
            body={"user_ids": [profile_id]},
        )
        return list(data.get("deleted") or [])

    def delete_profiles(self, profile_ids: list[str]) -> list[str]:
        """Batch delete profiles."""
        data = self._post(
            "/api/v1/profile/delete",
            body={"user_ids": profile_ids},
        )
        return list(data.get("deleted") or [])

    def delete_user(self, user_id: str) -> list[str]:
        """ADS alias for delete_profile."""
        data = self._post("/api/v1/user/delete", body={"user_ids": [user_id]})
        return list(data.get("deleted") or [])

    def start_browser(self, profile_id: str) -> BrowserSession:
        """Launch Chrome for profile_id."""
        data = self._get("/api/v1/browser/start", user_id=profile_id)
        return BrowserSession.from_api(data)

    def stop_browser(self, profile_id: str) -> None:
        """Close Chrome for profile_id."""
        self._get("/api/v1/browser/stop", user_id=profile_id)

    def list_active(self) -> list[str]:
        """Profile ids currently running."""
        data = self._get("/api/v1/browser/active")
        return list(data.get("running") or [])

    def create_and_start(
        self,
        req: CreateProfileRequest | None = None,
        **kwargs: Any,
    ) -> BrowserSession:
        """Create profile then launch browser in one call."""
        profile_id = self.create_profile(req, **kwargs)
        return self.start_browser(profile_id)

    def create_tps_profile(
        self,
        name: str,
        proxy: ProxyConfig,
        remote_debug_port: int = 9222,
    ) -> str:
        """Shortcut: TruePeopleSearch template + proxy."""
        return self.create_profile(
            CreateProfileRequest(
                name=name,
                template="truepeoplesearch",
                proxy=proxy,
                remote_debug_port=remote_debug_port,
                coherent_render=True,
            )
        )
