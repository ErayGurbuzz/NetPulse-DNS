"""P4: EWMA-smoothed TCP latency with fixed relative hysteresis."""
import logging
from threading import Lock
from typing import Mapping, Sequence

from netpulse_dns.config import Backend
from netpulse_dns.prober import BackendSnapshot
from .health_aware_rr import NoHealthyBackendError

logger = logging.getLogger("netpulse_dns.policies.p4")


class EWMASteadyPolicy:
    name = "p4_ewma_fixed_hysteresis"

    def __init__(self, hysteresis_fraction: float = 0.10, *, metric="tcp"):
        if not 0 <= hysteresis_fraction < 1:
            raise ValueError("hysteresis_fraction must be in [0, 1)")
        self.hysteresis_fraction = hysteresis_fraction
        self._field = "ewma_ttfb_ms" if metric == "ttfb" else "ewma_connect_ms"
        self._current_id: str | None = None
        # Aynı DNS adının sorguları bu politika örneğindeki son seçimi paylaşır.
        self._lock = Lock()

    def select(self, candidates: Sequence[Backend], health: Mapping[str, BackendSnapshot] | None = None) -> Backend:
        snapshots = health or {}
        eligible = [
            backend for backend in candidates
            if (state := snapshots.get(backend.id)) is not None
            and state.status == "UP"
            and getattr(state, self._field) is not None
        ]
        if not eligible:
            raise NoHealthyBackendError("No UP backend with measured EWMA latency is available")

        with self._lock:
            best = min(eligible, key=lambda b: getattr(snapshots[b.id], self._field))
            current = next((b for b in eligible if b.id == self._current_id), None)
            if current is None:
                previous_id = self._current_id
                self._current_id = best.id
                logger.info("selection_change policy=p4 from=%s to=%s reason=%s ewma_ms=%.3f",
                            previous_id or "none", best.id,
                            "incumbent_unavailable" if previous_id else "initial",
                            getattr(snapshots[best.id], self._field))
                return best

            incumbent_latency = getattr(snapshots[current.id], self._field)
            best_latency = getattr(snapshots[best.id], self._field)
            # Geçiş için adayın göreli EWMA iyileşmesi histerezis eşiğini aşmalıdır.
            if best.id != current.id and best_latency < incumbent_latency * (1 - self.hysteresis_fraction):
                self._current_id = best.id
                logger.info("selection_change policy=p4 from=%s to=%s reason=hysteresis "
                            "current_ewma_ms=%.3f next_ewma_ms=%.3f threshold=%.3f",
                            current.id, best.id, incumbent_latency, best_latency, self.hysteresis_fraction)
                return best
            return current
