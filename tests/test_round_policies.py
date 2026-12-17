from dataclasses import replace
from math import sqrt

from dnslib import DNSRecord, RCODE
import pytest

from netpulse_dns.config import Backend, NamedRoute, P5Settings, P6Settings, ProbeSettings, Settings, from_mapping
from netpulse_dns.dns_server import DNSResponder
from netpulse_dns.policies import SelectionContext, create_routing_policy
from netpulse_dns.prober import ProbeMeasurement, ProbeMonitor

BACKENDS = (Backend("A", "127.0.0.1"), Backend("B", "127.0.0.2"))


def lab(*, policy, routes=(), p5=P5Settings(), p6=P6Settings(), k_fail=1):
    now = 0.0
    readings = {}
    settings = Settings("app.lab.test", "127.0.0.1", 1053, 5, BACKENDS, policy=policy,
                        names=routes, probe=ProbeSettings(k_fail=k_fail, k_rise=1), p5=p5, p6=p6,
                        ttl_strategy="decision" if policy == "p6" else "fixed")

    def checker(backend, config):
        reading = readings[backend.id]
        return ProbeMeasurement(reading is not None, 1 if backend.id == "A" else 2, http_ttfb_ms=reading)

    monitor = ProbeMonitor(settings, checker=checker, clock=lambda: now)
    responder = DNSResponder(settings, monitor=monitor, clock=lambda: now)

    def run(a, b):
        nonlocal now
        now += 2.0
        readings.update(A=a, B=b)
        return monitor.run_once()

    def ask(name="app.lab.test"):
        reply = DNSRecord.parse(responder.respond(DNSRecord.question(name, "A").pack()))
        return (str(reply.rr[0].rdata), reply.rr[0].ttl) if reply.rr else (None, reply.header.rcode)

    def context():
        return SelectionContext(BACKENDS, monitor.snapshot(), now)

    return monitor, responder, run, ask, context


def test_cusum_clips_outlier_and_switches_only_on_sustained_observations():
    monitor, responder, run, ask, context = lab(policy="p5")
    policy = responder.policies["app.lab.test"]
    for _ in range(4):
        run(45, 50)
    outlier = run(45, 1)
    first = policy.select(context())
    details = first.meta["alternatives"]["B"]
    assert details == {"gain_ms": 44, "scale_ms": 1, "z": 3, "cumulative": 2.5}
    # Yeniden gözlem ve yoğun DNS sorgusu aynı örneği bir daha biriktirmemeli.
    policy.observe(outlier)
    assert {ask()[0] for _ in range(20)} == {BACKENDS[0].address}
    assert policy.select(context()) == first
    run(45, 150)
    assert policy.select(context()).meta["alternatives"]["B"]["cumulative"] == 0
    for _ in range(16):
        run(90, 20)
        if policy.select(context()).reason == "cusum_threshold":
            break
    assert policy.select(context()).reason == "cusum_threshold"
    assert ask()[0] == BACKENDS[1].address
    run(90, None)
    assert ask()[0] == BACKENDS[0].address
    assert policy.select(context()).reason == "incumbent_unavailable"


def test_cusum_scales_against_prior_paired_differences():
    _, responder, run, _, context = lab(policy="p5")
    for reading in (11, 13, 15, 17):
        run(10, reading)
    run(20, 10)
    evidence = responder.policies["app.lab.test"].select(context()).meta["alternatives"]["B"]
    assert evidence["scale_ms"] == pytest.approx(sqrt(5))
    assert evidence["z"] == 3


