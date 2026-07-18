from __future__ import annotations

import json
import logging
import subprocess
import sys
import uuid
from typing import Any, Mapping, Sequence, Union

from fp_manager.api.client import FpManagerClient
from fp_manager.api.models import BrowserSession, CreateProfileRequest, ProxyConfig

logger = logging.getLogger("fp_manager")

TPS_TEMPLATE = "truepeoplesearch"
TPS_STARTUP_URL = "https://www.truepeoplesearch.com/"
TPS_DEBUG_PORT = 9222

ProxyInput = Union[
    None,
    ProxyConfig,
    Mapping[str, Any],
    Sequence[Any],  # (host, port) or (host, port, user, pass)
    str,  # "host:port" or "host:port:user:pass"
]


def parse_proxy(proxy: ProxyInput, kind: str = "http") -> ProxyConfig | None:
    """把各种代理写法统一成 ProxyConfig。不传 / None = 无代理。

    Args:
        proxy: 代理配置，支持: ProxyConfig, dict, tuple, str, None
        kind: 代理类型，默认 "http"，可选 "http", "https", "socks5"
    """
    if proxy is None:
        return None
    if isinstance(proxy, ProxyConfig):
        return proxy if proxy.host else None
    if isinstance(proxy, str):
        parts = proxy.split(":")
        if len(parts) < 2:
            raise ValueError("代理字符串格式: host:port 或 host:port:user:pass")
        host, port_s, *rest = parts
        user = rest[0] if len(rest) > 0 else ""
        password = rest[1] if len(rest) > 1 else ""
        if kind == "socks5":
            return ProxyConfig.socks5(host, int(port_s), user, password)
        return ProxyConfig.http(host, int(port_s), user, password)
    if isinstance(proxy, Mapping):
        kind_from_proxy = str(proxy.get("kind") or proxy.get("type") or kind)
        host = str(proxy.get("host") or proxy.get("ip") or "")
        port = int(proxy.get("port") or 0)
        if not host or not port:
            return None
        user = str(proxy.get("username") or proxy.get("user") or "")
        password = str(proxy.get("password") or proxy.get("pass") or "")
        if kind_from_proxy == "socks5":
            return ProxyConfig.socks5(host, port, user, password)
        return ProxyConfig.http(host, port, user, password)
    if isinstance(proxy, Sequence) and not isinstance(proxy, (str, bytes)):
        if len(proxy) < 2:
            return None
        host = str(proxy[0])
        port = int(proxy[1])
        user = str(proxy[2]) if len(proxy) > 2 else ""
        password = str(proxy[3]) if len(proxy) > 3 else ""
        if kind == "socks5":
            return ProxyConfig.socks5(host, port, user, password)
        return ProxyConfig.http(host, port, user, password)
    raise TypeError(f"不支持的 proxy 类型: {type(proxy)}")


