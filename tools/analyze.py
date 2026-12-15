"""Seed'li NetPulse-DNS kayıtlarından teslim tablolarını ve grafikleri üret."""
import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
import json
from math import ceil
from pathlib import Path
from statistics import mean, median, quantiles

import yaml

P4_RULE = "p4-rule.lab.test"
P6 = "p6.lab.test"
FIXED = "p4-fixed.lab.test"
LONG = "p4-ttl30.lab.test"
LABELS = {
    "p1.lab.test": "P1", "p2.lab.test": "P2", "p3.lab.test": "P3 · TCP",
    "p4.lab.test": "P4 · TCP", "p5.lab.test": "P5 · 5 sn", P6: "P6 · ortak",
    FIXED: "P4 · 5 sn", LONG: "P4 · 30 sn", P4_RULE: "P4 · kural",
    "p5-rule.lab.test": "P5 · kural", "p6-fixed.lab.test": "P6 · 5 sn",
}
SCENARIOS = {
    "stable": "Kararlı", "jitter": "Dalgalanma", "near": "Yakın performans",
    "gradual": "Kademeli bozulma", "step": "Ani değişim", "outage": "Arıza",
    "gray": "Gray Failure", "ttl": "TTL karşılaştırması",
}


def read_jsonl(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


@dataclass
class Run:
    seed: int
    case: str
    origin: float
    unix_origin: float
    requests: dict
    decisions: dict
    events: list
    actions: list

    def effect(self, action):
        return next(row["effect_unix_time"] - self.unix_origin for row in self.actions
                    if row.get("action") == action and row["event"] == "action_completed")

    def health(self, status):
        change = next(row for row in self.events if row["event_type"] == "health_change"
                      and row["backend"] == "A" and row["status"] == status
                      and (status != "UP" or row["previous_status"] == "DOWN"))
        completed = next(row for row in self.events if row["event_type"] == "probe_round"
                         and row["round_id"] == change["round_id"])
        return completed["finished_at"] - self.origin


def load_runs(root):
    """Yalnızca planı, istek sayısını ve tek süreç kimliğini doğrulayan koşuları kabul et."""
    plan = json.loads((root / "plan.json").read_text(encoding="utf-8"))
    runs = []
    run_ids = set()
    for seed in plan["seeds"]:
        for case, (duration, _, _) in plan["scenarios"].items():
            prefix = root / f"seed-{seed}"
            ready, *requests = read_jsonl(prefix / f"{case}-client.jsonl")
            assert ready["event"] == "client_ready"
            events = read_jsonl(prefix / f"{case}-authority.jsonl")
            actions = read_jsonl(prefix / f"{case}-actions.jsonl")
            run_id = events[0]["run_id"]
            assert run_id not in run_ids and all(row["run_id"] == run_id for row in events)
            run_ids.add(run_id)
            by_name = defaultdict(list)
            decisions = defaultdict(list)
            for row in sorted(requests, key=lambda row: row["started_at"]):
                by_name[row["name"]].append(row)
            for row in events:
                if row["event_type"] == "dns_decision":
                    decisions[row["name"]].append(row)
            expected_names = set(plan["routes"])
            if case == "ttl":
                expected_names.add(LONG)
            count = ceil(duration / plan["interval_s"]) + 1
            assert set(by_name) == expected_names
            assert all([row["index"] for row in rows] == list(range(1, count + 1)) for rows in by_name.values())
            assert actions[0]["seed"] == seed
            assert set(decisions) <= expected_names
            runs.append(Run(seed, case, ready["time"], ready["unix_time"], by_name, decisions, events, actions))
    return plan, runs


def switches(stream):
    """Eksik yanıtlar seçim sayılmaz. Aynı kalıp doğal RR sıralamasında da ölçülür."""
    return sum(first != second for first, second in pairwise(value for value in stream if value is not None))


def cache_usage(requests, decisions):
    """Aynı ad ve DNS istek penceresindeki yetkili karar, resolver miss'ini gösterir."""
    pending = iter(decisions)
    decision = next(pending, None)
    hits = valid = unmatched = 0
    for request in requests:
        started, finished = request["started_at"], request["dns_finished_at"]
        while decision is not None and decision["decision_at"] < started:
            unmatched += 1
            decision = next(pending, None)
        answered_upstream = False
        while decision is not None and decision["decision_at"] <= finished:
            answered_upstream = True
            decision = next(pending, None)
        if request["rcode"] == "NOERROR" and request["ip"] is not None:
            valid += 1
            hits += not answered_upstream
    return hits, valid, unmatched + (decision is not None) + sum(1 for _ in pending)


def metrics(group, route):
    successful = []
    requests = failures = queries = hits = valid = unmatched = server_changes = dns_changes = origin_changes = 0
    for run in group:
        rows = run.requests[route]
        dns = run.decisions[route]
        ok = [row for row in rows if row["error"] is None and row["http_ms"] is not None]
        successful.extend(row["http_ms"] for row in ok)
        requests += len(rows)
        failures += len(rows) - len(ok)
        queries += len(dns)
        cached, valid_here, unrelated = cache_usage(rows, dns)
        hits += cached
        valid += valid_here
        unmatched += unrelated
        server_changes += switches(row["backend"] for row in ok)
        dns_changes += switches(row["ip"] for row in rows)
        origin_changes += switches(row["backend"] for row in dns)
    return dict(
        route=route, label=LABELS[route], runs=len(group), requests=requests,
        http_mean_ms=mean(successful) if successful else None,
        http_median_ms=median(successful) if successful else None,
        http_p95_ms=(quantiles(successful, n=100, method="inclusive")[94] if len(successful) > 1
                     else next(iter(successful), None)),
        failures=failures, failure_pct=100 * failures / requests,
        authoritative_queries=queries, queries_per_100_requests=100 * queries / requests,
        resolver_positive_answers=valid, resolver_inferred_hits=hits,
        resolver_hit_pct=100 * hits / valid if valid else None, unmatched_authority_queries=unmatched,
        authority_server_changes=origin_changes, dns_ip_changes=dns_changes, http_server_changes=server_changes,
        includes_rr_rotations=route in ("p1.lab.test", "p2.lab.test"),
    )


def transition_rows(run, route, backend_ips):
    """Gerçek yetkili yanıt değişimini aynı adın ilk DNS ve HTTP gözlemleriyle eşle."""
    dns = run.decisions[route]
    changes = [row for prev, row in pairwise(dns) if prev["backend"] != row["backend"] and row["backend"]]
    for index, row in enumerate(changes):
        end = changes[index + 1]["decision_at"] if index + 1 < len(changes) else float("inf")
        start, target = row["decision_at"], row["backend"]
        # Yetkili karar, kendisini tetikleyen isteğin başlangıcından sonra oluşabilir.
        requests = [r for r in run.requests[route] if start <= r["dns_finished_at"] < end]
        ip = backend_ips[target]
        first_dns = next((r["dns_finished_at"] for r in requests if r["ip"] == ip), None)
        first_http = next((r["http_finished_at"] for r in requests if r["backend"] == target and not r["error"]), None)
        yield dict(seed=run.seed, scenario=run.case, route=route, backend=target,
                   authority_at_s=start-run.origin,
                   authority_to_client_dns_s=None if first_dns is None else first_dns-start,
                   authority_to_client_http_s=None if first_http is None else first_http-start,
                   includes_rr_rotations=route in ("p1.lab.test", "p2.lab.test"))


def outage_rows(run, backend_ips):
    """Arıza başlangıcı, sağlık tespiti ve istemci geçişi farklı saat referanslarıdır."""
    stopped, restarted = run.effect("stop"), run.effect("start")
    down, up = run.health("DOWN"), run.health("UP")
    assert stopped <= down < up and restarted <= up
    for route, rows in run.requests.items():
        first_dns = first_http = origin = None
        if route != "p1.lab.test":
            # A tekrar sağlıklı olmadan önce görülen ilk alternatif yanıtı ara.
            fresh = [r for r in rows if down <= r["dns_finished_at"] - run.origin < up]
            first_dns = next((r["dns_finished_at"] - run.origin for r in fresh
                              if r["ip"] and r["ip"] != backend_ips["A"]), None)
            result = next((r for r in fresh if r["backend"] in ("B", "C") and not r["error"]
                           and r["http_finished_at"] - run.origin < up), None)
            if result:
                first_http = result["http_finished_at"] - run.origin
                origin = next((r["decision_at"] - run.origin for r in run.decisions[route]
                               if down <= r["decision_at"] - run.origin <= result["dns_finished_at"] - run.origin
                               and r["backend"] == result["backend"]), None)
        returned = next((r["http_finished_at"] - run.origin for r in rows if r["backend"] == "A"
                         and r["error"] is None and r["http_finished_at"] - run.origin >= restarted), None)
        yield dict(
            seed=run.seed, route=route, stop_at_s=stopped, down_at_s=down, restart_at_s=restarted, up_at_s=up,
            detection_after_stop_s=down-stopped, recovery_after_restart_s=up-restarted,
            first_alternate_dns_at_s=first_dns, first_alternate_http_at_s=first_http,
            client_alternate_after_detection_s=None if first_http is None else first_http-down,
            authority_to_client_http_s=None if origin is None else first_http-origin,
            first_returned_to_a_at_s=returned,
        )


def save_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        if rows:
            writer = csv.DictWriter(stream, rows[0].keys())
            writer.writeheader()
            writer.writerows({k: round(v, 5) if isinstance(v, float) else v for k, v in row.items()} for row in rows)


def analyze(root, output):
    config = yaml.safe_load((root / "lab.yaml").read_text(encoding="utf-8"))
    backend_ips = {entry["id"]: entry["address"] for entry in config["backends"]}
    plan, runs = load_runs(root)
    per_run, per_case, overall, ttl, outages, transitions, paired = [], [], [], [], [], [], []
    groups = defaultdict(list)
    for run in runs:
        for route in run.requests:
            groups[run.case, route].append(run)
            per_run.append(dict(seed=run.seed, scenario=run.case, **metrics([run], route)))
            transitions.extend(transition_rows(run, route, backend_ips))
            for source, records in (("authority", run.decisions[route]), ("resolver", run.requests[route])):
                distribution = Counter(row["ttl"] for row in records if row["ttl"] is not None)
                ttl.extend(dict(seed=run.seed, scenario=run.case, route=route, source=source, ttl_s=value, count=count)
                           for value, count in sorted(distribution.items()))
        if run.case == "outage":
            outages.extend(outage_rows(run, backend_ips))
    for (case, route), group in groups.items():
        per_case.append(dict(scenario=case, **metrics(group, route)))
    for route in plan["routes"]:
        overall.append(metrics(runs, route))
    rules = {(r["seed"], r["scenario"]): r for r in per_run if r["route"] == P4_RULE}
    for joint in (r for r in per_run if r["route"] == P6):
        rule = rules[joint["seed"], joint["scenario"]]
        paired.append(dict(seed=joint["seed"], scenario=joint["scenario"],
                           p6_minus_p4_mean_ms=joint["http_mean_ms"]-rule["http_mean_ms"],
                           p6_minus_p4_p95_ms=joint["http_p95_ms"]-rule["http_p95_ms"],
                           p6_minus_p4_failure_pp=joint["failure_pct"]-rule["failure_pct"],
                           p6_minus_p4_authoritative_queries=joint["authoritative_queries"]-rule["authoritative_queries"]))
    for name, rows in (("kosular", per_run), ("senaryolar", per_case), ("genel", overall),
                       ("ttl-dagilimi", ttl), ("ariza-zamanlari", outages), ("yonlendirme-gecisleri", transitions),
                       ("p6-p4-eslesmis", paired)):
        save_csv(output / f"{name}.csv", rows)
    return runs, overall, per_case, ttl, outages


def plot(output, runs, overall, cases, ttl, outages):
    """Grafiklerde CSV ile aynı toplulaştırmaları ve zaman referanslarını kullan."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D

    blue, teal, orange = "#314c74", "#00796f", "#b7442a"
    backend_colors = {"A": blue, "B": teal, "C": orange}
    strategy_colors = {P4_RULE: teal, P6: orange, FIXED: "#6a87ac",
                       "p5-rule.lab.test": "#8966a4", "p6-fixed.lab.test": "#c28753"}
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10, "axes.titlesize": 12,
                         "axes.labelcolor": "#23364c", "axes.edgecolor": "#aab6c3",
                         "axes.spines.top": False, "axes.spines.right": False,
                         "axes.axisbelow": True, "grid.color": "#dce4ec"})

    def finish(fig, filename, title):
        fig.suptitle(title, fontsize=16, fontweight="bold", color="#152b43")
        fig.savefig(output / f"{filename}.png", dpi=220, bbox_inches="tight", facecolor="white")
        plt.close(fig)

    def ranked_bars(ax, rows, key, x_label):
        bars = ax.barh([r["label"] for r in rows], [r[key] for r in rows], height=.65,
                       color=[strategy_colors.get(r["route"], blue) for r in rows])
        ax.bar_label(bars, fmt="%.1f", padding=4, fontsize=8)
        ax.margins(x=.18)
        ax.invert_yaxis()
        ax.grid(axis="x")
        ax.set_xlabel(x_label)

    fig, axes = plt.subplots(1, 2, figsize=(11, 5), layout="constrained")
    ranked_bars(axes[0], overall, "http_mean_ms", "Ortalama HTTP süresi (ms)")
    ranked_bars(axes[1], overall, "http_p95_ms", "P95 HTTP süresi (ms)")
    finish(fig, "01-gecikme", f"Başarılı HTTP isteklerinin gecikmesi · {len(runs)} koşu")

    fig, ax = plt.subplots(figsize=(7.5, 5), layout="constrained")
    ranked_bars(ax, overall, "failure_pct", "Başarısız istek oranı (%)")
    finish(fig, "02-basarisizlik", "İstemci isteklerinde başarısızlık")

    fig, ax = plt.subplots(figsize=(7.5, 5), layout="constrained")
    ranked_bars(ax, overall, "queries_per_100_requests", "100 istemci isteği başına yetkili DNS sorgusu")
    finish(fig, "03-dns-yuku", "Yetkili DNS sorgu yükü")

    ttl_routes = (FIXED, LONG, P4_RULE, "p5-rule.lab.test", "p6-fixed.lab.test", P6)
    ttl_rows = {row["route"]: row for row in cases if row["scenario"] == "ttl"}
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2), layout="constrained")
    ranked_bars(axes[0], [ttl_rows[route] for route in ttl_routes], "http_p95_ms", "P95 HTTP süresi (ms)")
    axes[1].set_xlabel("Yetkili DNS yanıtlarının payı (%)")
    for y, route in enumerate(ttl_routes):
        counts = Counter()
        for row in ttl:
            if row["scenario"] == "ttl" and row["route"] == route and row["source"] == "authority":
                counts[row["ttl_s"]] += row["count"]
        left = 0
        for value, color in zip((5, 10, 15, 30), ("#4575a1", "#008b7b", "#9c78ad", "#c45b36")):
            share = 100 * counts[value] / sum(counts.values())
            axes[1].barh(y, share, left=left, height=.65, color=color,
                         label=f"{value} sn" if y == 0 else None)
            left += share
    axes[1].set_yticks(range(len(ttl_routes)), [LABELS[route] for route in ttl_routes])
    axes[1].invert_yaxis()
    axes[1].legend(loc="upper center", bbox_to_anchor=(.5, -.16), ncols=4, fontsize=8)
    finish(fig, "04-ttl-karsilastirma", "Sabit ve dinamik TTL · aynı gecikme değişimi")

    cases_by_seed = {run.seed: run for run in runs if run.case == "outage"}
    fig, ax = plt.subplots(figsize=(10, 4.4), layout="constrained")
    marks = {FIXED: ("^", blue), P4_RULE: ("s", teal), P6: ("D", orange)}
    for y, (seed, run) in enumerate(cases_by_seed.items()):
        start, stop = run.effect("stop"), run.effect("start")
        down, up = run.health("DOWN"), run.health("UP")
        ax.barh(y, stop-start, left=0, color="#e9b5ad", height=.53)
        ax.plot([down-start, up-start], [y, y], color="#82544d", linewidth=2.4)
        ax.scatter([down-start, up-start], [y, y], marker="|", s=180, color="#3a2634", zorder=3)
        for route, (marker, color) in marks.items():
            row = next(r for r in outages if r["seed"] == seed and r["route"] == route)
            if row["first_alternate_http_at_s"] is not None:
                offset = {FIXED: -.17, P4_RULE: 0, P6: .17}[route]
                ax.scatter(row["first_alternate_http_at_s"]-start, y+offset, marker=marker, color=color, zorder=4)
    ax.set_yticks(range(len(cases_by_seed)), [str(seed) for seed in cases_by_seed])
    ax.set(xlabel="A durduktan sonra geçen süre (sn)", ylabel="NetEm tohumu")
    ax.set_ylim(-.5, len(cases_by_seed)-.5)
    ax.grid(axis="x")
    legends = [Line2D([], [], linewidth=8, color="#e9b5ad", label="A kapalı"),
               Line2D([], [], marker="|", color="#82544d", label="DNS sağlık tespit aralığı")]
    legends += [Line2D([], [], marker=marker, color=color, linestyle="none", label=LABELS[route] + " · ilk alternatif HTTP")
                for route, (marker, color) in marks.items()
                if any(r["route"] == route and r["first_alternate_http_at_s"] is not None for r in outages)]
    ax.legend(handles=legends, loc="upper center", bbox_to_anchor=(.5, -.19), ncols=2, fontsize=9)
    finish(fig, "05-ariza", "Arıza tespiti, ilk alternatif bağlantı ve toparlanma")

    gray = [run for run in runs if run.case == "gray"]
    fig, axes = plt.subplots(len(gray), 1, figsize=(9, 6), sharex=True, sharey=True, layout="constrained")
    for ax, run in zip(axes, gray):
        rows = [r for r in run.events if r["event_type"] == "probe_sample" and r["backend"] == "A"
                and r["measured_at"] >= run.origin]
        times = [r["measured_at"] - run.origin for r in rows]
        ax.plot(times, [r["tcp_connect_ms"] for r in rows], "o-", color=blue, markersize=3, label="TCP")
        ax.plot(times, [r["http_ttfb_ms"] for r in rows], "o-", color=orange, markersize=3, label="HTTP TTFB")
        ax.axvline(run.effect("http"), color="#667586", linestyle="--", linewidth=1)
        ax.text(.01, .76, str(run.seed), transform=ax.transAxes, color=blue)
        ax.grid(axis="y")
    axes[0].legend(loc="center right")
    axes[-1].set_xlabel("İstemci başlangıcından sonra geçen süre (sn)")
    fig.supylabel("Gecikme (ms)")
    finish(fig, "06-gray-failure", "Gray Failure sırasında A sunucusunun TCP ve HTTP ölçümleri")

    seed = runs[0].seed
    picked = [run for run in runs if run.seed == seed and run.case in ("jitter", "step", "gray", "ttl")]
    fig, grid = plt.subplots(2, 2, figsize=(10, 6.6), sharey=True, layout="constrained")
    for ax, run in zip(grid.flat, picked):
        rows = run.requests[P6]
        ax.set_title(SCENARIOS[run.case], loc="left")
        ax.plot([r["elapsed_s"] for r in rows], [r["ttl"] for r in rows], color="#acb8c1", linewidth=1)
        for backend, color in backend_colors.items():
            connected = [r for r in rows if r["backend"] == backend and r["error"] is None]
            ax.scatter([r["elapsed_s"] for r in connected], [r["ttl"] for r in connected], s=16, color=color)
        decisions = run.decisions[P6]
        ax.scatter([d["decision_at"] - run.origin for d in decisions], [d["ttl"] for d in decisions],
                   marker="x", s=46, color="#142a44")
        ax.set(xlabel="İstemci başlangıcından sonra (sn)", ylim=(-1, 33))
        ax.grid(axis="y")
    labels = [Line2D([], [], color=c, marker="o", linestyle="none", label=f"HTTP {key}")
              for key, c in backend_colors.items()]
    labels.append(Line2D([], [], color="#142a44", marker="x", linestyle="none", label="Yetkili TTL"))
    grid[0, 0].legend(handles=labels, fontsize=7, ncols=2, loc="lower left")
    fig.supylabel("DNS yanıtındaki TTL (sn)")
    finish(fig, "07-p6-secim-ttl", f"P6 sunucu seçimi ve TTL · tohum {seed}")

    fig, ax = plt.subplots(figsize=(8, 5.3), layout="constrained")
    for y, row in enumerate(r for r in overall if r["route"] in strategy_colors):
        ax.scatter(row["queries_per_100_requests"], row["http_p95_ms"], s=90,
                   color=strategy_colors[row["route"]])
        ax.annotate(row["label"], (row["queries_per_100_requests"], row["http_p95_ms"]),
                    xytext=(7, -11 if y % 2 else 8), textcoords="offset points", fontsize=9)
    ax.margins(x=.25, y=.2)
    ax.set(xlabel="100 istemci isteği başına yetkili DNS sorgusu", ylabel="Başarılı HTTP isteklerinde P95 (ms)")
    ax.grid()
    finish(fig, "08-odunlesim", "DNS sorgu yükü ve istemci gecikmesi")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment", type=Path, help="Seed klasörlerini içeren deney dizini")
    args = parser.parse_args()
    output = args.experiment / "analysis"
    output.mkdir(exist_ok=True)
    plot(output, *analyze(args.experiment, output))
    print(output.resolve())


if __name__ == "__main__":
    main()
