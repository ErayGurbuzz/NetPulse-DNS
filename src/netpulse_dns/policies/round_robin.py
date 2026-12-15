"""P1: thread-safe round-robin without health-awareness."""
from threading import Lock
from typing import Sequence

from netpulse_dns.config import Backend


class RoundRobinPolicy:
    name = "round_robin"

    def __init__(self):
        self._position = 0
        self._lock = Lock()

    def select(self, candidates: Sequence[Backend], health=None) -> Backend:
        if not candidates:
            raise ValueError("At least one candidate backend is required")
        with self._lock:
            # Sayaç her sorguda ilerler. Mod işlemi listenin sonunda başa döner.
            backend = candidates[self._position % len(candidates)]
            self._position += 1
        return backend