class FpBrowser:
    """极简封装 — 直接调用即可。

    Example::

        from fp_manager.api import FpBrowser

        fp = FpBrowser()

        # 只传代理（可选），创建并打开
        browser = fp.create_and_open(
            proxy=("us.rotgb.711proxy.com", 10000, "USER", "PASS")
        )
        print(browser.id, browser.debug_port)

        # 或分步
        bid = fp.create_browser(proxy=("host", 10000, "user", "pass"))
        browser = fp.open_browser(bid)
        fp.close_browser(bid)
        fp.delete_browser(bid)

        # TPS 专用
        tps = fp.create_and_open_tps(proxy=("host", 10000, "user", "pass"))
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:17890",
        api_key: str = "",
        timeout: float = 120.0,
        *,
        template: str = "",
        debug_port: int = 9222,
    ):
        self._api = FpManagerClient(base_url, api_key=api_key, timeout=timeout)
        self.template = template
        self.debug_port = debug_port
        self.logger = logger

    # ------------------------------------------------------------------ 创建
    def create_browser(
        self,
        proxy: ProxyInput = None,
        *,
        proxy_kind: str = "http",
        name: str = "",
    ) -> str:
        """创建浏览器配置。proxy 可选，支持:

        - None — 无代理
        - (host, port) 或 (host, port, user, pass)
        - {"host": "...", "port": 10000, "username": "...", "password": "..."}
        - "host:port:user:pass"

        proxy_kind 指定代理类型: "http", "https", "socks5"
        """
        proxy_cfg = parse_proxy(proxy, kind=proxy_kind)
        label = name or "Browser"
        short_uid = uuid.uuid4().hex[:6]
        req = CreateProfileRequest(
            name=f"{label}-{short_uid}",
            template=self.template,
            proxy=proxy_cfg,
            remote_debug_port=self.debug_port,
            coherent_render=True,
        )
        return self._api.create_profile(req)

    def _create_tps_request(
        self,
        proxy: ProxyInput,
        *,
        proxy_kind: str = "http",
        name: str = "",
        startup_url: str = "",
        debug_port: int = 0,
    ) -> CreateProfileRequest:
        return CreateProfileRequest(
            name=name or "TPS",
            template=TPS_TEMPLATE,
            proxy=parse_proxy(proxy, kind=proxy_kind),
            startup_url=startup_url or TPS_STARTUP_URL,
            remote_debug_port=debug_port,
            coherent_render=True,
            notes="TPS 专用: tps-helper 扩展 + coherent 指纹 + CDP",
        )

    def create_tps(
        self,
        proxy: ProxyInput = None,
        *,
        proxy_kind: str = "http",
        name: str = "TPS",
        startup_url: str = TPS_STARTUP_URL,
        debug_port: int = TPS_DEBUG_PORT,
    ) -> str:
        """创建 TruePeopleSearch 专用浏览器配置（不打开）。"""
        req = self._create_tps_request(
            proxy, proxy_kind=proxy_kind, name=name, startup_url=startup_url, debug_port=debug_port
        )
        return self._api.create_profile(req)

    def create_and_open_tps(
        self,
        proxy: ProxyInput = None,
        *,
        proxy_kind: str = "http",
        name: str = "TPS",
        startup_url: str = TPS_STARTUP_URL,
        debug_port: int = TPS_DEBUG_PORT,
    ) -> BrowserSession:
        """创建并打开 TPS 专用浏览器。最常用：只传 proxy 即可。"""
        browser_id = self.create_tps(
            proxy=proxy,
            proxy_kind=proxy_kind,
            name=name,
            startup_url=startup_url,
            debug_port=debug_port,
        )
        return self.open_browser(browser_id)

    def open_tps(self, browser_id: str) -> BrowserSession:
        """打开已创建的 TPS 浏览器（等同 open_browser）。"""
        return self.open_browser(browser_id)

    # ------------------------------------------------------------------ 打开 / 关闭
    def open_browser(self, browser_id: str) -> BrowserSession:
        """打开（启动）已创建的浏览器。已运行则幂等返回当前 session。"""
        try:
            active_ids = self._api.list_active() or []
        except Exception as e:
            logger.warning(f"[fp_manager] open_browser 查 active 失败: {e}")
            active_ids = []
        if str(browser_id) in {str(x) for x in active_ids}:
            logger.info(
                f"[fp_manager] open_browser 幂等命中: profile_id={browser_id} 已在运行"
            )
            return self._build_session_for_active_profile(browser_id)

        try:
            session = self._api.start_browser(browser_id)
            session.profile_id = browser_id
            return session
        except Exception as e:
            msg = str(e) or ''
            if not self._is_already_running_error(msg):
                raise
            logger.info(
                f"[fp_manager] open_browser 幂等兜底: profile_id={browser_id} 已在运行, msg={msg}"
            )
            return self._build_session_for_active_profile(browser_id)

    @staticmethod
    def _is_already_running_error(message: str) -> bool:
        msg = (message or '').lower()
        if not msg:
            return False
        keywords = ('already running', 'already run', 'is running', 'running', 'already started')
        return any(kw in msg for kw in keywords)

    def _build_session_for_active_profile(self, browser_id: str) -> BrowserSession:
        """从 list_profiles / list_active 拼出等价 BrowserSession。"""
        debug_port = int(getattr(self, 'debug_port', 0) or 0)
        user_data_dir = ''
        process_name = ''
        ws_puppeteer = ''
        ws_selenium = ''
        geo_note = None
        try:
            for prof in self._api.list_profiles() or []:
                if not isinstance(prof, dict):
                    continue
                prof_id = str(
                    prof.get('id')
                    or prof.get('userId')
                    or prof.get('user_id')
                    or prof.get('profileId')
                    or ''
                ).strip()
                if prof_id != str(browser_id):
                    continue
                debug_port = int(
                    prof.get('debug_port')
                    or prof.get('remoteDebugPort')
                    or prof.get('debugPort')
                    or debug_port
                )
                user_data_dir = str(
                    prof.get('user_data_dir')
                    or prof.get('userDataDir')
                    or ''
                )
                process_name = str(prof.get('processName') or prof.get('process_name') or '')
                geo_note = prof.get('geoNote') or prof.get('geo_note')
                ws = prof.get('ws') or {}
                if isinstance(ws, dict):
                    ws_puppeteer = str(ws.get('puppeteer') or '')
                    ws_selenium = str(ws.get('selenium') or '')
                break
        except Exception as e:
            logger.warning(f"[fp_manager] open_browser 幂等命中但读取 profile 元数据失败: {e}")
        return BrowserSession(
            profile_id=str(browser_id),
            remote_debug_port=debug_port,
            user_data_dir=user_data_dir,
            geo_note=geo_note,
            ws_puppeteer=ws_puppeteer,
            ws_selenium=ws_selenium,
            process_name=process_name,
        )

    def close_browser(self, browser_id: str) -> None:
        """关闭浏览器窗口（保留配置，可再次 open）。"""
        self._api.stop_browser(browser_id)

    def delete_browser(self, browser_id: str) -> None:
        """删除浏览器配置（会先关闭）。"""
        self._api.delete_profile(browser_id)

    # ------------------------------------------------------------------ 一键
    def create_and_open(
        self,
        proxy: ProxyInput = None,
        *,
        proxy_kind: str = "http",
        name: str = "",
    ) -> BrowserSession:
        """创建并立即打开。最常用：只传 proxy 即可。"""
        browser_id = self.create_browser(proxy=proxy, proxy_kind=proxy_kind, name=name)
        if not browser_id:
            return None
        return self.open_browser(browser_id)

    # ------------------------------------------------------------------ 查询
    def list_browsers(self) -> list[dict]:
        """所有浏览器配置列表。"""
        return self._api.list_profiles()

    def list_open(self) -> list[str]:
        """当前已打开的 browser id。"""
        return self._api.list_active()

    def list_open_short_timeout(self, timeout: float = 10.0) -> list[str]:
        """list_open 的短超时版本，用于 cleanup 等非关键路径。"""
        short_api = self._api.__class__(
            base_url=self._api.base_url, api_key=self._api.api_key, timeout=timeout
        )
        try:
            return short_api.list_active()
        except Exception as e:
            self.logger.warning(f"list_open_short_timeout 超时或失败: {e}")
            return []

    def list_browsers_short_timeout(self, timeout: float = 10.0) -> list[dict]:
        """list_browsers 的短超时版本，用于 cleanup 等非关键路径。"""
        short_api = self._api.__class__(
            base_url=self._api.base_url, api_key=self._api.api_key, timeout=timeout
        )
        try:
            return short_api.list_profiles()
        except Exception as e:
            self.logger.warning(f"list_browsers_short_timeout 超时或失败: {e}")
            return []

    def is_open(self, browser_id: str) -> bool:
        try:
            return browser_id in self.list_open_short_timeout()
        except Exception:
            return False

    def kill_by_process_name(self, process_name: str) -> None:
        """按进程名强杀浏览器（Windows taskkill /T 杀进程树）。"""
        name = process_name if process_name.lower().endswith(".exe") else f"{process_name}.exe"
        subprocess.run(
            ["taskkill", "/F", "/IM", name, "/T"],
            capture_output=True,
            check=False,
        )

    def kill_browser(self, browser_id: str) -> None:
        """按 profile id 强杀（匹配 `{id}_*.exe` 前缀的所有进程）。"""
        prefix = browser_id.lower()
        ps = (
            f"Get-CimInstance Win32_Process | "
            f"Where-Object {{ $_.Name -like '{prefix}_*.exe' }} | "
            f"ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            check=False,
        )

    def _find_chrome_pids_for_profile(self, browser_id: str) -> list[int]:
        """用 psutil 找到所有属于指定 profile 的 chrome.exe PID。"""
        try:
            import psutil
        except ImportError:
            subprocess.run([sys.executable, "-m", "pip", "install", "psutil", "-q"],
                          capture_output=True)
            try:
                import psutil
            except ImportError:
                return []

        profile_id_lower = browser_id.lower()
        pids = []
        for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
            try:
                proc_name = proc.info['name'].lower()
                if proc_name not in ('chrome.exe', 'fp-browser.exe'):
                    continue
                cmdline = proc.info['cmdline'] or []
                cmdline_str = ' '.join(cmdline).lower()
                if proc_name == 'chrome.exe' and profile_id_lower not in cmdline_str:
                    continue
                pids.append(proc.info['pid'])
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
            except Exception:
                continue
        return pids

    def force_kill_profile_chromes(self, browser_id: str) -> int:
        """精确杀死指定 profile 关联的所有 chrome.exe 进程。

        策略（解决 Chrome 被杀后 crashpad 自动重启的问题）：
        1. 先发 CDP Page.close 把所有页面关掉（触发 Chrome 的正常退出流程）。
        2. 等 0.5s 让 Chrome 的退出逻辑跑完。
        3. 再 taskkill /F /PID 杀主进程（/T 顺带杀子进程树）。
        4. 杀完后 psutil 验证是否还有同名 chrome.exe 进程，若有则重试一次。

        Returns: 杀死的进程数量。
        """
        import time as _time
        import threading

        killed = 0
        try:
            import psutil
        except ImportError:
            psutil = None

        if psutil is None:
            self.logger.warning("force_kill_profile_chromes 需要 psutil，正在安装...")
            subprocess.run(
                [sys.executable, "-m", "pip", "install", "psutil", "-q"],
                capture_output=True,
            )
            try:
                import psutil
            except ImportError:
                self.logger.error("psutil 安装失败，force-kill 跳过")
                return 0

        profile_id_lower = browser_id.lower()

        def _find_chrome_pids() -> list[int]:
            pids = []
            for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
                try:
                    proc_name = proc.info['name'].lower()
                    if proc_name not in ('chrome.exe', 'fp-browser.exe'):
                        continue
                    cmdline = proc.info['cmdline'] or []
                    cmdline_str = ' '.join(cmdline).lower()
                    if proc_name == 'chrome.exe' and profile_id_lower not in cmdline_str:
                        continue
                    pids.append(proc.info['pid'])
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    continue
                except Exception:
                    continue
            return pids

        # ---------- 1. CDP 预关闭 ----------
        debug_port = self.debug_port
        if debug_port:
            def _try_cdp_close():
                try:
                    import urllib.request
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{debug_port}/json",
                        timeout=3.0
                    ) as resp:
                        _ = json.loads(resp.read().decode())
                except Exception:
                    pass

            threading.Thread(target=_try_cdp_close, daemon=True).start()

        # ---------- 2. 等一小会让 CDP close 生效 ----------
        _time.sleep(0.3)

        # ---------- 3. 用 taskkill /F /PID 逐个杀主进程（/T 杀进程树） ----------
        pids_before = _find_chrome_pids()
        self.logger.info(
            f"force_kill_profile_chromes: 发现 {len(pids_before)} 个进程 "
            f"(profile={browser_id}) PIDs={pids_before}"
        )

        for pid in pids_before:
            ret = subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                check=False,
            )
            if ret.returncode == 0:
                killed += 1
                self.logger.info(f"taskkill 成功: PID={pid} (profile={browser_id})")
            else:
                stderr = ret.stderr.decode(errors='replace').strip()
                stdout = ret.stdout.decode(errors='replace').strip()
                self.logger.warning(
                    f"taskkill PID={pid} 返回 {ret.returncode}: stdout={stdout[:200]} stderr={stderr[:200]}"
                )

        # ---------- 4. 等 OS 回收进程 ----------
        _time.sleep(1.0)

        # ---------- 5. 验证：psutil 再次扫描，若还有则重试一次 ----------
        remaining = _find_chrome_pids()
        if remaining:
            self.logger.warning(
                f"force_kill 后仍有 {len(remaining)} 个进程存活，重试: PIDs={remaining}"
            )
            for pid in remaining:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True,
                    check=False,
                )
            _time.sleep(1.5)
            remaining2 = _find_chrome_pids()
            if remaining2:
                self.logger.warning(
                    f"重试 taskkill 后仍有进程存活，尝试 psutil.kill(): PIDs={remaining2}"
                )
                zombie_killed = 0
                for pid in remaining2:
                    try:
                        import psutil as _ps
                        _ps.Process(pid).kill()
                        zombie_killed += 1
                        self.logger.warning(f"psutil.kill zombie PID={pid} 成功")
                    except _ps.NoSuchProcess:
                        self.logger.info(f"psutil.kill PID={pid} — 进程已消失")
                    except _ps.AccessDenied:
                        self.logger.error(f"psutil.kill PID={pid} — 拒绝访问(需要管理员)")
                    except Exception as e:
                        self.logger.error(f"psutil.kill PID={pid} 失败: {e}")
                _time.sleep(1.0)
                remaining3 = _find_chrome_pids()
                if remaining3:
                    self.logger.error(
                        f"psutil.kill 后仍有进程存活: PIDs={remaining3} "
                        f"(profile={browser_id})，可能需要手动 taskkill 或重启系统"
                    )
                else:
                    self.logger.warning(f"psutil.kill 成功杀死 {zombie_killed} 个 zombie 进程")
                killed += zombie_killed
            else:
                killed += len(remaining)
        return killed

    def close_browser_force(
        self,
        browser_id: str,
        poll_confirm_seconds: float = 5.0,
        prefer_process_kill: bool = True,
    ) -> bool:
        """关闭浏览器：fast 进程级 kill → API 关闭 → polling 确认。"""
        import time as _time
        import threading

        killed = 0
        if prefer_process_kill:
            killed = self.force_kill_profile_chromes(browser_id)
            if killed > 0:
                self.logger.warning(
                    f"close_browser_force 优先 taskkill 杀死 {killed} 个 Chrome 进程: {browser_id}"
                )

        api_done = threading.Event()

        def _api_call():
            try:
                short_api = self._api.__class__(
                    base_url=self._api.base_url, api_key=self._api.api_key, timeout=3.0,
                )
                try:
                    short_api.stop_browser(browser_id)
                except Exception as e:
                    self.logger.debug(f"close_browser API 调用失败(忽略): {e}")
                try:
                    short_api.delete_profile(browser_id)
                except Exception as e:
                    self.logger.debug(f"delete_browser API 调用失败(忽略): {e}")
            except Exception as e:
                self.logger.warning(f"close_browser_force 异步 API 调用异常: {e}")
            finally:
                api_done.set()

        t = threading.Thread(target=_api_call, daemon=True)
        t.start()
        api_done.wait(timeout=3.0)

        start = _time.time()
        while _time.time() - start < min(poll_confirm_seconds, 2.0):
            try:
                short_api = self._api.__class__(
                    base_url=self._api.base_url, api_key=self._api.api_key, timeout=2.0,
                )
                active = short_api.list_active() or []
                if browser_id not in active:
                    self.logger.info(f"close_browser_force 已确认关闭: {browser_id}")
                    return True
            except Exception:
                break
            _time.sleep(0.3)

        if killed > 0:
            return True
        final_killed = self.force_kill_profile_chromes(browser_id)
        return final_killed > 0

    def delete_browser_force(
        self,
        browser_id: str,
        poll_confirm_seconds: float = 4.0,
        prefer_process_kill: bool = True,
    ) -> bool:
        """删除 profile：fast 进程级 kill → API 删除 → polling 确认。"""
        import time as _time
        import threading

        killed = 0
        if prefer_process_kill:
            killed = self.force_kill_profile_chromes(browser_id)
            if killed > 0:
                self.logger.warning(
                    f"delete_browser_force 优先 taskkill 杀死 {killed} 个 Chrome 进程: {browser_id}"
                )

        api_done = threading.Event()

        def _api_call():
            try:
                short_api = self._api.__class__(
                    base_url=self._api.base_url, api_key=self._api.api_key, timeout=3.0,
                )
                try:
                    short_api.delete_profile(browser_id)
                except Exception as e:
                    self.logger.debug(f"delete_profile API 调用失败(忽略): {e}")
            except Exception as e:
                self.logger.warning(f"delete_browser_force 异步 API 调用异常: {e}")
            finally:
                api_done.set()

        t = threading.Thread(target=_api_call, daemon=True)
        t.start()
        api_done.wait(timeout=3.0)

        deleted = False
        start = _time.time()
        while _time.time() - start < min(poll_confirm_seconds, 2.0):
            try:
                short_api = self._api.__class__(
                    base_url=self._api.base_url, api_key=self._api.api_key, timeout=2.0,
                )
                profiles = short_api.list_profiles() or []
                if not any(p.get('id') == browser_id or str(p.get('id')) == browser_id
                           for p in profiles):
                    deleted = True
                    break
            except Exception:
                break
            _time.sleep(0.3)

        final_killed = self.force_kill_profile_chromes(browser_id)
        if final_killed > 0:
            self.logger.warning(
                f"delete_browser_force 兜底 taskkill 杀死 {final_killed} 个 Chrome 进程: {browser_id}"
            )

        return deleted or killed > 0 or final_killed > 0

    def ping(self) -> dict:
        return self._api.ping()
