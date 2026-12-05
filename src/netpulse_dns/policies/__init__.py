"""DNS backend selection policies."""
from .health_aware_rr import HealthAwareRoundRobinPolicy, NoHealthyBackendError
from .min_latency import MinLatencyPolicy
from .ewma_hysteresis import EWMASteadyPolicy
from .round_robin import RoundRobinPolicy


def create_policy(name: str, *, hysteresis_fraction: float = 0.10):
    if name == "p1":
        return RoundRobinPolicy()
    if name == "p2":
        return HealthAwareRoundRobinPolicy()
    if name == "p3":
        return MinLatencyPolicy()
    if name == "p4":
        return EWMASteadyPolicy(hysteresis_fraction=hysteresis_fraction)
    raise ValueError(f"Unsupported policy: {name}")


__all__ = ["RoundRobinPolicy", "HealthAwareRoundRobinPolicy", "MinLatencyPolicy", "EWMASteadyPolicy", "NoHealthyBackendError", "create_policy"]
