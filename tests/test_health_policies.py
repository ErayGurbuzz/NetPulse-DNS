import pytest

from netpulse_dns.config import Backend
from netpulse_dns.policies import HealthAwareRoundRobinPolicy, MinLatencyPolicy, NoHealthyBackendError
from netpulse_dns.prober import BackendSnapshot

BACKENDS = [Backend("A", "10.0.0.1"), Backend("B", "10.0.0.2"), Backend("C", "10.0.0.3")]


def test_p2_skips_down_and_round_robins_across_up():
    snapshots = {
        "A": BackendSnapshot("UP", 50.0),
        "B": BackendSnapshot("DOWN", 12.0),
        "C": BackendSnapshot("UP", 20.0),
    }
    policy = HealthAwareRoundRobinPolicy()
    assert [policy.select(BACKENDS, snapshots).id for _ in range(5)] == ["A", "C", "A", "C", "A"]


def test_p3_picks_lowest_tcp_connect_time_not_down():
    snapshots = {
        "A": BackendSnapshot("UP", 40.0),
        "B": BackendSnapshot("DOWN", 5.0),
        "C": BackendSnapshot("UP", 20.0),
    }
    assert MinLatencyPolicy().select(BACKENDS, snapshots).id == "C"


def test_p3_changes_when_latest_measurements_change():
    policy = MinLatencyPolicy()
    assert policy.select(BACKENDS, {"A": BackendSnapshot("UP", 40), "B": BackendSnapshot("UP", 45)}).id == "A"
    assert policy.select(BACKENDS, {"A": BackendSnapshot("UP", 55), "B": BackendSnapshot("UP", 42)}).id == "B"


@pytest.mark.parametrize("policy", [HealthAwareRoundRobinPolicy(), MinLatencyPolicy()])
def test_no_up_backend_raises(policy):
    with pytest.raises(NoHealthyBackendError):
        policy.select(BACKENDS, {"A": BackendSnapshot("DOWN", 12)})
