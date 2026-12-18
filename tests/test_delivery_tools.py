from collections import defaultdict
import json

import pytest

from tools.analyze import (FIXED, Run, load_runs, metrics, outage_rows, plot, predictive_windows,
                           write_followup_report)
from tools.dashboard import EventView
from tools.diagnose_pairs import increments, staleness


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


def test_p1_outage_reports_cached_alternative_chosen_before_health_detection():
    route = "p1.lab.test"
    actions = [dict(event="action_completed", action="stop", effect_unix_time=5),
               dict(event="action_completed", action="start", effect_unix_time=12)]
    events = [dict(event_type="health_change", backend="A", previous_status="UP", status="DOWN", round_id=1),
              dict(event_type="probe_round", round_id=1, finished_at=8),
              dict(event_type="health_change", backend="A", previous_status="DOWN", status="UP", round_id=2),
              dict(event_type="probe_round", round_id=2, finished_at=14)]
    rows = [dict(started_at=t, dns_finished_at=t+.1, http_finished_at=t+.25, ip="10.0.0.2",
                 backend="B", error=None) for t in (6, 9)]
    run = Run(1, "outage", 0, 0, {route: rows}, {route: [dict(decision_at=6, backend="B")]}, events, actions)
    result, = outage_rows(run, {"A": "10.0.0.1"})
    assert result["first_alternate_started_after_stop_http_at_s"] == 6.25
    assert result["first_alternate_http_at_s"] == 9.25
    assert result["authority_to_client_http_s"] == 3.25


def test_p6_window_counts_failure_and_omits_partial_error():
    route = "p6.lab.test"
    sample = dict(event_type="probe_sample", backend="A")
    events = [
        dict(sample, round_id=i, started_at=t-1, success=ttfb is not None, http_ttfb_ms=ttfb)
        for i, t, ttfb in ((1, 2, 999), (2, 4, 12), (3, 5, None), (4, 9, 15), (5, 11, 16))
    ] + [dict(event_type="probe_round", round_id=i, finished_at=t)
         for i, t in enumerate((2, 4, 5, 9, 11), 1)]
    decisions = [dict(backend="A", ttl=5, decision_at=t, sequence=i,
                      meta={"candidates": [dict(backend="A", ttl=5, mean_ms=10)]})
                 for i, t in enumerate((2, 8), 1)]
    run = Run(1, "stable", 0, 0, {route: [dict(http_finished_at=12)]}, {route: decisions}, events, [])
    full, censored = predictive_windows(run)
    assert full["complete"] and (full["successful"], full["unavailable"], full["absolute_error_ms"]) == (1, 1, 2)
    assert not censored["complete"] and censored["successful"] == 2 and censored["absolute_error_ms"] is None


def test_diagnostic_skips_missing_probes_and_time_slots_and_handles_zero_variance():
    d = {1: 5, 2: 7, 4: 9, 5: 11, 6: 17}
    rounds = {i: {"scheduled_at": 2*i+(2 if i >= 5 else 0)} for i in d}
    assert increments(d, rounds, 1, 2) == [2, 6]
    assert increments(d, rounds, 2, 2) == []
    assert staleness(0, 0, 0, 5) == staleness(4, 0, 0, 30) == 0
    assert staleness(0, 1, 1, 30) > staleness(0, 1, 1, 5) > 0


@pytest.fixture
def unseeded_archive(tmp_path):
    plan = dict(seeds=None, routes=[FIXED], interval_s=1, scenarios={"stable": [1, [], []], "gray": [1, [], []]})
    (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    requests = [dict(index=i, name=FIXED, started_at=i, dns_finished_at=i+.1, rcode="NOERROR",
                     ip="127.0.0.1", backend="A", error=None, http_ms=20+i)
                for i in (1, 2)]
    records = {
        "client": [dict(event="client_ready", time=0, unix_time=0), *requests],
        "authority": [dict(event_type="dns_decision", run_id="local", name=FIXED, decision_at=1.05,
                           backend="A", ttl=5)],
        "actions": [dict(seed=None)],
    }
    for kind, rows in records.items():
        (tmp_path / f"stable-{kind}.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return tmp_path


def test_unseeded_archive_loads_from_root_and_skips_absent_scenario(unseeded_archive):
    _, runs = load_runs(unseeded_archive)
    assert [(run.seed, run.case) for run in runs] == [(None, "stable")]
    (unseeded_archive / "gray-client.jsonl").touch()
    with pytest.raises(FileNotFoundError):
        load_runs(unseeded_archive)


def test_partial_archive_plots_only_available_data(unseeded_archive, monkeypatch):
    pytest.importorskip("seaborn")
    from matplotlib import pyplot as plt

    _, runs = load_runs(unseeded_archive)
    summary = metrics(runs, FIXED)
    figures = set()

    def render(_, name, figure, **kwargs):
        figure.canvas.draw()
        figures.add(name)
        plt.close(figure)

    monkeypatch.setattr("tools.analyze.save_figure", render)
    plot(unseeded_archive, runs, [summary], [dict(scenario="stable", **summary)], [], [])
    assert {"01-gecikme", "09-p95-isi-haritasi"} <= figures
    assert not {"04-ttl-karsilastirma", "05-ariza", "06-gray-failure", "07-p6-secim-ttl",
                "12-p4-kural-p6-karsilastirma", "13-p6-ttl-dagilimi"} & figures


def test_generated_summary_preserves_verified_report(tmp_path):
    report = tmp_path / "RAPOR.md"
    report.write_bytes(b"Verified report\r\n")
    write_followup_report(tmp_path, [], [], [], [], [])
    assert report.read_bytes() == b"Verified report\r\n"
    assert (tmp_path / "OTOMATIK-OZET.md").is_file()
