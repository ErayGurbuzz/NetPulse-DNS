"""P4 EWMA update cadence, hysteresis decisions, and DNS integration."""
import pytest
from netpulse_dns.config import Backend, P4Settings, ProbeSettings, Settings
from netpulse_dns.policies import EWMASteadyPolicy, NoHealthyBackendError
from netpulse_dns.prober import BackendSnapshot, ProbeMeasurement, ProbeMonitor

BACKENDS = (Backend("A", "10.0.0.1"), Backend("B", "10.0.0.2"))


def states(a=50.0, b=48.0, a_status="UP", b_status="UP"):
    return {"A": BackendSnapshot(status=a_status, ewma_connect_ms=a),
            "B": BackendSnapshot(status=b_status, ewma_connect_ms=b)}


def test_fixed_hysteresis_blocks_small_improvement_but_allows_large_improvement():
    policy = EWMASteadyPolicy(0.10)
    assert policy.select(BACKENDS, states(a=50, b=60)).id == "A"
    assert policy.select(BACKENDS, states(a=50, b=48)).id == "A"
    assert policy.select(BACKENDS, states(a=50, b=45)).id == "A"  # strictly below 45 required
    assert policy.select(BACKENDS, states(a=50, b=44)).id == "B"
    assert policy.select(BACKENDS, states(a=48, b=44)).id == "B"


def test_down_incumbent_bypasses_hysteresis():
    policy = EWMASteadyPolicy(0.25)
    assert policy.select(BACKENDS, states(a=10, b=11)).id == "A"
    assert policy.select(BACKENDS, states(a=10, b=11, a_status="DOWN")).id == "B"


def test_no_valid_measurements_returns_failure():
    with pytest.raises(NoHealthyBackendError):
        EWMASteadyPolicy().select(BACKENDS, {"A": BackendSnapshot("UP", 10)})


def test_ewma_updates_on_probes_not_dns_queries():
    measurements = iter([ProbeMeasurement(True, 40), ProbeMeasurement(True, 100), ProbeMeasurement(True, 70)])
    settings = Settings(name="app.lab.test", bind="127.0.0.1", port=1053, ttl=5,
                        backends=(BACKENDS[0],), policy="p4", p4=P4Settings(alpha=0.3))
    monitor = ProbeMonitor(settings, checker=lambda b, s: next(measurements))
    monitor.run_once()
    assert monitor.snapshot()["A"].ewma_connect_ms == pytest.approx(40)
    policy = EWMASteadyPolicy()
    for _ in range(20):
        policy.select(settings.backends, monitor.snapshot())
    assert monitor.snapshot()["A"].ewma_connect_ms == pytest.approx(40)
    monitor.run_once()
    assert monitor.snapshot()["A"].ewma_connect_ms == pytest.approx(58)
    monitor.run_once()
    assert monitor.snapshot()["A"].ewma_connect_ms == pytest.approx(61.6)


def test_ewma_keeps_value_on_transient_failure_and_resets_on_recovery():
    readings = iter([ProbeMeasurement(True, 10), ProbeMeasurement(True, 20),
                     ProbeMeasurement(False), ProbeMeasurement(False),
                     ProbeMeasurement(True, 100), ProbeMeasurement(True, 100)])
    settings = Settings(name="app.lab.test", bind="127.0.0.1", port=1053, ttl=5,
                        backends=(BACKENDS[0],), policy="p4",
                        probe=ProbeSettings(k_fail=2, k_rise=2))
    monitor = ProbeMonitor(settings, checker=lambda b, s: next(readings))
    for _ in range(2): monitor.run_once()
    assert monitor.snapshot()["A"].ewma_connect_ms == pytest.approx(13)
    monitor.run_once()
    assert monitor.snapshot()["A"].ewma_connect_ms == pytest.approx(13)
    monitor.run_once()
    assert monitor.snapshot()["A"].status == "DOWN"
    assert monitor.snapshot()["A"].ewma_connect_ms is None
    monitor.run_once()
    assert monitor.snapshot()["A"].ewma_connect_ms is None
    monitor.run_once()
    assert monitor.snapshot()["A"].ewma_connect_ms == pytest.approx(100)

