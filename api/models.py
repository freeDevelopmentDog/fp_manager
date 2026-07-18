from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Optional


ProxyKind = Literal["none", "http", "https", "socks5"]


@dataclass
class ProxyConfig:
    kind: ProxyKind = "none"
    host: str = ""
    port: int = 0
    username: str = ""
    password: str = ""

    def to_api(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "host": self.host,
            "port": self.port,
            "username": self.username,
            "password": self.password,
        }

    @classmethod
    def http(
        cls,
        host: str,
        port: int,
        username: str = "",
        password: str = "",
    ) -> ProxyConfig:
        return cls(
            kind="http",
            host=host,
            port=port,
            username=username,
            password=password,
        )

    @classmethod
    def socks5(
        cls,
        host: str,
        port: int,
        username: str = "",
        password: str = "",
    ) -> ProxyConfig:
        return cls(
            kind="socks5",
            host=host,
            port=port,
            username=username,
            password=password,
        )


@dataclass
class CreateProfileRequest:
    name: str = "New Profile"
    template: str = ""
    proxy: Optional[ProxyConfig] = None
    startup_url: str = ""
    remote_debug_port: int = 0
    coherent_render: bool = False
    notes: str = ""

    def to_api(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "name": self.name,
            "startupUrl": self.startup_url,
            "remoteDebugPort": self.remote_debug_port,
            "coherentRender": self.coherent_render,
            "notes": self.notes,
        }
        if self.template:
            body["template"] = self.template
        if self.proxy is not None:
            body["proxy"] = self.proxy.to_api()
        return body


@dataclass
class BrowserSession:
    profile_id: str
    remote_debug_port: int = 0
    user_data_dir: str = ""
    geo_note: Optional[str] = None
    ws_puppeteer: str = ""
    ws_selenium: str = ""
    process_name: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def id(self) -> str:
        """browser_id / profile_id"""
        return self.profile_id

    @property
    def debug_port(self) -> int:
        return self.remote_debug_port

    @property
    def process(self) -> str:
        """Task Manager 进程名, e.g. k7m3n2p1_x8fk.exe"""
        return self.process_name

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> BrowserSession:
        ws = data.get("ws") or {}
        return cls(
            profile_id=str(data.get("profileId") or data.get("userId") or ""),
            remote_debug_port=int(data.get("remoteDebugPort") or 0),
            user_data_dir=str(data.get("userDataDir") or ""),
            geo_note=data.get("geoNote"),
            ws_puppeteer=str(ws.get("puppeteer") or ""),
            ws_selenium=str(ws.get("selenium") or ""),
            process_name=str(data.get("processName") or ""),
            raw=data,
        )
