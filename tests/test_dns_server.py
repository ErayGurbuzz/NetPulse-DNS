from dnslib import DNSRecord, QTYPE, RCODE

from netpulse_dns.config import load_settings
from netpulse_dns.dns_server import DNSResponder

from pathlib import Path

CONFIG = Path(__file__).resolve().parents[1] / "config" / "lab.yaml"


def test_a_records_follow_round_robin():
    responder = DNSResponder(load_settings(CONFIG))
    request = DNSRecord.question("app.lab.test", "A")
    addresses = []
    for _ in range(6):
        reply = DNSRecord.parse(responder.respond(request.pack()))
        assert reply.header.aa == 1
        assert reply.header.ra == 0
        assert reply.header.rcode == RCODE.NOERROR
        assert len(reply.rr) == 1
        assert reply.rr[0].ttl == 5
        addresses.append(str(reply.rr[0].rdata))
    assert addresses == ["172.29.123.11", "172.29.123.12", "172.29.123.13"] * 2


def test_unknown_name_returns_nxdomain():
    responder = DNSResponder(load_settings(CONFIG))
    answer = DNSRecord.parse(responder.respond(DNSRecord.question("other.lab.test", "A").pack()))
    assert answer.header.rcode == RCODE.NXDOMAIN
    assert not answer.rr


def test_unsupported_qtype_has_no_answers():
    responder = DNSResponder(load_settings(CONFIG))
    answer = DNSRecord.parse(responder.respond(DNSRecord.question("app.lab.test", "AAAA").pack()))
    assert answer.header.rcode == RCODE.NOERROR
    assert not answer.rr


def test_invalid_packet_is_ignored():
    assert DNSResponder(load_settings(CONFIG)).respond(b"bad packet") is None


def test_p2_no_healthy_server_returns_servfail():
    from dataclasses import replace
    from netpulse_dns.prober import ProbeMonitor

    settings = replace(load_settings(CONFIG), policy="p2")
    monitor = ProbeMonitor(settings)  # All UNKNOWN, no UP backend.
    responder = DNSResponder(settings, monitor=monitor)
    reply = DNSRecord.parse(responder.respond(DNSRecord.question("app.lab.test", "A").pack()))
    assert reply.header.rcode == RCODE.SERVFAIL
    assert not reply.rr


def test_p2_responds_from_healthy_subset():
    from dataclasses import replace
    from netpulse_dns.prober import ProbeMeasurement, ProbeMonitor

    settings = replace(load_settings(CONFIG), policy="p2")
    monitor = ProbeMonitor(settings, checker=lambda b, s: ProbeMeasurement(b.id != "B", 10 if b.id != "B" else None))
    monitor.run_once()
    responder = DNSResponder(settings, monitor=monitor)
    answers = [DNSRecord.parse(responder.respond(DNSRecord.question("app.lab.test", "A").pack())) for _ in range(4)]
    assert [str(reply.rr[0].rdata) for reply in answers] == ["172.29.123.11", "172.29.123.13"] * 2


def test_p3_dns_response_uses_lowest_tcp_latency():
    from dataclasses import replace
    from netpulse_dns.prober import ProbeMeasurement, ProbeMonitor

    settings = replace(load_settings(CONFIG), policy="p3")
    measured = {"A": 35.0, "B": 12.0, "C": 50.0}
    monitor = ProbeMonitor(settings, checker=lambda b, s: ProbeMeasurement(True, measured[b.id]))
    monitor.run_once()
    responder = DNSResponder(settings, monitor=monitor)
    reply = DNSRecord.parse(responder.respond(DNSRecord.question("app.lab.test", "A").pack()))
    assert reply.header.rcode == RCODE.NOERROR
    assert str(reply.rr[0].rdata) == "172.29.123.12"


def test_dns_p4_holds_current_until_candidate_is_significantly_better():
    from netpulse_dns.config import Backend, P4Settings, Settings
    from netpulse_dns.prober import ProbeMeasurement, ProbeMonitor
    backends = (Backend("A", "10.0.0.1"), Backend("B", "10.0.0.2"))
    readings = {"A": 40.0, "B": 60.0}
    settings = Settings(name="app.lab.test", bind="127.0.0.1", port=1053, ttl=5,
                        backends=backends, policy="p4", p4=P4Settings(alpha=1.0, hysteresis_fraction=0.1))
    monitor = ProbeMonitor(settings, checker=lambda b, s: ProbeMeasurement(True, readings[b.id]))
    monitor.run_once()
    responder = DNSResponder(settings, monitor=monitor)
    q = DNSRecord.question("app.lab.test", "A")
    def chosen():
        answer = DNSRecord.parse(responder.respond(q.pack()))
        assert answer.header.rcode == RCODE.NOERROR
        return str(answer.rr[0].rdata)
    assert chosen() == "10.0.0.1"
    readings["B"] = 38
    monitor.run_once()
    assert chosen() == "10.0.0.1"  # <10% improvement
    readings["B"] = 30
    monitor.run_once()
    assert chosen() == "10.0.0.2"


