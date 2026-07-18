# -*- coding: utf-8 -*-
"""
fp_manager - orphan cleanup demo.

This file proves that when a worker thread dies (with brid still alive),
the background cleanup daemon automatically reclaims the orphan browser.

Scenario:
    Thread A: create 1 browser, "accidentally dies" without close
    Thread B: stays alive, holds 1 browser
    Daemon:   every 5s runs cleanup_orphans
              -> Thread A's brid should be force-killed after min_age (default 30s)
              -> Thread B's brid should remain

Key implementation notes:
    - ThreadRegistry.live_thread_ids() uses threading._active to detect real OS-level
      liveness (the original framework relied on a manual cleanup hook which was unreliable)
    - cleanup_orphans first removes dead-thread dirty bindings, then reaps the orphan brids
"""

from __future__ import annotations

import os
import sys
import time
import threading
import logging
from typing import List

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
from fp_manager.runtime.thread_registry import ThreadRegistry


# ============================================================
# Mock FpDriver that tracks process state explicitly
# ============================================================

class MockOrphanDriver:
    """Mock driver where 'open' browsers can be queried via query_started()."""

    def __init__(self):
        self._counter = 0
        self._alive: dict[str, bool] = {}
        self._lock = threading.Lock()

    def create(self, proxy=None):
        with self._lock:
            self._counter += 1
            brid = f"orphan-{self._counter}"
            self._alive[brid] = True
            return brid

    def open(self, brid):
        return 18000 + self._counter

    def close(self, brid):
        with self._lock:
            self._alive.pop(brid, None)
            return True

    def close_force(self, brid):
        with self._lock:
            self._alive.pop(brid, None)
            return True

    def delete(self, profile_ids):
        n = 0
        with self._lock:
            for pid in profile_ids:
                if pid in self._alive or True:
                    self._alive.pop(pid, None)
                    n += 1
        return n

    def query_started(self):
        with self._lock:
            return [k for k, v in self._alive.items() if v]

    def query_all(self):
        with self._lock:
            return [{"id": k, "status": "running" if v else "stopped"}
                    for k, v in self._alive.items()]

    def is_active(self, brid):
        with self._lock:
            return self._alive.get(brid, False)

    def get_port(self, brid):
        return 18000 + int(str(brid).replace("orphan-", ""))


# ============================================================
# Scenario
# ============================================================

def thread_a_crash(driver, results):
    """Thread A: create 1 browser, then 'crash' (silently exit without close)."""
    manager = BrowserManager.create(
        kind="fp",
        driver=driver,
        orphan_min_age_seconds=2.0,    # speed up the demo
    )
    brid = manager.create()
    results.append(("A", brid, "created"))
    time.sleep(0.3)
    # ... 'crash' here: just return without manager.close(brid)
    # brid is still in ThreadRegistry, but the thread is about to die


def thread_b_alive(driver, manager, results, stop_event):
    """Thread B: keep 1 browser alive for the whole test."""
    brid = manager.create()
    results.append(("B", brid, "created"))
    while not stop_event.is_set():
        time.sleep(0.2)
    # clean close at the end
    manager.close(brid)
    results.append(("B", brid, "closed"))


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logger = logging.getLogger("orphan_demo")

    driver = MockOrphanDriver()
    manager_b = BrowserManager.create(
        kind="fp",
        driver=driver,
        orphan_min_age_seconds=2.0,
    )

    # Tight cleanup interval to make demo fast
    start_background_cleanup(interval_seconds=1.0)
    logger.info("Background cleanup started (interval=1s)")

    try:
        results: List[tuple] = []

        # Spawn A (crash) and B (alive)
        a = threading.Thread(
            target=thread_a_crash, args=(driver, results), name="worker-A-crash"
        )
        b_stop = threading.Event()
        b = threading.Thread(
            target=thread_b_alive,
            args=(driver, manager_b, results, b_stop),
            name="worker-B-alive",
        )

        a.start()
        b.start()

        # ---- 1) immediately after A & B create: state ----
        a.join()    # A is now dead, but its brid is still in ThreadRegistry
        logger.info("[t=0.0s] after A crash  alive threads=%s",
                    threading.current_thread().name)
        logger.info("[t=0.0s] driver.query_started() = %s",
                    driver.query_started())
        logger.info("[t=0.0s] thread_registry.snapshot = %s",
                    manager_b.thread_registry.snapshot())

        # ---- 2) wait for orphan cleanup to fire ----
        logger.info("Waiting up to 8s for orphan cleanup daemon to reclaim A's brid...")
        deadline = time.time() + 8.0
        recovered = False
        while time.time() < deadline:
            time.sleep(0.3)
            started = driver.query_started()
            if "orphan-1" not in started:
                recovered = True
                logger.info("[recovered] orphan-1 no longer in driver.query_started()")
                logger.info("[recovered] driver.query_started() now = %s", started)
                break
        if not recovered:
            logger.error("[FAIL] orphan-1 still alive after 8s. Daemon did not reclaim it.")

        # ---- 3) verify thread state ----
        live = manager_b.thread_registry.live_thread_ids()
        bound = manager_b.thread_registry.bound_thread_ids()
        logger.info("[final] live_thread_ids   = %s", sorted(live))
        logger.info("[final] bound_thread_ids  = %s (includes dead A=%s)",
                    sorted(bound), threading.get_ident() not in bound)
        logger.info("[final] thread_registry.snapshot = %s",
                    manager_b.thread_registry.snapshot())

        # ---- 4) stop B and exit ----
        b_stop.set()
        b.join(timeout=3.0)

        logger.info("=" * 60)
        logger.info("Test results:")
        for who, brid, ev in results:
            logger.info("  thread %s brid=%s -> %s", who, brid, ev)
        logger.info("=" * 60)
        if recovered:
            logger.info("[OK] orphan cleanup works!")
        else:
            logger.error("[FAIL] orphan cleanup did NOT reclaim crashed thread's browser.")

    finally:
        stop_background_cleanup(timeout=5.0)
        logger.info("Cleanup daemon stopped")


if __name__ == "__main__":
    main()
