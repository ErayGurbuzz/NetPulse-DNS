import importlib.util
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest


@pytest.fixture
def smoke():
    path = Path(__file__).resolve().parents[1] / "tools" / "smoke_test.py"
    spec = importlib.util.spec_from_file_location("smoke_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_expected_round_robin_sequence(smoke, monkeypatch):
    ids = iter("ABCABC")
    monkeypatch.setattr(smoke, "lookup", lambda *a: "127.0.0.1")
    monkeypatch.setattr(smoke, "check_backend", lambda *a: (next(ids), "UP"))
    assert smoke.main(["--count", "6", "--interval", "0", "--expect", "A,B,C,A,B,C"]) == 0


def test_wrong_sequence_fails(smoke, monkeypatch):
    monkeypatch.setattr(smoke, "lookup", lambda *a: "127.0.0.1")
    monkeypatch.setattr(smoke, "check_backend", lambda *a: ("B", "UP"))
    assert smoke.main(["--count", "1", "--expect", "A"]) == 1


def test_http_failure_does_not_stop_remaining_requests(smoke, monkeypatch, capsys):
    from urllib.error import URLError
    ips = iter(["127.0.0.1", "127.0.0.2", "127.0.0.3"])
    monkeypatch.setattr(smoke, "lookup", lambda *a: next(ips))

    def check(ip, port):
        if ip.endswith(".2"):
            raise URLError("timeout")
        return ("A" if ip.endswith(".1") else "C", "UP")

    monkeypatch.setattr(smoke, "check_backend", check)
    assert smoke.main(["--count", "3", "--interval", "0"]) == 1
    output = capsys.readouterr().out
    assert "127.0.0.2" in output and "127.0.0.3" in output
    assert "2/3 passed, 1 failed" in output


def test_measurement_keeps_cached_ip_and_ttl_on_http_failure(smoke, monkeypatch):
    from http.client import IncompleteRead
    from dnslib import A, DNSRecord, RR

    reply = DNSRecord.question("p6.lab.test").reply()
    reply.add_answer(RR("p6.lab.test", ttl=9, rdata=A("127.0.0.1")))
    monkeypatch.setattr(smoke, "query_dns", lambda *args: reply)

    def interrupted(ip, port, *, timeout, timings):
        assert timeout == 1
        timings["tcp_connect_ms"] = 4
        raise IncompleteRead(b"")

    monkeypatch.setattr(smoke, "check_backend", interrupted)
    result = smoke.measure_request("unbound", 1053, "p6.lab.test", 8000, http_timeout=1)
    assert (result["ip"], result["ttl"], result["rcode"]) == ("127.0.0.1", 9, "NOERROR")
    assert result["backend"] is None and result["error"].startswith("HTTP:")
    assert result["dns_ms"] >= 0 and result["http_ms"] >= 0
    assert result["tcp_connect_ms"] == 4
    assert result["http_ttfb_ms"] is None and result["http_body_ms"] is None


def test_check_backend_records_each_completed_http_stage(smoke):
    class Health(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"server":"A","status":"UP"}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Health) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            timings = {}
            assert smoke.check_backend("127.0.0.1", server.server_port, timings=timings) == ("A", "UP")
            assert set(timings) == {"tcp_connect_ms", "http_ttfb_ms", "http_body_ms"}
            assert all(value >= 0 for value in timings.values())
        finally:
            server.shutdown()
            thread.join()
