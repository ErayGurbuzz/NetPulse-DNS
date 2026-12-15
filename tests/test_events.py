import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from netpulse_dns.config import Backend, Settings
from netpulse_dns.events import EventRecorder
from netpulse_dns.prober import ProbeMeasurement, ProbeMonitor


def read_events(stream):
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_event_schema_and_concurrent_writes():
    stream = io.StringIO()
    recorder = EventRecorder(stream, run_id="test", clock=lambda: 42.0,
                             wall_clock=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc))
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: recorder.emit("probe_sample", sample=i), range(40)))
    events = read_events(stream)
    assert [e["sequence"] for e in events] == list(range(1, 41))
    assert {e["sample"] for e in events} == set(range(40))
    for e in events:
        assert e["schema_version"] == 1
        assert e["run_id"] == "test"
        assert e["monotonic_s"] == 42.0
        assert e["timestamp_utc"] == "2026-01-01T00:00:00+00:00"
        assert e["event_type"] == "probe_sample"


def test_probe_timestamps_distinguish_retained_measurement():
    stream = io.StringIO()
    recorder = EventRecorder(stream, run_id="test")
    settings = Settings(name="app.lab.test", bind="127.0.0.1", port=1053,
                        ttl=5, backends=(Backend("A", "127.0.0.1"),))
    samples = iter([ProbeMeasurement(True, 12.0), ProbeMeasurement(False, error="timeout"),
                    ProbeMeasurement(False, error="timeout")])
    monitor = ProbeMonitor(settings, checker=lambda b, s: next(samples),
                           clock=lambda: now, recorder=recorder)
    for now in (1.0, 2.0, 3.0):
        monitor.run_once()
    state = monitor.snapshot()["A"]
    assert state.measured_at == 3.0
    assert state.last_success_at == 1.0
    assert state.status == "DOWN"
    events = read_events(stream)
    probes = [e for e in events if e["event_type"] == "probe_sample"]
    assert [e["round_id"] for e in probes] == [1, 2, 3]
    assert [e["tcp_connect_ms"] for e in probes] == [12.0, None, None]
    assert probes[1]["retained_tcp_connect_ms"] == 12.0
    assert [e["status"] for e in events if e["event_type"] == "health_change"] == ["UP", "DOWN"]


def test_recorder_failure_does_not_stop_background_prober(caplog):
    from threading import Event
    from netpulse_dns.config import ProbeSettings

    recorded = Event()

    class FailingStream(io.StringIO):
        def write(self, line):
            event = json.loads(line)
            if event["round_id"] == 1:
                raise OSError("Disk full")
            super().write(line)
            if event["event_type"] == "probe_round":
                recorded.set()

    stream = FailingStream()
    settings = Settings("app.lab.test", "127.0.0.1", 1053, 5, (Backend("A", "127.0.0.1"),),
                        probe=ProbeSettings(interval_seconds=0.05))
    monitor = ProbeMonitor(settings, checker=lambda b, s: ProbeMeasurement(True, 1.5, http_ttfb_ms=4.5),
                           recorder=EventRecorder(stream))
    monitor.start()
    try:
        assert recorded.wait(3)
    finally:
        monitor.stop()
    assert "Disk full" in caplog.text
    assert [r.round_id for r in monitor.history()][:2] == [1, 2]
    sample, completed = read_events(stream)[:2]
    assert sample["event_type"] == "probe_sample"
    assert completed["event_type"] == "probe_round"
    assert sample["round_id"] == completed["round_id"] == sample["last_success_round_id"] == 2
    assert sample["tcp_connect_ms"] == 1.5
    assert sample["http_ttfb_ms"] == sample["retained_http_ttfb_ms"] == 4.5
    assert completed["started_at"] <= sample["started_at"] <= sample["finished_at"] <= completed["finished_at"]
