# -*- coding: utf-8 -*-
"""
fp_manager - CDP takeover template.

This file demonstrates two ways to take over the browser after get_port():

    1. Playwright:      p.chromium.connect_over_cdp("http://127.0.0.1:<port>")
    2. raw websocket:   websocket-client connects to /json/version then sends
                        CDP commands

All three real fingerprint browsers (fp / ads / bit) expose a CDP port,
so the takeover logic below is identical for production use.

NOTE: For LOCAL testing only (no fp-manager / ads / bit required),
the included ``ChromiumDebugBridge`` driver spawns a real Chromium with
``--remote-debugging-port=<port>`` and registers cleanup so it gets
killed on manager.close(). This proves the full flow works.
"""

from __future__ import annotations

import os
import sys
import time
import json
import shutil
import socket
import subprocess
import threading
from typing import Any, Dict, List, Optional

# Force UTF-8 stdout (Windows cp1252 workaround)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _repo_root not in sys.path:
    sys.path.insert(0, _repo_root)

from fp_manager import (
    BrowserManager,
    start_background_cleanup,
    stop_background_cleanup,
)
from fp_manager.drivers.base import FpDriver


# ============================================================
# Self-spawned Chromium driver (LOCAL TEST ONLY)
# ============================================================

class ChromiumDebugBridge(FpDriver):
    """
    Spawn real Chromium with --remote-debugging-port=<port> per browser.

    LOCAL TEST substitute for fp/ads/bit. Implements FpDriver Protocol
    exactly like a real driver would, so the manager integration is
    identical to production.
    """

    def __init__(
        self,
        chrome_path: Optional[str] = None,
        user_data_root: Optional[str] = None,
        chrome_port_range: tuple = (18800, 18999),
    ):
        self._chrome = (
            chrome_path
            or shutil.which("chrome")
            or shutil.which("chromium")
            or shutil.which("google-chrome")
        )
        if not self._chrome and os.name == "nt":
            for c in (
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
            ):
                if os.path.exists(c):
                    self._chrome = c
                    break
        if not self._chrome:
            raise RuntimeError("Chromium not found. Set CHROME_PATH or install Chrome.")
        self._user_data_root = user_data_root or os.path.join(
            os.path.expanduser("~"), ".chromium_debug_bridge"
        )
        os.makedirs(self._user_data_root, exist_ok=True)
        self._port_start, self._port_end = chrome_port_range
        self._ports_lock = threading.Lock()
        self._used_ports: set = set()
        self._procs: Dict[str, subprocess.Popen] = {}
        self._lock = threading.Lock()

    def _alloc_port(self) -> int:
        with self._ports_lock:
            for p in range(self._port_start, self._port_end):
                if p in self._used_ports:
                    continue
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                try:
                    s.bind(("127.0.0.1", p))
                    s.close()
                except OSError:
                    continue
                self._used_ports.add(p)
                return p
            raise RuntimeError("no free port for chromium")

    def _wait_port(self, port: int, timeout: float = 15.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                s = socket.create_connection(("127.0.0.1", port), timeout=1.0)
                s.close()
                return True
            except OSError:
                time.sleep(0.2)
        return False

    # -------- FpDriver Protocol
    def create(self, proxy=None) -> Optional[str]:
        port = self._alloc_port()
        user_data_dir = os.path.join(self._user_data_root, f"profile_{port}")
        os.makedirs(user_data_dir, exist_ok=True)
        cmd = [
            self._chrome,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={user_data_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-sync",
            "--no-sandbox",
            "about:blank",
        ]
        if proxy:
            host = proxy.get("host") or proxy.get("ip")
            p = proxy.get("port")
            if host and p:
                # Chrome accepts --proxy-server among the args
                cmd.append(f"--proxy-server={host}:{p}")
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        except Exception as e:
            raise RuntimeError(f"spawn chrome failed: {e}")
        brid = f"cdp-{port}"
        if not self._wait_port(port):
            proc.kill()
            return None
        with self._lock:
            self._procs[brid] = proc
        return brid

    def open(self, profile_id):
        return self.get_port(profile_id)

    def close(self, profile_id):
        return self.close_force(profile_id)

    def close_force(self, profile_id):
        with self._lock:
            proc = self._procs.pop(profile_id, None)
        port = None
        if profile_id.startswith("cdp-"):
            try:
                port = int(profile_id.replace("cdp-", ""))
            except Exception:
                port = None
        if proc is None:
            return True
        try:
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
        except Exception:
            pass
        if port:
            with self._ports_lock:
                self._used_ports.discard(port)
        return True

    def delete(self, profile_ids):
        n = 0
        for pid in profile_ids:
            if self.close_force(pid):
                n += 1
        return n

    def query_started(self):
        with self._lock:
            return list(self._procs.keys())

    def query_all(self):
        out = []
        with self._lock:
            for brid, proc in self._procs.items():
                out.append({
                    "id": brid,
                    "status": "running" if proc.poll() is None else "stopped",
                })
        return out

    def is_active(self, profile_id):
        with self._lock:
            proc = self._procs.get(profile_id)
            return proc is not None and proc.poll() is None

    def get_port(self, profile_id):
        if not profile_id.startswith("cdp-"):
            return None
        try:
            return int(profile_id.replace("cdp-", ""))
        except Exception:
            return None


# ============================================================
# DEMO 1: Playwright takeover
# ============================================================

def demo_playwright(manager, brid):
    print()
    print("=== DEMO 1: Playwright take over CDP ===")
    debug_port = manager.get_port(brid)
    cdp_endpoint = f"http://127.0.0.1:{debug_port}"
    print(f"  [1] brid = {brid}")
    print(f"  [2] debug_port = {debug_port}    <-- get_port(brid) returns this")
    print(f"  [3] CDP endpoint = {cdp_endpoint}")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  playwright not installed (pip install playwright)")
        return None

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(cdp_endpoint)
        print(f"  [4] Playwright connected! contexts={len(browser.contexts)}")
        if browser.contexts:
            page = browser.contexts[0].new_page()
        else:
            page = browser.new_page()
        page.set_content("<h1>hello from fp_manager + Playwright</h1>")
        title = page.evaluate("() => document.querySelector('h1').textContent")
        print(f"  [5] Page rendered, h1 text = {title!r}")
        return browser


# ============================================================
# DEMO 2: raw CDP via websocket-client
# ============================================================

def demo_raw_cdp(manager, brid):
    print()
    print("=== DEMO 2: raw CDP via websocket-client ===")
    debug_port = manager.get_port(brid)
    print(f"  [1] debug_port = {debug_port}")

    try:
        import websocket  # pip install websocket-client
        import urllib.request
    except ImportError as e:
        print(f"  skip (pip install websocket-client): {e}")
        return

    with urllib.request.urlopen(
        f"http://127.0.0.1:{debug_port}/json/version", timeout=5
    ) as r:
        info = json.loads(r.read().decode())
    ws_url = info["webSocketDebuggerUrl"]
    print(f"  [2] ws URL = {ws_url}")

    ws = websocket.create_connection(ws_url, timeout=5)
    print("  [3] connected, sending 'Target.getTargets' CDP command")
    ws.send(json.dumps({"id": 1, "method": "Target.getTargets"}))
    resp = json.loads(ws.recv())
    targets = resp.get("result", {}).get("targetInfos", [])
    print(f"  [4] found {len(targets)} CDP target(s):")
    for t in targets[:3]:
        print(f"      - {t.get('type')}  {t.get('url')}")
    ws.close()


def find_chrome():
    for c in (
        os.environ.get("CHROME_PATH"),
        shutil.which("chrome"),
        shutil.which("chromium"),
        shutil.which("google-chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ):
        if c and os.path.exists(c):
            return c
    return None


def main():
    print("=" * 60)
    print("fp_manager - CDP takeover demo")
    print("=" * 60)

    chrome_path = find_chrome()
    if not chrome_path:
        print("No Chrome/Chromium found. Set CHROME_PATH env var.")
        print("Falling back to mock FpDriver.\n")
        run_with_mock()
        return

    print(f"[info] using chrome = {chrome_path}")
    print("Trying to spawn, please wait ...")
    try:
        bridge = ChromiumDebugBridge(chrome_path=chrome_path)
        manager = BrowserManager.create(kind="fp", driver=bridge)
        brid = manager.create()
        if not brid:
            print("Chrome spawned but couldn't be reached on CDP port.")
            print("Likely cause: chrome.exe is not actually Chromium (could be a")
            print("Windows sticker app with the same filename in this directory).")
            print("\nFalling back to mock FpDriver.\n")
            run_with_mock()
            return
        debug_port = manager.get_port(brid)
        print(f"\n[OK] created brid = {brid}  debug_port = {debug_port}\n")
        demo_playwright(manager, brid)
        demo_raw_cdp(manager, brid)
        manager.close(brid)
    except Exception as e:
        print(f"\nChrome spawn failed: {e}")
        print("Falling back to mock FpDriver.\n")
        run_with_mock()
    finally:
        try:
            stop_background_cleanup(timeout=5.0)
        except Exception:
            pass


def run_with_mock():
    print("\nUsing mock FpDriver (no Chrome required)")

    class MockFp(FpDriver):
        _port = 19222

        def create(self, proxy=None):
            import uuid
            self._id = f"mock-{uuid.uuid4().hex[:6]}"
            return self._id

        def open(self, p): return self._port
        def close(self, p): return True
        def close_force(self, p): return True
        def delete(self, pids): return len(pids)
        def query_started(self):
            return [self._id] if hasattr(self, "_id") else []
        def query_all(self):
            return [{"id": getattr(self, "_id", "x"), "status": "running"}]
        def is_active(self, p):
            return p == getattr(self, "_id", None)
        def get_port(self, p):
            return self._port if p == getattr(self, "_id", None) else None

    mgr = BrowserManager.create(kind="fp", driver=MockFp())
    start_background_cleanup(interval_seconds=30.0)
    try:
        brid = mgr.create()
        port = mgr.get_port(brid)
        print(f"  mocked get_port({brid!r}) = {port}")
        print(f"  -> ws://127.0.0.1:{port}  (this is your CDP endpoint)")
        print(f"  -> p.chromium.connect_over_cdp('http://127.0.0.1:{port}')")
        mgr.close(brid)
    finally:
        stop_background_cleanup(timeout=5.0)


if __name__ == "__main__":
    main()
