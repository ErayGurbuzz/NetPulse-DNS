"""DNS backend selection policies and their common runtime interface."""
from .health_aware_rr import HealthAwareRoundRobinPolicy, NoHealthyBackendError
from .min_latency import MinLatencyPolicy
from .ewma_hysteresis import EWMASteadyPolicy
from .round_robin import RoundRobinPolicy
from .interface import Decision, RoutingPolicy, SelectionContext
from .cusum import CUSUMPolicy
from .predictive import PredictivePolicy


_REGISTRY = {
    "p1": (lambda h, m: RoundRobinPolicy(), "round_robin"),
    "p2": (lambda h, m: HealthAwareRoundRobinPolicy(), "healthy_round_robin"),
    "p3": (lambda h, m: MinLatencyPolicy(m), "minimum_tcp_latency"),
    "p4": (lambda h, m: EWMASteadyPolicy(hysteresis_fraction=h, metric=m), "ewma_hysteresis"),
}


def policy_names() -> tuple[str, ...]:
    return (*_REGISTRY, "p5", "p6", "p6-v0")


def create_policy(name: str, *, hysteresis_fraction: float = 0.10, metric: str = "tcp"):
    """Original policy API retained for existing tests and callers."""
    if name not in _REGISTRY:
        raise ValueError(f"Unsupported policy: {name}")
    return _REGISTRY[name][0](hysteresis_fraction, metric)


class PolicyAdapter:
    """Expose existing algorithms through one decision contract."""

    def __init__(self, name: str, policy, *, reason=None):
        self.name = name
        self._reason = reason or _REGISTRY[name][1]
        self._policy = policy

    def select(self, ctx: SelectionContext) -> Decision:
        try:
            backend = self._policy.select(ctx.candidates, ctx.snapshots)
        except NoHealthyBackendError:
            return Decision(None, reason="no_eligible_backend")
        return Decision(backend.id, reason=self._reason)


def create_routing_policy(name: str, *, hysteresis_fraction: float = 0.10, metric: str = "tcp",
                          settings=None, fixed_ttl=None) -> RoutingPolicy:
    if name == "p5":
        from ..config import P5Settings
        return CUSUMPolicy(settings.p5 if settings is not None else P5Settings())
    if name in ("p6", "p6-v0"):
        from ..config import P6Settings, ProbeSettings
        probe = settings.probe if settings is not None else ProbeSettings()
        return PredictivePolicy(settings.p6 if settings is not None else P6Settings(),
                                probe.interval_seconds, probe.max_sample_age, fixed_ttl, use_uncertainty=name == "p6")
    policy = create_policy(name, hysteresis_fraction=hysteresis_fraction, metric=metric)
    reason = "minimum_http_ttfb" if name == "p3" and metric == "ttfb" else None
    return PolicyAdapter(name, policy, reason=reason)


__all__ = ["RoundRobinPolicy", "HealthAwareRoundRobinPolicy", "MinLatencyPolicy",
           "EWMASteadyPolicy", "NoHealthyBackendError", "create_policy",
           "create_routing_policy", "policy_names", "Decision", "SelectionContext", "RoutingPolicy"]
