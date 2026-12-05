"""P2: round-robin selection restricted to healthy (UP) backends."""
from typing import Mapping, Sequence

from netpulse_dns.config import Backend
from netpulse_dns.prober import BackendSnapshot
from .round_robin import RoundRobinPolicy


class NoHealthyBackendError(RuntimeError):
    """No eligible server for the selected health-aware policy."""


class HealthAwareRoundRobinPolicy:
    name = "p2_health_aware_rr"

    def __init__(self):
        self._round_robin = RoundRobinPolicy()

    def select(self, candidates: Sequence[Backend], health: Mapping[str, BackendSnapshot] | None = None) -> Backend:
        snapshots = health or {}
        eligible = [backend for backend in candidates if snapshots.get(backend.id, BackendSnapshot()).status == "UP"]
        if not eligible:
            raise NoHealthyBackendError("No UP backend is available")
        return self._round_robin.select(eligible)
