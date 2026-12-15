"""Fixed decision traces for the original P1–P4 routing policies."""
import pytest

from netpulse_dns.config import Backend, Settings
from netpulse_dns.policies import NoHealthyBackendError, create_policy
from netpulse_dns.prober import ProbeMeasurement, ProbeMonitor

BACKENDS = tuple(Backend(name, f"10.0.0.{i}") for i, name in enumerate("ABC", 1))
# Each row is one completed probe round; None represents a failed probe.
ROUNDS = (
    (40, 43, 80),
    (40, 38, 80),
    (40, 30, 80),
    (40, 30, 80),
    (40, 30, 80),
    (40, None, 80),
    (40, None, 80),
    (None, None, None),
    (None, None, None),
    (40, 30, 80),
    (40, 30, 80),
)


def decision_trace(name, rounds=ROUNDS, queries_per_round=2):
    settings = Settings(name="app.lab.test", bind="127.0.0.1", port=1053,
                        ttl=5, backends=BACKENDS, policy=name)
    def checker(backend, probe_settings):
        value = samples[backend.id]
        return ProbeMeasurement(value is not None, value)

    monitor = ProbeMonitor(settings, checker=checker)
    policy = create_policy(name)
    trace = []
    for readings in rounds:
        samples = dict(zip((backend.id for backend in BACKENDS), readings))
        monitor.run_once()
        row = []
        for _ in range(queries_per_round):
            try:
                backend = (policy.select(BACKENDS) if name == "p1" else
                           policy.select(BACKENDS, monitor.snapshot()))
                row.append(backend.id)
            except NoHealthyBackendError:
                row.append("SERVFAIL")
        trace.append(tuple(row))
    return tuple(trace)


@pytest.mark.parametrize("name,expected", [
    ("p1", "AB CA BC AB CA BC AB CA BC AB CA"),
    ("p2", "AB CA BC AB CA BC AC AC FF FF BC"),
    ("p3", "AA BB BB BB BB BB AA AA FF FF BB"),
    ("p4", "AA AA AA BB BB BB AA AA FF FF BB"),
])
def test_policy_decision_trace(name, expected):
    expected_trace = tuple(tuple("SERVFAIL" if c == "F" else c for c in row)
                           for row in expected.split())
    assert decision_trace(name) == expected_trace
