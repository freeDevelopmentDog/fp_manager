# -*- coding: utf-8 -*-
"""
fp_manager - multi-threaded template (10 browsers).

Demonstrates:
    1. Each thread gets its own manager instance (recommended pattern)
    2. Automatic proxy rotation across all 10 threads
    3. 3-second throttle between creates (anti-detection)
    4. Background cleanup daemon handles orphans

Real-world analogy:
    - Each thread = one scraping task (e.g. one name/email/address)
    - Each thread's manager = one fingerprint browser window
    - Proxy rotation = 10 different outbound IPs to avoid rate-limits
"""

from __future__ import annotations

import os
import sys
import logging
import threading
import time
import uuid
import queue
from dataclasses import dataclass

# Make fp_manager importable from repo root (local package, not pip-installed)
_repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _repo_root not in sys.path:
    sys.path.insert(0, _repo_root)

from fp_manager import BrowserManager, start_background_cleanup, stop_background_cleanup


# ============================================================
# Sample proxy pool - replace with your own provider
# ============================================================
@dataclass
class Proxy:
    host: str
    port: int
    username: str = ""
    password: str = ""

    def to_dict(self) -> dict:
        d = {"host": self.host, "port": self.port}
        if self.username:
            d["username"] = self.username
        if self.password:
            d["password"] = self.password
        return d


# 10 proxies (one per thread, round-robin)
PROXY_POOL = [
    Proxy("proxy1.example.com", 8000, "user1", "pass1"),
    Proxy("proxy2.example.com", 8000, "user2", "pass2"),
    Proxy("proxy3.example.com", 8000, "user3", "pass3"),
    Proxy("proxy4.example.com", 8000, "user4", "pass4"),
    Proxy("proxy5.example.com", 8000, "user5", "pass5"),
    Proxy("proxy6.example.com", 8000, "user6", "pass6"),
    Proxy("proxy7.example.com", 8000, "user7", "pass7"),
    Proxy("proxy8.example.com", 8000, "user8", "pass8"),
    Proxy("proxy9.example.com", 8000, "user9", "pass9"),
    Proxy("proxy10.example.com", 8000, "user10", "pass10"),
]


class ProxyRotator:
    """Thread-safe round-robin proxy pool."""

    def __init__(self, proxies: list[Proxy]):
        self._proxies = proxies
        self._idx = 0
        self._lock = threading.Lock()

    def next(self) -> Proxy:
        with self._lock:
            p = self._proxies[self._idx]
            self._idx = (self._idx + 1) % len(self._proxies)
            return p


# ============================================================
# Mock Ads driver (replace with real driver for production)
# ============================================================

class MockAdsDriver:
    def __init__(self):
        self._counter = 0
        self._running = {}

    def create(self, proxy=None):
        self._counter += 1
        brid = f"mock-ads-{self._counter}"
        self._running[brid] = True
        return brid

    def open(self, profile_id):
        return 18000 + self._counter

    def close(self, profile_id):
        self._running.pop(profile_id, None)
        return True

    def delete(self, profile_ids):
        return len(profile_ids)

    def query_started(self):
        return list(self._running.keys())

    def is_active(self, profile_id):
        return profile_id in self._running


# ============================================================
# Worker: each thread owns its own manager
# ============================================================

def run_worker(
    thread_id: int,
    task_data: list[str],
    rotator: ProxyRotator,
    results: list,
):
    """
    Each thread:
        1. Creates its OWN manager instance (isolation = safety)
        2. For each task: pick a proxy (rotating), create browser, do work, close
    """
    # IMPORTANT: each thread creates its own manager
    # (sharing one manager across threads is possible but not recommended)
    manager = BrowserManager.create(
        kind="ads",                    # or "fp" (built-in) or "bit"
        driver=MockAdsDriver(),
        auto_register_cleanup=True,    # daemon picks it up automatically
    )
    # 3-second throttle: at least 3s between consecutive creates in this thread
    manager.set_create_throttle(min_interval_seconds=3.0)

    proxy_url = rotator.next()
    logger.info(f"[worker {thread_id}] proxy={proxy_url.host}:{proxy_url.port}")

    for item in task_data:
        task_id = f"task-{thread_id}-{uuid.uuid4().hex[:6]}"
        try:
            # ---- 1) create a fingerprint browser with proxy ----
            brid = manager.create(proxy=proxy_url.to_dict())
            if not brid:
                results.append({
                    "task": task_id, "item": item,
                    "status": "create_failed", "brid": None,
                })
                continue

            # ---- 2) get debug_port (CDP / Selenium) ----
            debug_port = manager.get_port(brid)
            ws_endpoint = f"ws://127.0.0.1:{debug_port}"

            # ---- 3) (real work here) ----
            # from playwright.sync_api import sync_playwright
            # with sync_playwright() as p:
            #     browser = p.chromium.connect_over_cdp(ws_endpoint)
            #     page = browser.new_page()
            #     page.goto(f"https://example.com/?q={item}")
            #     # ... scrape ...
            #     browser.close()
            time.sleep(0.1)  # simulate work (remove in production)

            results.append({
                "task": task_id,
                "item": item,
                "status": "ok",
                "brid": brid,
                "ws_endpoint": ws_endpoint,
                "proxy": f"{proxy_url.host}:{proxy_url.port}",
            })

            # ---- 4) close ----
            manager.close(brid)

        except Exception as e:
            results.append({
                "task": task_id, "item": item,
                "status": "error", "error": str(e),
            })


# ============================================================
# Main: spawn 10 threads, monitor, clean up
# ============================================================

def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    global logger
    logger = logging.getLogger("multi_thread_demo")

    # ---- 1) start background cleanup (process-level) ----
    start_background_cleanup(interval_seconds=30.0)
    logger.info("Cleanup daemon started")

    try:
        # ---- 2) build 10 tasks (one per thread) ----
        NUM_THREADS = 10
        rotator = ProxyRotator(PROXY_POOL)
        tasks_per_thread = [
            [f"item-{thread_id}-{i}" for i in range(3)]  # 3 items per thread = 30 total
            for thread_id in range(1, NUM_THREADS + 1)
        ]

        results = []
        threads = []

        # ---- 3) spawn all 10 threads ----
        for thread_id, items in enumerate(tasks_per_thread, start=1):
            t = threading.Thread(
                target=run_worker,
                args=(thread_id, items, rotator, results),
                name=f"worker-{thread_id}",
            )
            threads.append(t)
            t.start()

        # ---- 4) wait for all to finish ----
        for t in threads:
            t.join()

        # ---- 5) summarize ----
        logger.info("=" * 60)
        logger.info("Done. %d results:", len(results))
        ok = sum(1 for r in results if r["status"] == "ok")
        logger.info("  OK: %d  /  Failed: %d", ok, len(results) - ok)
        logger.info("=" * 60)

        # Group by proxy for verification
        by_proxy = {}
        for r in results:
            if r["status"] == "ok":
                by_proxy.setdefault(r["proxy"], []).append(r["item"])
        for proxy, items in sorted(by_proxy.items()):
            logger.info("  proxy %s -> %d items", proxy, len(items))

    finally:
        # ---- 6) stop daemon ----
        ok = stop_background_cleanup(timeout=5.0)
        logger.info("Cleanup daemon stopped: %s", "success" if ok else "timeout")


if __name__ == "__main__":
    main()
