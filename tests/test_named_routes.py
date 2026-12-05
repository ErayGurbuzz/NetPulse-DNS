import pytest

from netpulse_dns.config import from_mapping
from netpulse_dns.policies import Decision, SelectionContext
from netpulse_dns.ttl import FixedTTL


def settings(dns):
    return from_mapping({"dns": dns, "backends": [
        {"id": "A", "address": "10.0.0.1"},
        {"id": "B", "address": "10.0.0.2"},
    ]})


def test_legacy_route():
    s = settings({"name": "app.lab.test", "policy": "p4", "ttl": 7})
    assert [(r.name, r.policy, r.ttl) for r in s.routes] == [("app.lab.test", "p4", 7)]


def test_names_only_and_ttl_inheritance():
    s = settings({"ttl": 7, "names": [
        {"name": "P1.lab.test.", "policy": "p1"},
        {"name": "p2.lab.test", "policy": "p2", "ttl": 15},
    ]})
    assert s.name == "p1.lab.test"
    assert [(r.name, r.policy, r.ttl) for r in s.routes] == [
        ("p1.lab.test", "p1", 7), ("p2.lab.test", "p2", 15)]


@pytest.mark.parametrize("row", [
    {"name": "APP.lab.test.", "policy": "p1"},
    {"name": "p5.lab.test", "policy": "p5"},
    {"name": "p2.lab.test", "policy": "p2", "ttl": -1},
    {"name": "p2.lab.test", "policy": "p2", "ttl_strategy": "adaptive"},
])
def test_invalid_named_route(row):
    with pytest.raises(ValueError):
        settings({"name": "app.lab.test", "names": [row]})


def test_fixed_ttl_independent_of_decision():
    ctx = SelectionContext((), {}, 0)
    assert FixedTTL(0).ttl_for(ctx, Decision("A")) == 0
    assert FixedTTL(15).ttl_for(ctx, Decision("B")) == 15
