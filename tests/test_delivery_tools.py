from collections import defaultdict
import json

from tools.analyze import Run, metrics
from tools.dashboard import EventView


def test_report_excludes_failed_http_latency_and_matches_dns_windows():
    name = "p6.lab.test"
    requests = [
        dict(started_at=0, dns_finished_at=.04, rcode="NOERROR", ip="10.0.0.1", backend="A",
             error=None, http_ms=10),
        dict(started_at=1, dns_finished_at=1.04, rcode="NOERROR", ip="10.0.0.1", backend=None,
             error="HTTP: timed out", http_ms=1000),
        dict(started_at=2, dns_finished_at=2.04, rcode="NOERROR", ip="10.0.0.2", backend="B",
             error=None, http_ms=30),
    ]
    decisions = [dict(decision_at=.03, backend="A"), dict(decision_at=2.03, backend="B")]
    run = Run(1, "outage", 0, 0, {name: requests}, defaultdict(list, {name: decisions}), [], [])
    row = metrics([run], name)
    assert (row["http_mean_ms"], row["http_median_ms"], row["http_p95_ms"]) == (20, 20, 29)
    assert (row["failures"], row["resolver_inferred_hits"], row["authoritative_queries"]) == (1, 1, 2)
    assert row["http_server_changes"] == 1


def test_dashboard_uses_current_run_and_only_completed_rounds(tmp_path):
    log = tmp_path / "events.jsonl"
    records = [
        dict(run_id="old", event_type="dns_decision", name="p1.lab.test", backend="C"),
        dict(run_id="new", event_type="probe_sample", round_id=1, backend="A"),
        dict(run_id="new", event_type="probe_round", round_id=1),
        dict(run_id="new", event_type="dns_decision", name="p6.lab.test", backend="A", ttl=30),
        dict(run_id="new", event_type="probe_sample", round_id=2, backend="A"),
    ]
    log.write_text("".join(json.dumps(row) + "\n" for row in records) + '{"run_id":', encoding="utf-8")
    view = EventView(log).current()
    assert view["round"]["round_id"] == 1
    assert [row["round_id"] for row in view["samples"]] == [1]
    assert set(view["decisions"]) == {"p6.lab.test"}
    assert view["decisions"]["p6.lab.test"]["ttl"] == 30
