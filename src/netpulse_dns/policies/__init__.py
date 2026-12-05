"""DNS backend selection policies."""
from .health_aware_rr import HealthAwareRoundRobinPolicy, NoHealthyBackendError
from .min_latency import MinLatencyPolicy
from .round_robin import RoundRobinPolicy


def create_policy(name: str):
    if name == "p1":
        return RoundRobinPolicy()
    if name == "p2":
        return HealthAwareRoundRobinPolicy()
    if name == "p3":
        return MinLatencyPolicy()
    raise ValueError(f"Unsupported policy: {name}")


__all__ = ["RoundRobinPolicy", "HealthAwareRoundRobinPolicy", "MinLatencyPolicy", "NoHealthyBackendError", "create_policy"]
