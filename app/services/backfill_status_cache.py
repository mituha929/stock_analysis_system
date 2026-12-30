"""Small single-flight cache for expensive read-only dashboard snapshots."""
from collections import OrderedDict
from copy import deepcopy
import queue
import threading
import time


FORCED_REFRESH_COOLDOWN_SECONDS = 5
FAILURE_RETRY_SECONDS = 15


class BackfillStatusCache:
    def __init__(self, ttl_seconds=60, max_entries=12, *, clock=time.monotonic):
        if max_entries < 1:
            raise ValueError("max_entries must be positive")
        self.ttl_seconds, self.max_entries = ttl_seconds, max_entries
        self.clock = clock
        self.entries = OrderedDict()
        self.loading = set()
        self.condition = threading.Condition()
        self.loader_lock = threading.Lock()
        self.errors = OrderedDict()
        self.pending = queue.Queue(maxsize=max_entries)
        self.worker = None

    def peek(self, key, loader=None, force=False):
        """Read the saved snapshot immediately; only a supplied loader may queue work."""
        with self.condition:
            now = self.clock()
            entry = self.entries.get(key)
            age = now - entry[0] if entry is not None else 0.0
            if entry is not None:
                self.entries.move_to_end(key)
            failure = self.errors.get(key)
            due = entry is None or age >= self.ttl_seconds or (force and age >= FORCED_REFRESH_COOLDOWN_SECONDS)
            retry = failure is None or now - failure[0] >= FAILURE_RETRY_SECONDS
            if loader is not None and due and retry and key not in self.loading and len(self.loading) < self.max_entries:
                if self.worker is None or not self.worker.is_alive():
                    worker = threading.Thread(target=self._refresh, name="backfill-status-reader", daemon=True)
                    worker.start()
                    self.worker = worker
                self.loading.add(key)
                self.pending.put_nowait((key, loader))
            refreshing = key in self.loading
        return (deepcopy(entry[1]) if entry is not None else None,
                round(age, 3), refreshing, failure[1] if failure is not None else None)

    def _save_snapshot(self, key, value):
        # Store one owned copy before locking so peeks can still return during a refresh.
        saved = deepcopy(value)
        with self.condition:
            self.entries[key] = (self.clock(), saved)
            self.entries.move_to_end(key)
            self.errors.pop(key, None)
            if len(self.entries) > self.max_entries:
                self.entries.popitem(last=False)

    def _refresh(self):
        while True:
            try:
                key, loader = self.pending.get(timeout=30)
            except queue.Empty:
                with self.condition:
                    if self.pending.empty():
                        self.worker = None
                        return
                continue
            try:
                with self.loader_lock:
                    value = loader()
                    self._save_snapshot(key, value)
            except Exception as error:
                with self.condition:
                    # Keep only text, not a traceback retaining query buffers.
                    self.errors[key] = (self.clock(), str(error))
                    self.errors.move_to_end(key)
                    if len(self.errors) > self.max_entries:
                        self.errors.popitem(last=False)
            finally:
                with self.condition:
                    self.loading.remove(key)
                    self.condition.notify_all()
                self.pending.task_done()

    def get(self, key, loader):
        with self.condition:
            while True:
                if key not in self.loading:
                    entry = self.entries.get(key)
                    if entry is not None:
                        age = self.clock() - entry[0]
                        if age < self.ttl_seconds:
                            self.entries.move_to_end(key)
                            return deepcopy(entry[1]), round(age, 3), True
                    if len(self.loading) < self.max_entries:
                        self.loading.add(key)
                        break
                self.condition.wait()
        try:
            with self.loader_lock:
                value = loader()
                self._save_snapshot(key, value)
            return value, 0.0, False
        finally:
            with self.condition:
                self.loading.remove(key)
                self.condition.notify_all()
