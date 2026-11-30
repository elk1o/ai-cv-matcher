"""
Limits failed login attempts per client address (in memory, single process).
"""
import threading
import time

MAX_FAILED_ATTEMPTS = 5
WINDOW_SECONDS = 15 * 60
MAX_TRACKED_CLIENTS = 10_000  # memory cap: if it is exceeded, the table is cleared


class LoginLimiter:
    def __init__(self, max_failures=MAX_FAILED_ATTEMPTS, window_seconds=WINDOW_SECONDS):
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()  # sync endpoints run in a thread pool

    def _recent(self, client: str, now: float) -> list[float]:
        recent = [t for t in self._failures.get(client, []) if now - t < self.window_seconds]
        if recent:
            self._failures[client] = recent
        else:
            self._failures.pop(client, None)
        return recent

    def blocked_for(self, client: str, now: float | None = None) -> int:
        """Seconds the client must wait (0 if it can try)."""
        now = time.monotonic() if now is None else now
        with self._lock:
            recent = self._recent(client, now)
            if len(recent) < self.max_failures:
                return 0
            return max(1, int(self.window_seconds - (now - recent[0])) + 1)

    def record_failure(self, client: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            if len(self._failures) >= MAX_TRACKED_CLIENTS and client not in self._failures:
                self._failures.clear()
            self._recent(client, now)
            self._failures.setdefault(client, []).append(now)

    def reset(self, client: str) -> None:
        with self._lock:
            self._failures.pop(client, None)

    def clear(self) -> None:
        with self._lock:
            self._failures.clear()