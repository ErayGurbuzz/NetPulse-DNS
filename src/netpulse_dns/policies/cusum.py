"""P5: tamamlanmış turlardaki eşzamanlı HTTP TTFB farklarını biriktir."""
from collections import deque
from statistics import pstdev

from ..config import P5Settings
from ..prober import ProbeRound
from .interface import Decision, SelectionContext


def paired_gain(completed: ProbeRound, current: str, alternate: str) -> float | None:
    """Pozitif fark, aynı turda alternatifin daha hızlı olduğunu gösterir."""
    first, second = (completed.samples[key].measurement for key in (current, alternate))
    if first.success and second.success and first.http_ttfb_ms is not None and second.http_ttfb_ms is not None:
        return first.http_ttfb_ms - second.http_ttfb_ms
    return None


class CUSUMPolicy:
    def __init__(self, settings: P5Settings):
        self.settings = settings
        self._recent = deque(maxlen=8)
        self._current = None
        self._sums = {}
        self._evidence = {}
        self._reason = "initial"

    def observe(self, completed: ProbeRound) -> None:
        """Her alternatif için tek yönlü ve boyutsuz CUSUM değerini bir kez güncelle."""
        if self._recent and completed.round_id <= self._recent[-1].round_id:
            return
        eligible = {key: state.http_ttfb_ms for key, state in completed.snapshots.items()
                    if state.status == "UP" and state.http_ttfb_ms is not None}
        self._reason = "cusum_hold"
        self._evidence = {}
        current = self._current
        if current not in eligible:
            self._current = min(eligible, key=eligible.get) if eligible else None
            self._sums.clear()
            self._reason = "incumbent_unavailable" if current is not None else "initial"
        else:
            settings = self.settings
            sums = {}
            for alternate in eligible:
                if alternate == current:
                    continue
                gain = paired_gain(completed, current, alternate)
                past = [value for previous in self._recent
                        if (value := paired_gain(previous, current, alternate)) is not None]
                if gain is None or len(past) < settings.min_pairs:
                    continue
                # Güncel fark geçmiş varyansına katılmaz. Alt sınır sıfıra bölünmeyi engeller.
                scale = max(settings.scale_floor_ms, pstdev(past))
                z = max(-settings.clip, min(settings.clip, gain / scale))
                # C = max(0, C + z - k). Kırpma tek örneğin etkisini, k küçük sapmaları sınırlar.
                sums[alternate] = max(0.0, self._sums.get(alternate, 0.0) + z - settings.k)
                self._evidence[alternate] = {"gain_ms": gain, "scale_ms": scale, "z": z,
                                             "cumulative": sums[alternate]}
            self._sums = sums
            if sums:
                best = max(sums, key=sums.get)
                if sums[best] > settings.h:
                    self._current = best
                    self._sums.clear()
                    self._reason = "cusum_threshold"
        self._recent.append(completed)

    def select(self, ctx: SelectionContext) -> Decision:
        eligible = {b.id: state.http_ttfb_ms for b in ctx.candidates
                    if (state := ctx.snapshots.get(b.id)) is not None
                    and state.status == "UP" and not state.stale and state.http_ttfb_ms is not None}
        if not eligible:
            return Decision(None, reason="no_eligible_backend")
        if self._current not in eligible:
            return Decision(min(eligible, key=eligible.get), reason="fresh_backend_fallback")
        return Decision(self._current, reason=self._reason, meta={"alternatives": self._evidence})