def test_p6_warmup_joint_cost_and_fixed_ttl_answer():
    fixed = NamedRoute("fixed.lab.test", "p6", ttl=10)
    _, responder, run, ask, context = lab(policy="p6", routes=(fixed,))
    run(10, 15)
    assert ask() == (BACKENDS[0].address, 5)
    for value in (11, 10, 10):
        run(value, 15)
    joint = responder.policies["app.lab.test"].select(context())
    assert ask() == (BACKENDS[0].address, 30)
    assert ask("fixed.lab.test") == (BACKENDS[0].address, 10)
    assert len(joint.meta["candidates"]) == 8
    row = min(joint.meta["candidates"], key=lambda entry: entry["cost_ms"])
    assert (joint.backend_id, joint.ttl) == (row["backend"], row["ttl"])
    assert row["cost_ms"] == pytest.approx(row["mean_ms"] + row["uncertainty_ms"] +
                                           row["risk_ms"] + row["dns_cost_ms"])
    assert responder.policies["app.lab.test"]._levels is not responder.policies["fixed.lab.test"]._levels
    ctx = context()
    stale = dict(ctx.snapshots, A=replace(ctx.snapshots["A"], stale=True))
    assert responder.policies["app.lab.test"].select(replace(ctx, snapshots=stale)).backend_id == "B"
    run(None, 15)
    assert ask()[0] == BACKENDS[1].address
    run(None, None)
    assert ask() == (None, RCODE.SERVFAIL)


def test_p6_prefers_stability_at_similar_latency_and_query_cost_changes_ttl():
    monitor, responder, run, _, context = lab(policy="p6")
    for value in (0, 37, 0, 37, 0, 37, 0):
        run(value, 18)
    policy = responder.policies["app.lab.test"]
    cheaper_dns = create_routing_policy(
        "p6", settings=replace(monitor.settings, p6=P6Settings(query_cost_ms_seconds=0)))
    for completed in monitor.history():
        cheaper_dns.observe(completed)
    decision = policy.select(context())
    volatile, stable = (next(row for row in decision.meta["candidates"]
                             if row["backend"] == key and row["ttl"] == 30) for key in "AB")
    assert volatile["uncertainty_ms"] > stable["uncertainty_ms"]
    assert decision.backend_id == "B" and decision.ttl == 30
    assert cheaper_dns.select(context()).ttl == 5


def test_p6_v0_removes_only_uncertainty_and_keeps_health_and_ties():
    v0 = NamedRoute("v0.lab.test", "p6-v0", ttl_strategy="decision")
    fixed = NamedRoute("fixed-v0.lab.test", "p6-v0", ttl=5)
    _, responder, run, ask, context = lab(policy="p6", routes=(v0, fixed), k_fail=2)
    run(10, 10)
    assert ask(v0.name) == (BACKENDS[0].address, 5)
    run(10, 10)
    run(10, 10)
    assert ask(v0.name) == (BACKENDS[0].address, 30)
    assert ask(fixed.name) == (BACKENDS[0].address, 5)
    run(None, 10)
    decision = responder.policies[v0.name].select(context())
    legacy = responder.policies["app.lab.test"].select(context())
    for a, b in zip(decision.meta["candidates"], legacy.meta["candidates"]):
        assert a["risk_ms"] == b["risk_ms"]
        assert a["cost_ms"] == pytest.approx(b["cost_ms"] - b["uncertainty_ms"])
    assert {r["risk_rate_ms_per_s"] for r in decision.meta["candidates"] if r["backend"] == "A"} == {4}
    run(None, 10)
    assert ask(v0.name) == (BACKENDS[1].address, 30)
    run(None, None)
    run(None, None)
    assert ask(v0.name) == (None, RCODE.SERVFAIL)


def test_ttfb_comparison_routes_share_signal_and_rule_ttl():
    routes = (NamedRoute("fixed.lab.test", "p4", metric="ttfb"),
              NamedRoute("rule4.lab.test", "p4", ttl_strategy="rule", metric="ttfb"),
              NamedRoute("rule5.lab.test", "p5", ttl_strategy="rule"))
    _, _, run, ask, _ = lab(policy="p4", routes=routes)
    for _ in range(4):
        run(30, 12)
    assert ask() == (BACKENDS[0].address, 5)
    assert ask("fixed.lab.test") == (BACKENDS[1].address, 5)
    for name in ("rule4.lab.test", "rule5.lab.test"):
        assert ask(name) == (BACKENDS[1].address, 30)
    run(80, 50)
    for name in ("rule4.lab.test", "rule5.lab.test"):
        assert ask(name) == (BACKENDS[1].address, 5)


def test_names_only_config_keeps_primary_decision_ttl():
    config = from_mapping({"dns": {"names": [{"name": "p6.lab.test", "policy": "p6"}]},
                           "backends": [{"id": "A", "address": "127.0.0.1"}]})
    assert config.routes[0].ttl_strategy == "decision"
