"""P3: select the lowest most-recent successful TCP connect time among UP backends."""
from typing import Mapping, Sequence

from netpulse_dns.config import Backend
from netpulse_dns.prober import BackendSnapshot
from .health_aware_rr import NoHealthyBackendError


class MinLatencyPolicy:
    name = "p3_min_latency"

    def __init__(self, metric="tcp"):
        self._field = "http_ttfb_ms" if metric == "ttfb" else "tcp_connect_ms"

    def select(self, candidates: Sequence[Backend], health: Mapping[str, BackendSnapshot] | None = None) -> Backend:
        snapshots = health or {}
        eligible = [
            backend for backend in candidates
            if (state := snapshots.get(backend.id)) is not None
            and state.status == "UP"
            and getattr(state, self._field) is not None
        ]
        if not eligible:
            raise NoHealthyBackendError("No UP backend with measured latency is available")
        # Eşit sürelerde yapılandırmadaki sunucu sırası sonucu belirler.
        return min(eligible, key=lambda backend: getattr(snapshots[backend.id], self._field))
