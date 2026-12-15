"""Deterministic health-state tests without actual network traffic."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Barrier, Event, Thread

import pytest

from netpulse_dns.config import Backend, ProbeSettings, Settings
from netpulse_dns.prober import ProbeMeasurement, ProbeMonitor, check_backend


def make_monitor(checker, k_fail=2, k_rise=2, **kwargs):
    settings = Settings(
        name="app.lab.test", bind="127.0.0.1", port=1053, ttl=5,
        backends=(Backend("A", "127.0.0.1"),),
        probe=ProbeSettings(k_fail=k_fail, k_rise=k_rise),
    )
    return ProbeMonitor(settings, checker=checker, **kwargs)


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


@contextmanager
def serve_health(send_health):
    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            send_health(self)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join(timeout=2)


def send_response(handler, status, body, *, length=None):
    handler.send_response(status)
    handler.send_header("Content-Length", str(len(body) if length is None else length))
    handler.end_headers()
    handler.wfile.write(body)


def test_real_local_tcp_connect_and_http_health():
    with serve_health(lambda h: send_response(h, 200, b'{"server":"A","status":"UP"}')) as port:
        sample = check_backend(Backend("A", "127.0.0.1"), ProbeSettings(http_port=port))
    assert sample.success
    assert sample.tcp_connect_ms >= 0
    assert sample.http_ttfb_ms >= 0


@pytest.mark.parametrize("status,body", [
    (500, b'{"server":"A","status":"UP"}'),
    (302, b'{"server":"A","status":"UP"}'),
    (200, b'{"server":"B","status":"UP"}'),
    (200, b'invalid json'),
    (200, b'[]'),
    (200, b'{"server":"A","status":"UP"}' + b" " * 4096),
])
def test_check_backend_rejects_invalid_http_health(status, body):
    with serve_health(lambda h: send_response(h, status, body)) as port:
        sample = check_backend(Backend("A", "127.0.0.1"), ProbeSettings(http_port=port))
    assert not sample.success
    assert sample.tcp_connect_ms >= 0
    assert sample.http_ttfb_ms >= 0
    assert sample.error.startswith("HTTP:")


def test_check_backend_rejects_truncated_http_body():
    body = b'{"server":"A","status":"UP"}'
    with serve_health(lambda h: send_response(h, 200, body, length=len(body) + 10)) as port:
        sample = check_backend(Backend("A", "127.0.0.1"), ProbeSettings(http_port=port))
    assert not sample.success
    assert "incomplete" in sample.error
    assert sample.http_ttfb_ms >= 0


def test_check_backend_tcp_timeout(monkeypatch):
    from netpulse_dns import prober

    def timeout(*args, **kwargs):
        raise TimeoutError("timed out")

    monkeypatch.setattr(prober.socket, "create_connection", timeout)
    sample = check_backend(Backend("A", "127.0.0.1"), ProbeSettings())
    assert not sample.success
    assert sample.error.startswith("TCP:")
    assert sample.tcp_connect_ms is sample.http_ttfb_ms is None


@pytest.mark.parametrize("send_first_byte", [False, True])
def test_check_backend_http_timeout(send_first_byte):
    release = Event()

    def stall(handler):
        if send_first_byte:
            handler.wfile.write(b"H")
        release.wait(2)

    with serve_health(stall) as port:
        try:
            sample = check_backend(Backend("A", "127.0.0.1"),
                                   ProbeSettings(http_port=port, timeout_seconds=0.25))
        finally:
            release.set()
    assert not sample.success
    assert sample.error.startswith("HTTP:")
    assert sample.tcp_connect_ms >= 0
    if send_first_byte:
        assert 0 <= sample.http_ttfb_ms < 250
    else:
        assert sample.http_ttfb_ms is None


def test_parallel_probes_publish_one_complete_round():
    backends = tuple(Backend(name, f"127.0.0.{i}") for i, name in enumerate("ABC", 1))
    settings = Settings("app.lab.test", "127.0.0.1", 1053, 5, backends)
    all_started, release = Event(), Event()
    barrier = Barrier(len(backends), action=all_started.set, timeout=3)
    block = False

    def checker(backend, config):
        if block:
            barrier.wait()
            if backend.id == "C":
                assert release.wait(3)
        return ProbeMeasurement(True, 8 if block else 9)

    monitor = ProbeMonitor(settings, checker=checker)
    first = monitor.run_once()
    block = True
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(monitor.run_once)
        try:
            assert all_started.wait(3)
            assert monitor.history() == (first,)
            assert monitor.snapshot() == first.snapshots
        finally:
            release.set()
        completed = pending.result(timeout=3)
    assert completed.round_id == 2
    assert set(completed.samples) == {"A", "B", "C"}
    assert max(s.started_at for s in completed.samples.values()) <= min(
        s.finished_at for s in completed.samples.values())
    assert {s.round_id for s in monitor.snapshot().values()} == {2}
    assert {s.tcp_connect_ms for s in monitor.snapshot().values()} == {8}


def test_round_history_is_bounded_and_observed_without_queries():
    observed = []
    monitor = make_monitor(lambda b, s: ProbeMeasurement(True, 8), observe=observed.append)
    for _ in range(12):
        monitor.run_once()
    assert [r.round_id for r in observed] == list(range(1, 13))
    assert monitor.history() == tuple(observed[-8:])
    for data in (observed[-1].samples, observed[-1].snapshots):
        with pytest.raises(TypeError):
            data["A"] = None


def test_monotonic_schedule_skips_elapsed_slots_after_overrun():
    now = 0.0
    costs = iter([0.5, 4.5, 0.25])

    def checker(backend, settings):
        nonlocal now
        now += next(costs)
        return ProbeMeasurement(True, 8)

    class SimulatedStop:
        stopped = False

        def is_set(self):
            return self.stopped

        def wait(self, delay):
            nonlocal now
            now += delay
            return self.stopped

    stop = SimulatedStop()
    def observe(completed):
        if completed.round_id == 3:
            stop.stopped = True

    monitor = make_monitor(checker, clock=lambda: now, observe=observe)
    monitor._stop = stop
    monitor._run()
    assert [(r.scheduled_at, r.started_at, r.finished_at) for r in monitor.history()] == [
        (0.0, 0.0, 0.5), (2.0, 2.0, 6.5), (8.0, 8.0, 8.25),
    ]
