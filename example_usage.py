# -*- coding: utf-8 -*-
"""
fp_manager usage template.

Scenario: new project scraping TruePeopleSearch by name.
Only 3 things matter:
    1. start_background_cleanup() - once per process
    2. BrowserManager.create()      - one manager per thread
    3. create -> get_port -> Playwright/Selenium -> close

This file also contains mock drivers for ads/bit so you can run the flow
without real fingerprint browsers.
"""

from __future__ import annotations

import os
import sys
import logging
import threading
import time
import uuid

# -- make fp_manager importable from repo root (local package, not pip-installed) --
_repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _repo_root not in sys.path:
    sys.path.insert(0, _repo_root)

from fp_manager import BrowserManager, start_background_cleanup, stop_background_cleanup


# ============================================================
# STEP 1: Choose browser type
# ============================================================
# Option A - fp (recommended, built-in default driver, no driver code needed):
#     manager = BrowserManager.create(kind="fp")
#
# Option B - ads:
#     # Write your own AdsDriver (see MyAdsDriver example below)
#     manager = BrowserManager.create(kind="ads", driver=MyAdsDriver())
#
# Option C - bit:
#     # Write your own BitDriver (see MyBitDriver example below)
#     manager = BrowserManager.create(kind="bit", driver=MyBitDriver())


# ============================================================
# Ads driver:use the built-in default (no code required)
# ============================================================
# from fp_manager import BrowserManager, AdsLocalDriver
#
# # 默认本地 AdsPower / SunBrowser (http://127.0.0.1:50325):
# mgr = BrowserManager.create(kind="ads")
#
# # 自定义 base_url 或指纹参数:
# mgr = BrowserManager.create(
#     kind="ads",
#     driver=AdsLocalDriver(base_url="http://10.0.0.5:50325"),
# )


# ============================================================
# 自定义 ads driver:只覆写钩子,不改框架代码
# ============================================================
# 推荐阅读:``fp_manager/drivers/default_ads_driver.py``
# 中的 create() 4 步流程和 3 个可覆写钩子方法。
#
# 场景 A:只想改指纹参数(内核/CPU/UA) -> 覆写 _build_create_payload
# 场景 B:AdsPower API 路径变了                -> 覆写 _send_create_request
# 场景 C:AdsPower 响应字段改名了               -> 覆写 _parse_create_response
# 场景 D:完全自定义创建流程                    -> 覆写 create 本身(全量重写)
#
# from typing import Any, Dict, Optional
# from fp_manager import BrowserManager, AdsLocalDriver
#
#
# class MyAdsDriver(AdsLocalDriver):
#     """场景 A:加自定义内核 + CPU + 自定义 UA"""
#     def _build_create_payload(self, proxy, group_id, fp):
#         body = super()._build_create_payload(proxy, group_id, fp)
#         body["fingerprint_config"].update({
#             "browser_kernel_config": {"type": "chrome", "version": "120"},
#             "hardware_concurrency": 8,
#             "cpu": "Intel Core i7-12700",
#         })
#         return body
#
#
# class AdsV3Driver(AdsLocalDriver):
#     """场景 B:AdsPower 升到 v3,接口路径变了"""
#     def _send_create_request(self, path, payload):
#         # v3 把 /api/v2/browser-profile/create/ 换成了 /api/v3/profiles
#         return self._request_json(
#             "post",
#             "/api/v3/profiles",
#             json_body=payload,
#             retries=4,
#             retry_interval=1.0,
#         )
#
#
# class AdsV3ParserDriver(AdsLocalDriver):
#     """场景 C:v3 返回 data.uuid 而不是 data.profile_id"""
#     def _parse_create_response(self, payload):
#         data = payload.get("data") or {}
#         bid = data.get("uuid") or data.get("profile_id")
#         return str(bid) if bid else None
#
#
# # 用法:选一个 driver 传入即可
# mgr = BrowserManager.create(kind="ads", driver=MyAdsDriver())


# ============================================================
# 自定义 bit driver:只覆写钩子,不改框架代码
# ============================================================
# BitLocalDriver.create() 内部拆出 2 个可覆写钩子:
#   _build_create_payload(proxy) -> dict
#   _parse_create_response(payload) -> Optional[str]
#
# from typing import Any, Dict, Optional
# from fp_manager import BrowserManager, BitLocalDriver
#
#
# class MyBitDriver(BitLocalDriver):
#     """加自定义内核参数"""
#     def _build_create_payload(self, proxy):
#         body = super()._build_create_payload(proxy)
#         body["browserFingerPrint"]["coreVersion"] = "148"
#         body["browserFingerPrint"]["extraConfig"] = {"cpu": "Intel i7"}
#         return body
#
# mgr = BrowserManager.create(kind="bit", driver=MyBitDriver())


# ============================================================
# Mock driver (run locally without real fingerprint browsers)
# ============================================================

class MockAdsDriver:
    """Mock AdsDriver for local testing - implements the same interface."""

    def __init__(self):
        self._counter = 0
        self._running = {}

    def create(self, proxy=None):
        self._counter += 1
        brid = f"mock-ads-{self._counter}"
        self._running[brid] = True
        return brid

    def open(self, profile_id):
        self._running[profile_id] = True
        return 18000 + self._counter

    def close(self, profile_id):
        self._running.pop(profile_id, None)
        return True

    def delete(self, profile_ids):
        n = sum(1 for p in profile_ids if p in self._running or True)
        return n

    def query_started(self):
        return list(self._running.keys())

    def is_active(self, profile_id):
        return profile_id in self._running


