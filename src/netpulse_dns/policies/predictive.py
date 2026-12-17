"""P6: HTTP TTFB düzeyi ve belirsizliği ile sunucu ve TTL ikilisini seç."""
from dataclasses import dataclass
from math import sqrt

from ..config import P6Settings
from ..prober import ProbeRound
from .interface import Decision, SelectionContext

TTL_CANDIDATES = (5, 10, 15, 30)


@dataclass
class LevelEstimate:
    mean: float
    variance: float
    process: float
    updated_at: float
    last_ttfb: float
    last_success_at: float
    count: int = 1


class PredictivePolicy:
    def __init__(self, settings: P6Settings, interval: float, max_age: float, fixed_ttl: int | None = None,
                 *, use_uncertainty: bool = True):
        self.settings = settings
        self.interval = interval
        self.max_age = max_age
        self.ttls = (fixed_ttl,) if fixed_ttl is not None else TTL_CANDIDATES
        self.uncertainty_weight = settings.uncertainty_weight if use_uncertainty else 0.0
        self._levels: dict[str, LevelEstimate] = {}
        self._last_round = 0

    def observe(self, completed: ProbeRound) -> None:
        """Her sağlıklı sunucuya bir Kalman adımı uygula. Hatalı örnek yalnızca belirsizliği büyütür."""
        if completed.round_id <= self._last_round:
            return
        self._last_round = completed.round_id
        s = self.settings
        for key, sample in completed.samples.items():
            if completed.snapshots[key].status != "UP":
                self._levels.pop(key, None)
                continue
            estimate = self._levels.get(key)
            at = sample.finished_at
            value = sample.measurement.http_ttfb_ms if sample.measurement.success else None
            if estimate is not None and at - estimate.last_success_at >= self.max_age:
                self._levels.pop(key)
                estimate = None
            if estimate is None:
                if value is not None:
                    self._levels[key] = LevelEstimate(value, s.measurement_variance, s.process_floor, at, value, at)
                continue
            elapsed = max(0.0, at - estimate.updated_at)
            if value is not None:
                # Bağımsız iki ölçüm hatasının fark varyansı 2R. Kalan değişimden q (ms²/s) kestirilir.
                gap = max(self.interval / 2, at - estimate.last_success_at)
                motion = ((value - estimate.last_ttfb) ** 2 - 2 * s.measurement_variance) / gap
                observed_q = min(s.process_ceiling, max(s.process_floor, motion))
                estimate.process += s.process_alpha * (observed_q - estimate.process)
            # Düzey rastgele yürüyüşü, beklenen değeri koruyup P'ye q * Δt ekler.
            estimate.variance += estimate.process * elapsed
            if value is not None:
                gain = estimate.variance / (estimate.variance + s.measurement_variance)
                estimate.mean += gain * (value - estimate.mean)
                estimate.variance *= 1 - gain
                estimate.last_ttfb, estimate.last_success_at = value, at
                estimate.count += 1
            estimate.updated_at = at

    def select(self, ctx: SelectionContext) -> Decision:
        """Bütün uygun sunucu ve TTL çiftlerini aynı milisaniye ölçeğinde karşılaştır."""
        s = self.settings
        costs = []
        for backend in ctx.candidates:
            key = backend.id
            state = ctx.snapshots.get(key)
            if state is None or state.status != "UP" or state.stale or state.http_ttfb_ms is None:
                continue
            estimate = self._levels.get(key)
            if estimate is None or ctx.now - estimate.last_success_at >= self.max_age:
                continue
            # Son yüksek örnek ve ardışık hatalar bir risk göstergesi oluşturur (ms/s).
            rate = (s.failure_cost_rate * state.consecutive_failures +
                    s.degradation_weight * max(0.0, estimate.last_ttfb - estimate.mean) / self.interval)
            # Son örnekten sorguya kadar geçen zaman da açık çevrim tahminine eklenir.
            variance = estimate.variance + estimate.process * max(0.0, ctx.now - estimate.updated_at)
            for ttl in self.ttls:
                # Ufuk ortasında beklenen varyans P + qτ/2. Karekök ve diğer terimler ms cinsindendir.
                uncertainty = sqrt(variance + estimate.process * ttl / 2)
                risk = rate * ttl / 2
                dns_cost = s.query_cost_ms_seconds / ttl
                # V0 yalnız belirsizlik cezasını çıkarır. Risk, adaylar ve Kalman durumu aynıdır.
                uncertainty_cost = self.uncertainty_weight * uncertainty
                score = estimate.mean + uncertainty_cost + risk + dns_cost
                costs.append(dict(backend=key, ttl=ttl, mean_ms=estimate.mean,
                                  uncertainty_ms=uncertainty, variance_ms2=variance,
                                  process_ms2_per_s=estimate.process, risk_rate_ms_per_s=rate,
                                  risk_ms=risk, dns_cost_ms=dns_cost, cost_ms=score, samples=estimate.count,
                                  latest_ttfb_ms=state.http_ttfb_ms))
        if not costs:
            return Decision(None, reason="no_eligible_backend", meta={"candidates": costs})
        ready = [row for row in costs if row["samples"] >= s.min_samples]
        if ready:
            chosen = min(ready, key=lambda row: row["cost_ms"])
            reason = "minimum_cache_horizon_cost"
        else:
            # Başlangıçta gözlenen en hızlı sunucuyu ve izin verilen en kısa TTL'yi kullan.
            chosen = min(costs, key=lambda row: (row["latest_ttfb_ms"], row["ttl"]))
            reason = "short_ttl_warmup"
        return Decision(chosen["backend"], chosen["ttl"], reason, {"candidates": costs})
