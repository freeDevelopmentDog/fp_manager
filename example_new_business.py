# -*- coding: utf-8 -*-
"""
fp_manager - new business template.

This template proves you do NOT need to inherit any class to write a
new business. Every business-side file can be a "fresh" script that
only uses the public API exposed by fp_manager.

Three flavors are demonstrated below:

    EX1:  single-threaded synchronous  - the smallest possible script
    EX2:  context-manager style         - with-statement that auto-closes
    EX3:  multi-thread + DI injection   - business class accepts manager

In every case the business code:

    - imports nothing from fp_manager.drivers
    - imports nothing from fp_manager.managers.* direct files
    - never inherits, never overrides
    - only uses the public facade: BrowserManager / start_background_cleanup

Replace the "do_my_business(brid, port)" placeholder body with your real
code (Selenium/Playwright takeover, scraping, login flow, etc.).
"""

from __future__ import annotations

import os
import sys
import time
import threading
from typing import Any, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _repo_root not in sys.path:
    sys.path.insert(0, _repo_root)

# Public facade only - this is the entire import surface your business needs.
from fp_manager import (
    AbstractBrowserManager,  # only for type hints
    BrowserManager,
    start_background_cleanup,
    stop_background_cleanup,
)

# For demos we ship a local mock driver, so the file runs end-to-end without
# any fp-manager / ads / bit installation.  In your real business code, remove
# this line and just do ``BrowserManager.create(kind="fp")`` which will use the
# built-in FpLocalDriver automatically.
from fp_manager.drivers.base import FpDriver


class _DemoMockDriver(FpDriver):
    """In-process mock used only by this example file.

    Replace this with ``BrowserManager.create(kind="fp")`` in your real code.
    """

    _counter_lock = threading.Lock()
    _counter = 0

    def create(self, proxy=None):
        with _DemoMockDriver._counter_lock:
            _DemoMockDriver._counter += 1
            return f"demo-{_DemoMockDriver._counter}"

    def open(self, brid): return 18000 + int(brid.split("-")[-1])
    def close(self, brid): return True
    def close_force(self, brid): return True
    def delete(self, profile_ids): return len(profile_ids)
    def query_started(self): return []
    def query_all(self): return []
    def is_active(self, brid): return False
    def get_port(self, brid): return self.open(brid)


_demo_driver = _DemoMockDriver()


def make_manager() -> AbstractBrowserManager:
    """Build a manager using the in-process mock. In your project use::

        BrowserManager.create(kind="fp")
    """
    return BrowserManager.create(kind="fp", driver=_demo_driver)


# ============================================================
# BrowserSession: optional 15-line "with" wrapper around manager
# ============================================================

class BrowserSession:
    """A tiny context-manager that guarantees mgr.close() is called even
    if the body raises. Place this in your business project, not the framework.

    Usage:
        with BrowserSession(mgr, proxy=my_proxy) as (brid, port):
            ...  # if anything raises, the browser is still closed
    """

    def __init__(self, manager: AbstractBrowserManager, proxy: Optional[dict] = None):
        self._mgr = manager
        self._proxy = proxy
        self.brid: Optional[str] = None

    def __enter__(self) -> Tuple[str, Optional[int]]:
        self.brid = self._mgr.create(proxy=self._proxy)
        if not self.brid:
            raise RuntimeError("BrowserManager.create() returned None")
        return self.brid, self._mgr.get_port(self.brid)

    def __exit__(self, exc_type, exc, tb):
        if self.brid:
            try:
                self._mgr.close(self.brid)
            except Exception:  # noqa: BLE001 - never propagate from __exit__
                pass
        # Returning False (None) lets exceptions propagate normally.
        return False


# ============================================================
# EX 1: single-threaded synchronous (smallest script)
# ============================================================

def do_my_business(brid: str, port: Optional[int]) -> dict:
    """Replace this body with Selenium/Playwright takeover using ``port``.

    The mock below fakes ~50ms of "work" per item, returning a fake result
    so the demo runs end-to-end without any real browser / network.
    """
    time.sleep(0.05)
    return {"brid": brid, "port": port, "ok": True}


