"""Verify the new runtime contract against the original decision traces."""
import pytest

from netpulse_dns.config import Settings
from netpulse_dns.policies import Decision, SelectionContext, create_routing_policy, policy_names
from netpulse_dns.prober import ProbeMeasurement, ProbeMonitor
from test_policy_characterization import BACKENDS, ROUNDS, decision_trace


@pytest.mark.parametrize('name', ('p1', 'p2', 'p3', 'p4'))
def test_runtime_contract_preserves_decisions(name):
    settings = Settings('app.lab.test', '127.0.0.1', 1053, 5, BACKENDS, policy=name)
    def checker(backend, probe_settings):
        value = samples[backend.id]
        return ProbeMeasurement(value is not None, value)

    monitor = ProbeMonitor(settings, checker=checker)
    policy = create_routing_policy(name)
    trace = []
    for index, readings in enumerate(ROUNDS):
        samples = dict(zip((backend.id for backend in BACKENDS), readings))
        monitor.run_once()
        row = []
        for _ in range(2):
            decision = policy.select(SelectionContext(BACKENDS, monitor.snapshot(), float(index)))
            assert isinstance(decision, Decision)
            assert decision.reason
            assert decision.ttl is None
            row.append(decision.backend_id or 'SERVFAIL')
        trace.append(tuple(row))
    assert tuple(trace) == decision_trace(name)


@pytest.mark.parametrize('name', policy_names())
def test_empty_health_contract(name):
    decision = create_routing_policy(name).select(SelectionContext(BACKENDS, {}, 0.0))
    assert decision.backend_id == ('A' if name == 'p1' else None)
    if name != 'p1':
        assert decision.reason == 'no_eligible_backend'


def test_policy_instances_are_independent():
    ctx = SelectionContext(BACKENDS, {}, 0.0)
    first, second = create_routing_policy('p1'), create_routing_policy('p1')
    assert first.select(ctx).backend_id == 'A'
    assert first.select(ctx).backend_id == 'B'
    assert second.select(ctx).backend_id == 'A'
