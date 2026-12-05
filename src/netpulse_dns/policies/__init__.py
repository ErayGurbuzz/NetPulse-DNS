"""DNS backend selection policies and their common runtime interface."""
from .health_aware_rr import HealthAwareRoundRobinPolicy, NoHealthyBackendError
from .min_latency import MinLatencyPolicy
from .ewma_hysteresis import EWMASteadyPolicy
from .round_robin import RoundRobinPolicy
from .interface import Decision, RoutingPolicy, SelectionContext


_REGISTRY = {
    "p1": (lambda h: RoundRobinPolicy(), "round_robin"),
    "p2": (lambda h: HealthAwareRoundRobinPolicy(), "healthy_round_robin"),
    "p3": (lambda h: MinLatencyPolicy(), "minimum_tcp_latency"),
    "p4": (lambda h: EWMASteadyPolicy(hysteresis_fraction=h), "ewma_hysteresis"),
}


def policy_names() -> tuple[str, ...]:
    return tuple(_REGISTRY)


def create_policy(name: str, *, hysteresis_fraction: float = 0.10):
    """Original policy API retained for existing tests and callers."""
    if name not in _REGISTRY:
        raise ValueError(f"Unsupported policy: {name}")
    return _REGISTRY[name][0](hysteresis_fraction)


class PolicyAdapter:
    """Expose existing algorithms through one decision contract."""

    def __init__(self, name: str, policy):
        self.name = name
        self._policy = policy

    def select(self, ctx: SelectionContext) -> Decision:
        try:
            backend = self._policy.select(ctx.candidates, ctx.snapshots)
        except NoHealthyBackendError:
            return Decision(None, reason="no_eligible_backend")
        return Decision(backend.id, reason=_REGISTRY[self.name][1])


def create_routing_policy(name: str, *, hysteresis_fraction: float = 0.10) -> RoutingPolicy:
    return PolicyAdapter(name, create_policy(name, hysteresis_fraction=hysteresis_fraction))


__all__ = ["RoundRobinPolicy", "HealthAwareRoundRobinPolicy", "MinLatencyPolicy",
           "EWMASteadyPolicy", "NoHealthyBackendError", "create_policy",
           "create_routing_policy", "policy_names", "Decision", "SelectionContext", "RoutingPolicy"]