def ex1_sync_single():
    """EX 1: simplest possible flow - one task, one browser, manual close."""
    print("=" * 60)
    print("EX 1: single-threaded synchronous")
    print("=" * 60)

    # --- business code starts here (nothing above is business) ---
    mgr = make_manager()                       # in real code: BrowserManager.create(kind="fp")
    start_background_cleanup(interval_seconds=30)

    try:
        brid = mgr.create()
        port = mgr.get_port(brid)
        result = do_my_business(brid, port)
        print(f"  result = {result}")
    finally:
        if "brid" in locals() and brid:
            mgr.close(brid)
        stop_background_cleanup(timeout=5.0)
    print()


# ============================================================
# EX 2: context-manager style (auto-close on error)
# ============================================================

def ex2_with_context():
    """EX 2: with-statement guarantees close, even on exceptions."""
    print("=" * 60)
    print("EX 2: BrowserSession context manager")
    print("=" * 60)

    mgr = make_manager()
    start_background_cleanup(interval_seconds=30)

    try:
        # happy path
        with BrowserSession(mgr) as (brid, port):
            print(f"  happy path: brid={brid} port={port}")
            do_my_business(brid, port)

        # unhappy path: simulate a crash inside the business body
        try:
            with BrowserSession(mgr) as (brid, port):
                print(f"  raising inside: brid={brid} port={port}")
                raise ValueError("simulated business failure")
        except ValueError as e:
            print(f"  caught: {e}   (browser still auto-closed thanks to __exit__)")

    finally:
        stop_background_cleanup(timeout=5.0)
    print()


# ============================================================
# EX 3: multi-thread + business-class DI
# ============================================================

class MySheinScraper:
    """A 'business class' that receives its manager from outside via DI.

    Note: this class does NOT inherit from any BrowserManager class.
    It only imports AbstractBrowserManager for the type hint, nothing more.
    Real-life: replace ``do_my_business`` calls with Selenium/Playwright
    takeover that hits Shein / TPS / whatever target site.
    """

    def __init__(self, manager: AbstractBrowserManager, worker_id: str):
        self._mgr = manager
        self._worker_id = worker_id

    def scrape_one(self, item: Any) -> dict:
        with BrowserSession(self._mgr) as (brid, port):
            # business body — left intentionally minimal for the demo
            time.sleep(0.02)
            return {"worker": self._worker_id, "item": item, "brid": brid, "port": port}


def ex3_multithread_di():
    """EX 3: business class injected with the manager; workers own their brids."""
    print("=" * 60)
    print("EX 3: multi-thread + dependency injection")
    print("=" * 60)

    mgr = make_manager()
    start_background_cleanup(interval_seconds=30)

    # 5 workers x 3 items each = 15 results, brids managed independently per thread
    def worker(worker_id: str, items: list):
        scraper = MySheinScraper(mgr, worker_id)
        return [scraper.scrape_one(it) for it in items]

    threads = []
    results: list = []
    results_lock = threading.Lock()

    try:
        for i in range(1, 6):
            t = threading.Thread(
                target=lambda i=i: results.extend(worker(f"w{i}", [f"item-{i}-{j}" for j in range(3)])),
                name=f"business-worker-{i}",
            )
            t.start()
            threads.append(t)

        for t in threads:
            t.join()

        # unique brids prove each thread (== each with-block) got its own browser
        unique_brids = {r["brid"] for r in results}
        print(f"  total results = {len(results)}, unique brids = {len(unique_brids)}")
        for r in results[:3]:
            print(f"    {r}")
        print(f"    ... ({len(results) - 3} more)")

    finally:
        stop_background_cleanup(timeout=5.0)
    print()


# ============================================================
# main
# ============================================================

if __name__ == "__main__":
    # Hard time-budget: if anything hangs (e.g. FpLocalDriver waiting on a
    # remote API), give up gracefully instead of blocking forever.
    # Cross-platform alarm using a watchdog thread.
    import threading
    def _watchdog(timeout_s):
        time.sleep(timeout_s)
        print(f"HARD TIMEOUT ({timeout_s}s), aborting demo")
        os._exit(2)
    threading.Thread(target=_watchdog, args=(60,), daemon=True).start()

    ex1_sync_single()
    ex2_with_context()
    ex3_multithread_di()
    print("DONE.")
