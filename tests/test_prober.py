"""Deterministic health-state tests without actual network traffic."""
from netpulse_dns.config import Backend, ProbeSettings, Settings
from netpulse_dns.prober import ProbeMeasurement, ProbeMonitor


def make_monitor(checker, k_fail=2, k_rise=2):
    settings = Settings(
        name="app.lab.test", bind="127.0.0.1", port=1053, ttl=5,
        backends=(Backend("A", "127.0.0.1"),),
        probe=ProbeSettings(k_fail=k_fail, k_rise=k_rise),
    )
    return ProbeMonitor(settings, checker=checker)


def test_two_failures_trigger_down_and_two_successes_recover():
    measurements = iter([
        ProbeMeasurement(True, 12.5),
        ProbeMeasurement(False, error="timeout"),
        ProbeMeasurement(False, error="timeout"),
        ProbeMeasurement(True, 15.0),
        ProbeMeasurement(True, 9.0),
    ])
    monitor = make_monitor(lambda backend, settings: next(measurements))
    assert monitor.snapshot()["A"].status == "UNKNOWN"
    monitor.run_once()
    assert monitor.snapshot()["A"].status == "UP"
    assert monitor.snapshot()["A"].tcp_connect_ms == 12.5
    monitor.run_once()
    assert monitor.snapshot()["A"].status == "UP"
    assert monitor.snapshot()["A"].tcp_connect_ms == 12.5
    monitor.run_once()
    assert monitor.snapshot()["A"].status == "DOWN"
    monitor.run_once()
    assert monitor.snapshot()["A"].status == "DOWN"
    monitor.run_once()
    assert monitor.snapshot()["A"].status == "UP"
    assert monitor.snapshot()["A"].tcp_connect_ms == 9.0


def test_failure_counter_resets_after_success():
    measurements = iter([
        ProbeMeasurement(True, 1), ProbeMeasurement(False),
        ProbeMeasurement(True, 2), ProbeMeasurement(False),
    ])
    monitor = make_monitor(lambda backend, settings: next(measurements))
    for _ in range(4):
        monitor.run_once()
    assert monitor.snapshot()["A"].status == "UP"
    assert monitor.snapshot()["A"].consecutive_failures == 1


def test_probe_exceptions_are_handled_as_failure():
    def broken_checker(backend, config):
        raise OSError("connection refused")
    monitor = make_monitor(broken_checker, k_fail=1)
    monitor.run_once()
    assert monitor.snapshot()["A"].status == "DOWN"


def test_real_local_tcp_connect_and_http_health():
    """Exercise both checks against a local HTTP server, without Docker."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"server":"A","status":"UP"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            from netpulse_dns.prober import check_backend
            sample = check_backend(
                Backend("A", "127.0.0.1"),
                ProbeSettings(http_port=server.server_port),
            )
            assert sample.success is True
            assert sample.tcp_connect_ms is not None
            assert sample.tcp_connect_ms >= 0
        finally:
            server.shutdown()
            thread.join(timeout=2)
