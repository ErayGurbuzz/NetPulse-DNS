"""TTL strategies are independent of backend selection."""
from dataclasses import dataclass
from statistics import mean, pstdev
from typing import Protocol

from .policies import Decision, SelectionContext


class TTLStrategy(Protocol):
    def ttl_for(self, ctx: SelectionContext, decision: Decision) -> int: ...


@dataclass(frozen=True)
class FixedTTL:
    seconds: int

    def ttl_for(self, ctx: SelectionContext, decision: Decision) -> int:
        return self.seconds


@dataclass(frozen=True)
class RuleTTL:
    short: int = 5
    long: int = 30

    def ttl_for(self, ctx: SelectionContext, decision: Decision) -> int:
        """Son dört tura göre seçilen sunucunun HTTP TTFB kararlılığını kontrol et."""
        if decision.backend_id is None:
            return self.short
        samples = [r.samples[decision.backend_id].measurement for r in ctx.rounds[-4:]]
        if len(samples) < 4 or any(not s.success or s.http_ttfb_ms is None for s in samples):
            return self.short
        readings = [s.http_ttfb_ms for s in samples]
        # 2 ms taban, çok küçük gecikmelerde göreli gürültünün gereksiz TTL değişimini sınırlar.
        return self.long if pstdev(readings) <= max(2.0, 0.10 * mean(readings)) else self.short


class DecisionTTL:
    def ttl_for(self, ctx: SelectionContext, decision: Decision) -> int:
        if decision.ttl is None:
            raise ValueError("Routing policy did not return a TTL")
        return decision.ttl
