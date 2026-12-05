from concurrent.futures import ThreadPoolExecutor
import pytest

from netpulse_dns.config import Backend
from netpulse_dns.policies import RoundRobinPolicy


BACKENDS = [Backend("A", "10.0.0.1"), Backend("B", "10.0.0.2"), Backend("C", "10.0.0.3")]


def test_repeats_in_order():
    policy = RoundRobinPolicy()
    assert [policy.select(BACKENDS).id for _ in range(6)] == ["A", "B", "C"] * 2


def test_single_backend():
    policy = RoundRobinPolicy()
    assert [policy.select(BACKENDS[:1]).id for _ in range(3)] == ["A"] * 3


def test_empty_candidates_rejected():
    with pytest.raises(ValueError):
        RoundRobinPolicy().select([])


def test_concurrent_selections_do_not_skip_round_robin_slots():
    policy = RoundRobinPolicy()
    with ThreadPoolExecutor(max_workers=8) as executor:
        ids = list(executor.map(lambda _: policy.select(BACKENDS).id, range(90)))
    assert [ids.count(name) for name in ("A", "B", "C")] == [30, 30, 30]