# ============================================================
# Business logic: multi-threaded TruePeopleSearch scraper
# ============================================================

def run_worker(thread_id: int, names: list[str], manager, results: list):
    """
    Per-thread workflow:
        1. create(proxy) -> brid
        2. get_port(brid) -> debug_port
        3. Connect Playwright/Selenium via CDP
        4. Do your scraping
        5. close(brid)
    """
    for name in names:
        task_id = f"task-{thread_id}-{uuid.uuid4().hex[:6]}"
        try:
            # --- create a browser profile ---
            proxy = {
                "host": "proxy.example.com",
                "port": 12345,
                "username": "user",
                "password": "pass",
            }
            brid = manager.create(proxy=proxy)
            if not brid:
                results.append({
                    "task": task_id, "name": name,
                    "status": "create_failed", "brid": None,
                })
                continue

            # --- get debug_port for Playwright / Selenium CDP ---
            debug_port = manager.get_port(brid)
            ws_endpoint = f"ws://127.0.0.1:{debug_port}"

            results.append({
                "task": task_id,
                "name": name,
                "status": "ok",
                "brid": brid,
                "debug_port": debug_port,
                "ws_endpoint": ws_endpoint,
            })

            # --- Playwright integration example ---
            # from playwright.sync_api import sync_playwright
            # with sync_playwright() as p:
            #     browser = p.chromium.connect_over_cdp(ws_endpoint)
            #     page = browser.new_page()
            #     page.goto(f"https://www.truepeoplesearch.com/?name={name}")
            #     # ... scrape page ...
            #     browser.close()

            # --- Selenium integration example ---
            # from selenium.webdriver.chrome.webdriver import WebDriver
            # from selenium.webdriver.chrome.options import Options
            # options = Options()
            # options.add_experimental_option("debuggerAddress", f"127.0.0.1:{debug_port}")
            # driver = WebDriver(options=options)
            # driver.get(f"https://www.truepeoplesearch.com/?name={name}")
            # # ... scrape page ...
            # driver.quit()

            # --- done, close the browser ---
            manager.close(brid)

        except Exception as e:
            results.append({
                "task": task_id, "name": name,
                "status": "error", "error": str(e),
            })


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logger = logging.getLogger("tps_example")

    # ========================================================
    # STEP 2: Create manager
    # ========================================================
    # -- fp (recommended: no driver code needed) --
    # manager = BrowserManager.create(kind="fp")

    # -- ads (needs your own driver) --
    manager = BrowserManager.create(kind="ads", driver=MockAdsDriver())

    # -- bit (needs your own driver) --
    # manager = BrowserManager.create(kind="bit", driver=MyBitDriver())

    # Rate-limit: at least 3s between creates (fingerprint browser anti-detection)
    manager.set_create_throttle(min_interval_seconds=3.0)

    # ========================================================
    # STEP 3: Start background cleanup daemon (once per process)
    # ========================================================
    cleanup_thread = start_background_cleanup(interval_seconds=30.0)
    logger.info("Background cleanup thread started (daemon=%s)", cleanup_thread.daemon)

    try:
        # ========================================================
        # STEP 4: Multi-threaded scraping
        # ========================================================
        names_a = ["Alice Johnson", "Bob Smith", "Charlie Brown"]
        names_b = ["Diana Prince", "Eve Wilson", "Frank Miller"]

        results = []
        threads = []

        for i, names in enumerate([names_a, names_b], start=1):
            t = threading.Thread(
                target=run_worker,
                args=(i, names, manager, results),
                name=f"worker-{i}",
            )
            threads.append(t)
            t.start()
            time.sleep(0.5)  # stagger starts to trigger throttle

        for t in threads:
            t.join()

        # ========================================================
        # STEP 5: Summarize results
        # ========================================================
        logger.info("=" * 50)
        logger.info("Done. %d results:", len(results))
        ok_count = sum(1 for r in results if r["status"] == "ok")
        logger.info("  OK: %d  /  Failed: %d", ok_count, len(results) - ok_count)
        for r in results:
            if r["status"] == "ok":
                logger.info(
                    "  [%s] %s -> brid=%s port=%s ws=%s",
                    r["task"], r["name"], r["brid"], r["debug_port"], r["ws_endpoint"],
                )
            else:
                logger.warning(
                    "  [%s] %s -> status=%s error=%s",
                    r["task"], r["name"], r["status"], r.get("error"),
                )

        # ========================================================
        # Query manager state
        # ========================================================
        started = manager.query_started()
        logger.info("=" * 50)
        logger.info("Running profiles now: %d  -> %s", len(started), started)

    finally:
        # ========================================================
        # STEP 6: Stop cleanup daemon on exit
        # ========================================================
        ok = stop_background_cleanup(timeout=5.0)
        logger.info("Cleanup thread stopped: %s", "success" if ok else "timeout")


if __name__ == "__main__":
    main()