def test_named_policies_have_independent_state_and_ttl():
    from netpulse_dns.config import from_mapping
    settings = from_mapping({"dns": {"name": "app.lab.test", "ttl": 5, "names": [
        {"name": "p1.lab.test", "policy": "p1", "ttl": 15},
        {"name": "p2.lab.test", "policy": "p2"},
    ]}, "backends": [{"id": "A", "address": "10.0.0.1"}, {"id": "B", "address": "10.0.0.2"}]})
    responder = DNSResponder(settings)

    def ask(name):
        return DNSRecord.parse(responder.respond(DNSRecord.question(name, "A").pack()))

    for ip in ("10.0.0.1", "10.0.0.2"):
        for name, ttl in (("app.lab.test", 5), ("p1.lab.test", 15)):
            reply = ask(name)
            assert str(reply.rr[0].rdata) == ip
            assert reply.rr[0].ttl == ttl
    assert ask("p2.lab.test").header.rcode == RCODE.SERVFAIL


def test_stale_round_is_ineligible_for_health_policies_but_not_p1():
    from netpulse_dns.prober import ProbeMeasurement, ProbeMonitor

    settings = load_settings(CONFIG)
    now, value = 0.0, 10.0
    monitor = ProbeMonitor(settings, checker=lambda b, s: ProbeMeasurement(True, value, http_ttfb_ms=5),
                           clock=lambda: now)
    monitor.run_once()
    responder = DNSResponder(settings, monitor=monitor, clock=lambda: now)

    def ask(policy):
        return DNSRecord.parse(responder.respond(DNSRecord.question(f"{policy}.lab.test", "A").pack()))

    now = 5.9
    assert all(ask(policy).header.rcode == RCODE.NOERROR for policy in ("p2", "p3", "p4"))
    now = 6.0
    assert all(ask(policy).header.rcode == RCODE.SERVFAIL for policy in ("p2", "p3", "p4"))
    assert [str(ask("p1").rr[0].rdata) for _ in range(3)] == [b.address for b in settings.backends]
    stale = monitor.snapshot()["A"]
    assert stale.stale and stale.tcp_connect_ms is stale.http_ttfb_ms is stale.ewma_connect_ms is None
    assert monitor.history()[-1].snapshots["A"].status == "UP"

    value = 30.0
    monitor.run_once()
    assert ask("p4").header.rcode == RCODE.NOERROR
    assert monitor.snapshot()["A"].ewma_connect_ms == 30.0


def test_named_p4_routes_keep_independent_incumbents():
    from dataclasses import replace
    from netpulse_dns.config import NamedRoute, P4Settings
    from netpulse_dns.prober import ProbeMeasurement, ProbeMonitor

    config = load_settings(CONFIG)
    settings = replace(config, policy="p4", names=(NamedRoute("p4.lab.test", "p4"),),
                       p4=P4Settings(alpha=1))
    readings = {"A": 40, "B": 43, "C": 80}
    monitor = ProbeMonitor(settings, checker=lambda b, s: ProbeMeasurement(True, readings[b.id]))
    responder = DNSResponder(settings, monitor=monitor)

    def ask(name):
        reply = DNSRecord.parse(responder.respond(DNSRecord.question(name, "A").pack()))
        return str(reply.rr[0].rdata)

    monitor.run_once()
    assert ask("app.lab.test") == settings.backends[0].address
    readings["B"] = 38
    monitor.run_once()
    assert ask("p4.lab.test") == settings.backends[1].address
    assert ask("app.lab.test") == settings.backends[0].address


def test_dns_event_records_answer_changes_and_servfail():
    import io
    import json
    from dataclasses import replace
    from netpulse_dns.events import EventRecorder
    from netpulse_dns.prober import ProbeMonitor

    stream = io.StringIO()
    settings = load_settings(CONFIG)
    responder = DNSResponder(settings, recorder=EventRecorder(stream, run_id="test"))
    for _ in range(2):
        responder.respond(DNSRecord.question("p1.lab.test", "A").pack(), "client")
    responder.respond(DNSRecord.question("p1.lab.test", "AAAA").pack())
    responder.respond(DNSRecord.question("unknown.lab.test", "A").pack())
    failed_settings = replace(settings, policy="p2")
    failed = DNSResponder(failed_settings, monitor=ProbeMonitor(failed_settings),
                          recorder=responder.recorder)
    failed.respond(DNSRecord.question("app.lab.test", "A").pack())
    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    decisions = [e for e in events if e["event_type"] == "dns_decision"]
    assert [e["backend"] for e in decisions] == ["A", "B", None]
    assert [e["selection_changed"] for e in decisions] == [False, True, False]
    assert decisions[0]["ttl"] is not None
    assert decisions[-1]["rcode"] == "SERVFAIL"
    assert decisions[-1]["reason"] == "no_eligible_backend"
    assert decisions[-1]["ttl"] is None
    assert len([e for e in events if e["event_type"] == "selection_change"]) == 1


