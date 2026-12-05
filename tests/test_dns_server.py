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