def test_zone_metadata_and_nameserver_address():
    responder = DNSResponder(load_settings(CONFIG))
    def ask(name, kind):
        return DNSRecord.parse(responder.respond(DNSRecord.question(name, kind).pack()))
    soa = ask("lab.test", "SOA")
    assert soa.header.aa and soa.header.rcode == RCODE.NOERROR
    assert soa.rr[0].rtype == QTYPE.SOA
    assert str(soa.rr[0].rname) == "lab.test."
    ns = ask("lab.test", "NS")
    assert str(ns.rr[0].rdata) == "ns.lab.test."
    assert str(ns.ar[0].rdata) == "172.29.123.10"
    assert str(ask("ns.lab.test", "A").rr[0].rdata) == "172.29.123.10"
    assert ask("lab.test", "A").header.rcode == RCODE.NOERROR


def test_negative_answers_include_zone_soa():
    responder = DNSResponder(load_settings(CONFIG))
    for name, kind, code in [("missing.lab.test", "A", RCODE.NXDOMAIN),
                             ("app.lab.test", "AAAA", RCODE.NOERROR),
                             ("lab.test", "A", RCODE.NOERROR)]:
        answer = DNSRecord.parse(responder.respond(DNSRecord.question(name, kind).pack()))
        assert answer.header.rcode == code and answer.header.aa
        assert not answer.rr and len(answer.auth) == 1
        assert answer.auth[0].rtype == QTYPE.SOA
        assert str(answer.auth[0].rname) == "lab.test."
        assert answer.auth[0].ttl == 5
        assert answer.auth[0].rdata.times[-1] == 5


def test_outside_zone_is_refused():
    responder = DNSResponder(load_settings(CONFIG))
    reply = DNSRecord.parse(responder.respond(DNSRecord.question("example.org", "A").pack()))
    assert reply.header.rcode == RCODE.REFUSED and not reply.header.aa
    assert not reply.rr and not reply.auth


def test_unsupported_opcode_and_question_counts():
    from dnslib import DNSHeader
    responder = DNSResponder(load_settings(CONFIG))
    query = DNSRecord.question("app.lab.test")
    query.header.opcode = 2
    answer = DNSRecord.parse(responder.respond(query.pack()))
    assert answer.header.rcode == RCODE.NOTIMP
    assert answer.header.opcode == 2
    empty = DNSRecord(DNSHeader(id=42))
    answer = DNSRecord.parse(responder.respond(empty.pack()))
    assert answer.header.rcode == RCODE.FORMERR and answer.header.id == 42
    multiple = DNSRecord.question("app.lab.test")
    multiple.add_question(DNSRecord.question("p1.lab.test").q)
    answer = DNSRecord.parse(responder.respond(multiple.pack()))
    assert answer.header.rcode == RCODE.FORMERR


def test_edns_version_and_duplicate_opt():
    from dnslib import EDNS0
    responder = DNSResponder(load_settings(CONFIG))
    for version in (0, 1):
        query = DNSRecord.question("p1.lab.test")
        query.add_ar(EDNS0(udp_len=1232, version=version))
        answer = DNSRecord.parse(responder.respond(query.pack()))
        assert len(answer.ar) == 1 and answer.ar[0].rtype == QTYPE.OPT
        opt = answer.ar[0]
        assert (opt.ttl >> 16) & 255 == 0
        assert opt.ttl >> 24 == version
        assert answer.header.rcode == RCODE.NOERROR
        assert bool(answer.rr) == (version == 0)
    query = DNSRecord.question("p1.lab.test")
    query.add_ar(EDNS0(udp_len=1232), EDNS0(udp_len=1232))
    answer = DNSRecord.parse(responder.respond(query.pack()))
    assert answer.header.rcode == RCODE.FORMERR
    # Invalid EDNS requests must not consume a round-robin slot.
    answer = DNSRecord.parse(responder.respond(DNSRecord.question("p1.lab.test").pack()))
    assert str(answer.rr[0].rdata) == "172.29.123.12"
