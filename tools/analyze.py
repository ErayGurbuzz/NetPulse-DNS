"""NetPulse-DNS kayıtlarından teslim tablolarını ve grafikleri üret."""
import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from itertools import pairwise
import json
from math import ceil
from pathlib import Path
from statistics import mean, median, quantiles

import yaml

P4_RULE = "p4-rule.lab.test"
P6 = "p6.lab.test"
V0 = "p6-v0.lab.test"
V0_FIXED = "p6-v0-fixed.lab.test"
V1_FIXED = "p6-fixed.lab.test"
FIXED = "p4-fixed.lab.test"
LONG = "p4-ttl30.lab.test"
LABELS = {
    "p1.lab.test": "P1", "p2.lab.test": "P2", "p3.lab.test": "P3 · TCP",
    "p4.lab.test": "P4 · TCP", "p5.lab.test": "P5 · 5 sn", P6: "P6 · ortak",
    "app.lab.test": "Varsayılan rota", "p3-cache.lab.test": "P3 · 15 sn", "p3-ttfb.lab.test": "P3 · TTFB",
    FIXED: "P4 · 5 sn", LONG: "P4 · 30 sn", P4_RULE: "P4 · kural",
    "p5-rule.lab.test": "P5 · kural", V1_FIXED: "P6 · 5 sn",
    V0: "P6-v0 · ortak", V0_FIXED: "P6-v0 · 5 sn",
}
BASE_COLORS = dict(P1="#4b6072", P2="#a75b16", P3="#187a70", P4="#6553a2", P5="#a2446f", P6="#25679f")
VARIANTS = {
    FIXED: (.36, "o", "--"), LONG: (.53, "s", ":"), P4_RULE: (0, "^", "-"),
    "p4.lab.test": (.16, "^", "-."), "p5.lab.test": (.30, "o", "--"),
    "p5-rule.lab.test": (0, "P", "-"), "p6-fixed.lab.test": (.36, "s", "--"), P6: (0, "D", "-"),
}
SCENARIOS = {
    "stable": "Kararlı", "jitter": "Dalgalanma", "near": "Yakın performans",
    "gradual": "Kademeli bozulma", "step": "Ani değişim", "outage": "Arıza",
    "gray": "Gray Failure", "ttl": "TTL karşılaştırması", "outage-late": "Arıza · geç faz",
}


def read_jsonl(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


@dataclass
class Run:
    seed: int | None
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
    for seed in plan.get("seeds") or [None]:
        prefix = root if seed is None else root / f"seed-{seed}"
        for case, (duration, _, _) in plan["scenarios"].items():
            paths = [prefix / f"{case}-{kind}.jsonl" for kind in ("client", "authority", "actions")]
            # Tamamen eksik bir koşuyu atla. Yarım kayıt kümesini geçerli koşu sayma.
            missing = [path for path in paths if not path.is_file()]
            if len(missing) == len(paths):
                continue
            if missing:
                raise FileNotFoundError(f"Eksik koşu kaydı: {missing[0]}")
            ready, *requests = read_jsonl(paths[0])
            assert ready["event"] == "client_ready"
            events = read_jsonl(paths[1])
            actions = read_jsonl(paths[2])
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
            expected_names = set(plan.get("route_overrides", {}).get(case, plan["routes"]))
            if case == "ttl":
                expected_names.add(LONG)
            count = ceil(duration / plan["interval_s"]) + 1
            assert set(by_name) == expected_names
            assert all([row["index"] for row in rows] == list(range(1, count + 1)) for rows in by_name.values())
            assert actions[0]["seed"] == seed
            assert set(decisions) <= expected_names
            runs.append(Run(seed, case, ready["time"], ready["unix_time"], by_name, decisions, events, actions))
    if not runs:
        raise ValueError("Arşivde analiz edilecek koşu bulunamadı")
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
        # Aynı pencereyi RR dahil bütün rotalara uygula. Önbellekteki alternatif de gözlemdir.
        fresh = [r for r in rows if down <= r["dns_finished_at"] - run.origin < up]
        first_dns = next((r["dns_finished_at"] - run.origin for r in fresh
                          if r["ip"] and r["ip"] != backend_ips["A"]), None)
        result = next((r for r in fresh if r["backend"] in ("B", "C") and not r["error"]
                       and r["http_finished_at"] - run.origin < up), None)
        if result:
            first_http = result["http_finished_at"] - run.origin
            latest = next((r for r in reversed(run.decisions[route])
                           if r["decision_at"] <= result["dns_finished_at"]), None)
            if latest and latest["backend"] == result["backend"]:
                origin = latest["decision_at"] - run.origin
        after_stop = next((r["http_finished_at"] - run.origin for r in rows
                           if stopped <= r["started_at"] - run.origin
                           and r["backend"] in ("B", "C") and not r["error"]), None)
        early = after_stop if after_stop is not None and after_stop < up else None
        returned = next((r["http_finished_at"] - run.origin for r in rows if r["backend"] == "A"
                         and r["error"] is None and r["http_finished_at"] - run.origin >= restarted), None)
        preceding = next((r for r in reversed(run.decisions[route])
                          if r["decision_at"] - run.origin < stopped), None)
        remaining = (max(0, preceding["decision_at"] - run.origin + preceding["ttl"] - stopped)
                     if preceding and preceding["ttl"] is not None else None)
        yield dict(
            seed=run.seed, route=route, stop_at_s=stopped, down_at_s=down, restart_at_s=restarted, up_at_s=up,
            detection_after_stop_s=down-stopped, recovery_after_restart_s=up-restarted,
            first_alternate_dns_at_s=first_dns, first_alternate_http_at_s=first_http,
            client_alternate_after_detection_s=None if first_http is None else first_http-down,
            authority_to_client_http_s=None if origin is None else first_http-origin,
            first_returned_to_a_at_s=returned, first_alternate_started_after_stop_http_at_s=early,
            first_alternate_after_stop_any_http_at_s=after_stop,
            authority_backend_before_stop=preceding["backend"] if preceding else None,
            authority_ttl_remaining_at_stop_s=remaining,
        )


def save_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        if rows:
            writer = csv.DictWriter(stream, rows[0].keys())
            writer.writeheader()
            writer.writerows({k: round(v, 5) if isinstance(v, float) else v for k, v in row.items()} for row in rows)


def predictive_windows(run):
    """Yalnız TTL içinde başlayan ve tamamlanmış turla yayımlanan probe'ları değerlendir."""
    rounds = {r["round_id"]: r["finished_at"] for r in run.events if r["event_type"] == "probe_round"}
    samples = [r for r in run.events if r["event_type"] == "probe_sample" and r["round_id"] in rounds]
    end = min(max(rounds.values()), max(r["http_finished_at"] for rows in run.requests.values() for r in rows))
    for decision in run.decisions.get(P6, ()):
        host, ttl, at = (decision[k] for k in ("backend", "ttl", "decision_at"))
        if not host or ttl is None:
            continue
        chosen = next(r for r in decision["meta"]["candidates"] if (r["backend"], r["ttl"]) == (host, ttl))
        boundary = at + ttl
        complete = boundary <= end
        future = [r for r in samples if r["backend"] == host and at <= r["started_at"]
                  and rounds[r["round_id"]] < boundary and rounds[r["round_id"]] <= end]
        values = [r["http_ttfb_ms"] for r in future if r["success"] and r["http_ttfb_ms"] is not None]
        actual = mean(values) if values else None
        # Kısmi pencere için tanısal ortalama saklanır. Hata hesabına yalnız tam pencere girer.
        error = actual - chosen["mean_ms"] if complete and actual is not None else None
        yield dict(seed=run.seed, scenario=run.case, sequence=decision["sequence"], backend=host,
                   decision_at_s=at-run.origin, ttl_s=ttl, window_end_s=boundary-run.origin,
                   cutoff_s=end-run.origin, complete=complete, probes=len(future), successful=len(values),
                   unavailable=sum(not r["success"] for r in future),
                   predicted_ms=chosen["mean_ms"], observed_success_ms=actual,
                   signed_error_ms=error, absolute_error_ms=abs(error) if error is not None else None)


def predictive_tables(output, runs, query_cost):
    windows = [row for run in runs for row in predictive_windows(run)]
    if not windows:
        return [], []
    save_csv(output / "p6-pencereler.csv", windows)
    grouped = defaultdict(list)
    for row in windows:
        grouped[row["scenario"]].append(row)
    summary = []
    for scenario, rows in (*grouped.items(), ("all", windows)):
        full = [r for r in rows if r["complete"]]
        # Erişilemeyen probe'ları sıfır gecikme sayma. Hatasız pencereleri ayrıca özetle.
        valid = [r for r in full if r["signed_error_ms"] is not None]
        healthy = [r for r in valid if r["unavailable"] == 0]
        avg = lambda records, key: mean(r[key] for r in records) if records else None
        summary.append(dict(scenario=scenario, complete=len(full), censored=len(rows)-len(full),
                            scorable=len(valid), healthy_scorable=len(healthy),
                            complete_windows_with_unavailability=sum(r["unavailable"] > 0 for r in full),
                            unavailable_probes=sum(r["unavailable"] for r in full),
                            completed_probes=sum(r["probes"] for r in full),
                            mae_ms=avg(valid, "absolute_error_ms"), bias_ms=avg(valid, "signed_error_ms"),
                            healthy_mae_ms=avg(healthy, "absolute_error_ms"),
                            healthy_bias_ms=avg(healthy, "signed_error_ms")))
    save_csv(output / "p6-tahmin-ozeti.csv", summary)
    sensitivity = []
    for run in runs:
        for d in run.decisions.get(P6, ()):
            # Aynı karar bağlamını yeniden puanla. Farklı TTL'nin gelecekteki sorgu saatleri burada simüle edilmez.
            if d["reason"] != "minimum_cache_horizon_cost":
                continue
            eligible = [r for r in d["meta"]["candidates"] if r["samples"] >= query_cost["min_samples"]]
            for factor in (0, .5, 1, 1.5):
                def score(row):
                    return row["cost_ms"] + (factor-1)*query_cost["query_cost_ms_seconds"]/row["ttl"]
                chosen = min(eligible, key=score)
                sensitivity.append(dict(seed=run.seed, scenario=run.case, sequence=d["sequence"],
                                        dns_cost_ms_seconds=factor*query_cost["query_cost_ms_seconds"],
                                        backend=chosen["backend"], ttl_s=chosen["ttl"], total_ms=score(chosen),
                                        logged_ttl_s=d["ttl"], logged_backend=d["backend"]))
    save_csv(output / "p6-dns-duyarlilik.csv", sensitivity)
    return summary, sensitivity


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
        if run.case in ("outage", "outage-late"):
            outages.extend(dict(scenario=run.case, **row) for row in outage_rows(run, backend_ips))
    for (case, route), group in groups.items():
        per_case.append(dict(scenario=case, **metrics(group, route)))
    main_runs = [run for run in runs if run.case not in plan.get("route_overrides", {})]
    for route in plan["routes"]:
        comparable = [run for run in main_runs if route in run.requests]
        if comparable:
            overall.append(metrics(comparable, route))
    rules = {(r["seed"], r["scenario"]): r for r in per_run if r["route"] == P4_RULE}
    for joint in (r for r in per_run if r["route"] == P6):
        rule = rules.get((joint["seed"], joint["scenario"]))
        if rule is None:
            continue
        def difference(field):
            a, b = joint[field], rule[field]
            return None if a is None or b is None else a-b

        paired.append(dict(seed=joint["seed"], scenario=joint["scenario"],
                           p6_minus_p4_mean_ms=difference("http_mean_ms"),
                           p6_minus_p4_p95_ms=difference("http_p95_ms"),
                           p6_minus_p4_failure_pp=joint["failure_pct"]-rule["failure_pct"],
                           p6_minus_p4_authoritative_queries=joint["authoritative_queries"]-rule["authoritative_queries"]))
    for name, rows in (("kosular", per_run), ("senaryolar", per_case), ("genel", overall),
                       ("ttl-dagilimi", ttl), ("ariza-zamanlari", outages), ("yonlendirme-gecisleri", transitions),
                       ("p6-p4-eslesmis", paired)):
        save_csv(output / f"{name}.csv", rows)
    return runs, overall, per_case, ttl, outages


def final_analysis(output, runs, cases, outages):
    """Sabit TTL ve dinamik TTL farklarını aynı tohum ve senaryo içinde karşılaştır."""
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    import pandas as pd
    import seaborn as sns

    comparisons = ((V0_FIXED, V1_FIXED), (V1_FIXED, FIXED), (V0_FIXED, FIXED),
                   (V0, V0_FIXED), (P6, V1_FIXED), (P4_RULE, FIXED), (V0, P6))

    def combined(row):
        good = row["requests"] - row["failures"]
        return ((row["http_mean_ms"] or 0) * good + 1000 * row["failures"]) / row["requests"]

    fields = ("http_mean_ms", "http_median_ms", "http_p95_ms", "failure_pct",
              "queries_per_100_requests", "http_server_changes", "combined_ms")
    paired, controls = [], []
    by_run = {(r.seed, r.case): r for r in runs}
    for run in runs:
        if run.case == "stable-solo":
            shared_run = by_run.get((run.seed, "stable"))
            if shared_run is None or V1_FIXED not in shared_run.requests:
                continue
            one = run.requests[V1_FIXED]
            shared = shared_run.requests[V1_FIXED][:len(one)]

            def p95(rows, field):
                values = [r[field] for r in rows if not r["error"] and r[field] is not None]
                return quantiles(values, n=100, method="inclusive")[94] if len(values) > 1 else next(iter(values), None)

            controls.append(dict(seed=run.seed, samples=len(one), solo_p95_ms=p95(one, "http_ms"),
                                 shared_p95_ms=p95(shared, "http_ms"), solo_dns_p95_ms=p95(one, "dns_ms"),
                                 shared_dns_p95_ms=p95(shared, "dns_ms"),
                                 solo_errors=sum(r["error"] is not None for r in one),
                                 shared_errors=sum(r["error"] is not None for r in shared)))
            continue
        scored = {route: metrics([run], route) for route in run.requests}
        for row in scored.values():
            row["combined_ms"] = combined(row)
        for left, right in comparisons:
            if left not in scored or right not in scored:
                continue
            a, b = scored[left], scored[right]
            paired.append(dict(seed=run.seed, scenario=run.case, route=left, reference=right,
                               **{field: None if a[field] is None or b[field] is None else a[field]-b[field]
                                  for field in fields}))
    save_csv(output / "nihai-eslesmis-farklar.csv", paired)
    save_csv(output / "rota-yuk-kontrolu.csv", controls)

    names = {**SCENARIOS, "stationary-jitter": "Eşit ortalamalı jitter"}
    final_labels = {**LABELS, P6: "P6-v1 · ortak", V1_FIXED: "P6-v1 · 5 sn"}
    colors = policy_palette()
    palette = {final_labels[route]: colors[label] for route, label in LABELS.items()}
    by_case = defaultdict(list)
    for row in cases:
        if row["scenario"] != "stable-solo":
            by_case[row["scenario"]].append(dict(row, label=final_labels[row["route"]], combined_ms=combined(row)))
    sns.set_theme(style="whitegrid")
    fig, axes = plt.subplots(2, 3, figsize=(13, 7), layout="constrained")
    points = []
    x, y = "queries_per_100_requests", "combined_ms"
    xmax = max((row[x] for rows in by_case.values() for row in rows), default=1) or 1
    ymax = max((row[y] for rows in by_case.values() for row in rows), default=1) or 1
    for ax, (case, rows) in zip(axes.flat, by_case.items()):
        for row in rows:
            # Etkin sınır hem birleşik maliyeti hem sorgu yükünü en aza indirir.
            row["pareto"] = not any(a[x] <= row[x] and a[y] <= row[y] and
                                    (a[x] < row[x] or a[y] < row[y]) for a in rows)
        points.extend(rows)
        sns.scatterplot(data=pd.DataFrame(rows), x=x, y=y, hue="label", style="pareto", palette=palette,
                        s=78, ax=ax, legend=ax is axes.flat[0])
        ax.set(title=names[case], xlabel="100 istekte yetkili DNS", ylabel="Birleşik istemci maliyeti (ms)",
               xlim=(0, 1.12*xmax), ylim=(0, 1.12*ymax))
    for ax in axes.flat[len(by_case):]:
        ax.set_visible(False)
    if by_case:
        handles, labels = axes.flat[0].get_legend_handles_labels()
        axes.flat[0].get_legend().remove()
        legend = [(h, {"True": "Pareto sınırında", "False": "Baskılanan"}.get(k, k))
                  for h, k in zip(handles, labels) if k not in ("label", "pareto")]
        fig.legend(*zip(*legend), loc="outside lower center", ncol=6, fontsize=8, frameon=False)
        save_figure(output, "nihai-pareto", fig)
    else:
        plt.close(fig)
    save_csv(output / "nihai-pareto.csv", points)
    plot_outages(output, runs, outages, label_map=final_labels)

    lines = ["# NetPulse-DNS nihai deney karşılaştırması", "",
             "P6-v1 mevcut P6'dır. P6-v0 yalnız belirsizlik cezasını çıkarır. "
             "İki varyant da aynı risk terimini ve sağlık/ısınma kurallarını kullanır.", "",
             "Başarısız tüm istekler birleşik maliyete 1.000 ms olarak girer. "
             "Ortalama, medyan ve P95 sütunları yalnız başarılı HTTP sürelerine aittir.", "",
             "| Senaryo | Rota | Ort. / medyan / P95 (ms) | Hata % | DNS / 100 | HTTP geçişi | Birleşik (ms) | Pareto |",
             "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |"]

    def fmt(value):
        return "—" if value is None else f"{value:.2f}".replace(".", ",")

    for row in points:
        latency = " / ".join(fmt(row[k]) for k in fields[:3])
        lines.append(f'| {names[row["scenario"]]} | {row["label"]} | {latency} | {fmt(row["failure_pct"])} | '
                     f'{fmt(row[x])} | {row["http_server_changes"]} | {fmt(row[y])} | {"Evet" if row["pareto"] else "—"} |')
    lines += ["", "## Arıza ve rota yükü", "",
              "Süre, fiziksel duruştan sonra başlayan ilk başarılı alternatif HTTP isteğinin bitişine kadardır. "
              "UP öncesindeki geçiş ile koşu sonuna kadar gözlenen geçiş ayrı verildi.", "",
              "| Faz | Tohum | Rota | UP öncesi ilk alternatif (sn) | Koşu sonuna kadar ilk alternatif (sn) |",
              "| --- | ---: | --- | ---: | ---: |"]
    for r in outages:
        end = r["first_alternate_started_after_stop_http_at_s"]
        any_end = r["first_alternate_after_stop_any_http_at_s"]
        lines.append(f'| {names[r["scenario"]]} | {r["seed"]} | {final_labels[r["route"]]} | '
                     f'{fmt(None if end is None else end-r["stop_at_s"])} | '
                     f'{fmt(None if any_end is None else any_end-r["stop_at_s"])} |')
    lines += ["", "Kararlı senaryodaki ilk 49 istek ile aynı tohumlu tek-rota kontrolü eşleştirildi. "
              "Bu kontrol yalnız kararlı P6-v1 sabit TTL rotasını kapsar.", "",
              "| Tohum | Paylaşımlı / tek-rota HTTP P95 (ms) | Paylaşımlı / tek-rota DNS P95 (ms) | Hata |",
              "| ---: | ---: | ---: | ---: |"]
    for row in controls:
        lines.append(f'| {row["seed"]} | {fmt(row["shared_p95_ms"])} / {fmt(row["solo_p95_ms"])} | '
                     f'{fmt(row["shared_dns_p95_ms"])} / {fmt(row["solo_dns_p95_ms"])} | '
                     f'{row["shared_errors"]} / {row["solo_errors"]} |')
    lines += ["", output_links(output, ("Eşleşmiş farklar", "nihai-eslesmis-farklar.csv"),
                              ("TTL dağılımı", "ttl-dagilimi.csv"), ("Pareto grafiği", "nihai-pareto.svg"),
                              ("Arıza grafiği", "05-ariza.svg"), ("Arıza zamanları", "ariza-zamanlari.csv"))]
    if (output.parent / "diagnosis" / "RAPOR.md").is_file():
        lines.append("[P6-v2 çevrimdışı teşhisi](../diagnosis/RAPOR.md)")
    write_generated_summary(output, lines)


def policy_palette():
    from matplotlib.colors import to_rgb

    # Her politika rengi TTL çeşidine göre aynı oranda beyaza yaklaştırılır.
    return {**{label: tuple(v + VARIANTS.get(route, (0,))[0] * (1-v)
                            for v in to_rgb(BASE_COLORS.get(route[:2].upper(), "#64748b")))
               for route, label in LABELS.items()},
            LABELS[V0]: "#28685c", LABELS[V0_FIXED]: "#6d958c"}


def plot(output, runs, overall, cases, ttl, outages):
    """Aynı ölçümleri beyaz zeminli PNG ve düzenlenebilir SVG olarak çiz."""
    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import colors, pyplot as plt
    from matplotlib.lines import Line2D
    from matplotlib.ticker import FuncFormatter, MaxNLocator, PercentFormatter
    import pandas as pd
    import seaborn as sns

    ink, muted, grid = "#243447", "#637285", "#dfe5ec"
    # Bir algoritmanın TTL çeşitleri aynı rengin tonlarını ve ayrı işaretleri kullanır.
    palette, route_markers, line_styles = policy_palette(), {}, {}
    for route, label in LABELS.items():
        _, route_markers[label], line_styles[label] = VARIANTS.get(route, (0, "o", "-"))

    sns.set_theme(style="whitegrid", font="DejaVu Sans", rc={
        "figure.facecolor": "white", "axes.facecolor": "white", "savefig.facecolor": "white",
        "text.color": ink, "axes.labelcolor": ink, "axes.edgecolor": "#b7c3cf",
        "xtick.color": muted, "ytick.color": ink, "grid.color": grid,
        "axes.spines.top": False, "axes.spines.right": False, "svg.fonttype": "none",
        "font.size": 10, "axes.titlesize": 11, "axes.labelsize": 10,
        "xtick.labelsize": 9, "ytick.labelsize": 9, "legend.fontsize": 9,
    })

    routes = [row["route"] for row in overall]
    labels = [LABELS[route] for route in routes]
    seeds = list(dict.fromkeys(run.seed for run in runs))
    seed_markers = {str(seed): ("o", "s", "^", "P", "X")[i % 5] for i, seed in enumerate(seeds)}
    offsets = {str(seed): (i - (len(seeds) - 1) / 2) * .20 for i, seed in enumerate(seeds)}
    seed_key = [
        Line2D([], [], marker=marker, linestyle="none", color=ink, markerfacecolor="white",
               label="Tohumsuz" if seed == "None" else seed)
        for seed, marker in seed_markers.items()
    ]
    caption = "İşaretler tek tek NetEm tekrarlarını gösterir"
    tick = FuncFormatter(lambda value, _: f"{value:g}".replace(".", ",").replace("-", "−"))

    def number(value):
        return f"{value:.2f}".replace(".", ",")

    def finish(fig, filename, title, note=None, handles=()):
        fig.suptitle(title, fontweight="bold", fontsize=15)
        if handles:
            fig.legend(handles=handles, title=note, loc="outside lower center",
                       ncols=min(len(handles), 4), frameon=False)
        elif note:
            fig.suptitle(f"{title}\n{note}", fontsize=13)
        save_figure(output, filename, fig, bbox_inches="tight")

    def horizontal_points(ax, points, key, order, group="label"):
        # Düşey kaydırma tekrarlara ait aynı ölçüm değerlerinin görünür kalmasını sağlar.
        positions = {label: i for i, label in enumerate(order)}
        data = [{**row, "position": positions[row[group]] + offsets[row["seed"]]} for row in points
                if row[group] in positions and row[key] is not None]
        if data:
            sns.scatterplot(data=pd.DataFrame(data), x=key, y="position", style="seed",
                            markers=seed_markers, color="white", edgecolor=ink, linewidth=.8,
                            s=27, legend=False, zorder=4, clip_on=False, ax=ax)

    def bars(ax, rows, key, x_label, points, limit=None):
        rows = [row for row in rows if row[key] is not None]
        points = [row for row in points if row[key] is not None]
        order = [row["label"] for row in rows]
        sns.barplot(data=pd.DataFrame(rows), y="label", x=key, hue="label", order=order,
                    palette=palette, saturation=1, legend=False, errorbar=None, width=.68, ax=ax)
        horizontal_points(ax, points, key, order)
        high = max(row[key] for row in (*rows, *points))
        ax.set(xlim=(0, limit or max(high * 1.22, .01)), xlabel=x_label, ylabel="")
        ax.xaxis.set_major_formatter(tick)
        ax.grid(False, axis="y")
        for y, row in enumerate(rows):
            ax.text(.99, y, number(row[key]), transform=ax.get_yaxis_transform(),
                    va="center", ha="right", fontsize=8)

    by_case = {(row["scenario"], row["route"]): row for row in cases}
    # Özet çubuklar mevcut hesaplardan gelir. İşaretler aynı hesabın tohum başına sonucudur.
    groups = {(seed, route): [r for r in runs if r.seed == seed and route in r.requests]
              for seed in seeds for route in routes}
    repeats = [dict(seed=str(seed), **metrics(group, route)) for (seed, route), group in groups.items() if group]
    delay_limit = max((r["http_p95_ms"] for r in (*overall, *repeats) if r["http_p95_ms"] is not None), default=0) * 1.23
    if any(r["http_p95_ms"] is not None for r in overall):
        fig, axes = plt.subplots(1, 2, figsize=(11.2, 5), sharex=True, layout="constrained")
        bars(axes[0], overall, "http_mean_ms", "Ortalama HTTP gecikmesi (ms)", repeats, delay_limit)
        bars(axes[1], overall, "http_p95_ms", "P95 HTTP gecikmesi (ms)", repeats, delay_limit)
        finish(fig, "01-gecikme", f"Başarılı HTTP isteklerinin gecikmesi · {len(runs)} koşu", caption, seed_key)

    for filename, title, key, x_label in (
        ("02-basarisizlik", "Başarısız HTTP istekleri", "failure_pct", "Başarısız istek oranı (%)"),
        ("03-dns-yuku", "Yetkili DNS sorgu yükü", "queries_per_100_requests", "100 istemci isteği başına yetkili sorgu"),
    ):
        if not overall:
            break
        fig, ax = plt.subplots(figsize=(7.8, 5), layout="constrained")
        bars(ax, overall, key, x_label, repeats)
        finish(fig, filename, title, caption, seed_key)

    ttl_routes = [route for route in (FIXED, LONG, P4_RULE, "p5-rule.lab.test", V1_FIXED, P6)
                  if ("ttl", route) in by_case and by_case["ttl", route]["http_p95_ms"] is not None]
    if ttl_routes:
        ttl_runs = [run for run in runs if run.case == "ttl"]
        ttl_repeats = [dict(seed=str(run.seed), **metrics([run], route)) for run in ttl_runs
                       for route in ttl_routes if route in run.requests]
        # İlk başarılı B yanıtı gözlenmeyen rota için süre üretilmez.
        first_b = []
        for run in ttl_runs:
            for route in ttl_routes:
                first = next((row for row in run.requests.get(route, ())
                              if row["backend"] == "B" and row["error"] is None), None)
                if first is not None:
                    first_b.append(dict(seed=str(run.seed), label=LABELS[route],
                                        time=first["http_finished_at"] - run.origin))
        observed = {row["label"] for row in first_b}
        ttl_times = [dict(label=LABELS[route],
                          time=median(row["time"] for row in first_b if row["label"] == LABELS[route]))
                     for route in ttl_routes if LABELS[route] in observed]
        fig, axes = plt.subplots(1, 2 if first_b else 1, figsize=(11.2, 4), squeeze=False, layout="constrained")
        bars(axes[0, 0], [by_case["ttl", route] for route in ttl_routes],
             "http_p95_ms", "P95 HTTP gecikmesi (ms)", ttl_repeats)
        if first_b:
            bars(axes[0, 1], ttl_times, "time", "B’den ilk başarılı HTTP yanıtı · medyan (sn)", first_b)
        finish(fig, "04-ttl-karsilastirma", "Sabit ve dinamik TTL · TTL karşılaştırma senaryosu", caption, seed_key)

    plot_outages(output, runs, outages)

    gray = [run for run in runs if run.case == "gray"]
    if gray:
        fig, axes = plt.subplots(len(gray), 1, figsize=(9.4, 6.2), sharex=True, sharey=True,
                                 squeeze=False, layout="constrained")
        for ax, run in zip(axes.flat, gray):
            rows = [row for row in run.events if row["event_type"] == "probe_sample"
                    and row["backend"] == "A" and row["measured_at"] >= run.origin]
            times = [row["measured_at"] - run.origin for row in rows]
            ax.plot(times, [row["tcp_connect_ms"] for row in rows], "o--",
                    color="#3a587b", markersize=3, label="TCP bağlantısı")
            ax.plot(times, [row["http_ttfb_ms"] for row in rows], "o-",
                    color="#ae561d", markersize=3, label="HTTP TTFB")
            ax.axvline(run.effect("http"), color=muted, linestyle=":", label="Yapay HTTP gecikmesi başlıyor")
            ax.set(title=f"NetEm tohumu {run.seed}" if run.seed is not None else "Tohumsuz koşu", ylim=(0, None))
            ax.xaxis.set_major_formatter(tick)
            ax.yaxis.set_major_formatter(tick)
        axes[-1, 0].set_xlabel("İstemci başlangıcından sonra geçen süre (sn)")
        fig.supylabel("Gecikme (ms)")
        finish(fig, "06-gray-failure", "Gray Failure sırasında A sunucusunun ölçümleri",
               handles=axes[0, 0].get_legend_handles_labels()[0])

    picked = [run for run in runs if run.case in ("jitter", "outage") and P6 in run.requests]
    if picked:
        backend_colors = {"A": "#536779", "B": "#177167", "C": "#8f5b1e"}
        fig, axes = plt.subplots(ceil(len(picked)/2), 2, figsize=(10.4, 8), sharex=True, sharey=True,
                                 squeeze=False, layout="constrained")
        for ax, run in zip(axes.flat, picked):
            rows = [row for row in run.requests[P6] if row["ttl"] is not None]
            times = [row["dns_finished_at"] - run.origin for row in rows]
            # Resolver geri sayımı ile yetkili DNS kararının TTL'si ayrı işaretlenir.
            ax.step(times, [row["ttl"] for row in rows], where="post", color="#8d9aab", linewidth=.95)
            for backend, color in backend_colors.items():
                ends = [(t, row["ttl"]) for t, row in zip(times, rows)
                        if row["backend"] == backend and row["error"] is None]
                ax.scatter([t for t, _ in ends], [value for _, value in ends], s=20, color=color)
            failures = [(t, row["ttl"]) for t, row in zip(times, rows) if row["error"]]
            ax.scatter([t for t, _ in failures], [value for _, value in failures], s=27, marker="x", color="#a12a45")
            decisions = [row for row in run.decisions[P6] if row["ttl"] is not None]
            ax.scatter([row["decision_at"] - run.origin for row in decisions], [row["ttl"] for row in decisions],
                       marker="D", s=48, facecolors="white", edgecolors=palette[LABELS[P6]], linewidths=1.5, zorder=4)
            ax.set(title=f"{SCENARIOS[run.case]} · {run.seed}", ylim=(0, 33))
            ax.xaxis.set_major_formatter(tick)
            ax.yaxis.set_major_formatter(tick)
        for ax in axes.flat[len(picked):]:
            ax.set_visible(False)
        for ax in axes[-1]:
            ax.set_xlabel("İstemci başlangıcından sonra geçen süre (sn)")
        fig.supylabel("DNS yanıtında bildirilen TTL (sn)")
        key = [Line2D([], [], color="#8d9aab", label="Resolver’da kalan TTL"),
               Line2D([], [], marker="D", color=palette[LABELS[P6]], markerfacecolor="white",
                      linestyle="none", label="Yetkili DNS’in seçtiği TTL")]
        key += [Line2D([], [], color=color, marker="o", linestyle="none", label=f"HTTP · {backend}")
                for backend, color in backend_colors.items()]
        key += [Line2D([], [], color="#a12a45", marker="x", linestyle="none", label="HTTP hatası")]
        finish(fig, "07-p6-secim-ttl", "P6 sunucu seçimi ve TTL · üç tekrar",
               note="HTTP sonuçları, ilgili DNS yanıtının tamamlandığı anda işaretlenir.", handles=key)

    compared = [route for route in (FIXED, P4_RULE, "p5-rule.lab.test", V1_FIXED, P6)
                if any(r["route"] == route and r["http_p95_ms"] is not None for r in overall)]
    compared_labels = [LABELS[route] for route in compared]
    dns_key, p95_key = "queries_per_100_requests", "http_p95_ms"
    if compared:
        fig, ax = plt.subplots(figsize=(8.2, 5.3), layout="constrained")
        for rows, alpha, size in ((repeats, .28, 35), (overall, 1, 104)):
            data = pd.DataFrame([row for row in rows if row["route"] in compared and row[p95_key] is not None])
            sns.scatterplot(data=data, x=dns_key, y=p95_key, hue="label", style="label",
                            palette=palette, hue_order=compared_labels, markers=route_markers,
                            legend=False, alpha=alpha, s=size, edgecolor="white", linewidth=.75, ax=ax)
        # Yakın noktalar için sayısal değerleri lejanta taşı, ölçek sıfırdan başlasın.
        exact = {r["label"]: r for r in overall}
        key = [Line2D([], [], color=palette[label], marker=route_markers[label], linestyle="none",
                      label=f"{label} · {number(exact[label][dns_key])} / {number(exact[label][p95_key])}")
               for label in compared_labels]
        ax.set(xlabel="100 istemci isteği başına yetkili sorgu", ylabel="P95 HTTP gecikmesi (ms)",
               xlim=(0, 27), ylim=(0, delay_limit))
        ax.xaxis.set_major_formatter(tick)
        ax.yaxis.set_major_formatter(tick)
        finish(fig, "08-odunlesim", "DNS sorgu yükü ve istemci gecikmesi",
               "Büyük işaretler havuzlanmış değerleri gösterir · yetkili sorgu / P95 (ms)", key)

    heat_routes = list(dict.fromkeys(row["route"] for row in cases))
    present_cases = [case for case in SCENARIOS if any(r["scenario"] == case for r in cases)]
    matrix = [[by_case.get((case, route), {}).get(p95_key) for route in heat_routes]
              for case in present_cases]
    annotations = [[number(value) if value is not None else "" for value in row] for row in matrix]
    matrix = [[float("nan") if value is None else value for value in row] for row in matrix]
    if present_cases and any(row[p95_key] is not None for row in cases):
        fig, ax = plt.subplots(figsize=(11.2, 5.3), layout="constrained")
        sns.heatmap(matrix, annot=annotations, fmt="", linewidths=.55, linecolor="white",
                    cmap=sns.light_palette("#2e6498", as_cmap=True), vmin=0, vmax=300,
                    xticklabels=[LABELS[route] for route in heat_routes], yticklabels=[SCENARIOS[case] for case in present_cases],
                    cbar_kws={"label": "P95 HTTP gecikmesi (ms)"}, ax=ax)
        # Matplotlib, renk ölçeğini otomatik rasterleştirebilir. SVG için ölçeği de vektör tut.
        ax.collections[0].colorbar.solids.set_rasterized(False)
        ax.grid(False)
        ax.set_xticklabels(ax.get_xticklabels(), rotation=31, ha="right")
        for label, route in zip(ax.get_xticklabels(), heat_routes):
            label.set_color(BASE_COLORS.get(route[:2].upper(), ink))
        for i, case in enumerate(present_cases):
            for j, route in enumerate(heat_routes):
                if (case, route) not in by_case:
                    ax.text(j + .5, i + .5, "—", ha="center", va="center", color=muted)
        finish(fig, "09-p95-isi-haritasi", "Senaryo ve politika bazında P95 HTTP gecikmesi",
               "— deney kapsamı dışında")

    # Kutu ve ECDF için yalnızca gerçek, başarılı istemci sürelerini kullan.
    successful = pd.DataFrame([
        dict(label=LABELS[route], http_ms=row["http_ms"])
        for run in runs for route in routes for row in run.requests.get(route, ())
        if row["error"] is None and row["http_ms"] is not None
    ])
    if not successful.empty:
        fig, ax = plt.subplots(figsize=(8.4, 5.2), layout="constrained")
        sns.boxplot(data=successful, x="http_ms", y="label", hue="label", order=labels, palette=palette,
                    saturation=1, legend=False, width=.65, linewidth=1,
                    flierprops={"markersize": 2.5, "alpha": .55}, ax=ax)
        horizontal_points(ax, repeats, "http_median_ms", labels)
        ax.set(xlim=(0, None), xlabel="HTTP gecikmesi (ms)", ylabel="")
        ax.xaxis.set_major_formatter(tick)
        ax.grid(False, axis="y")
        finish(fig, "10-http-kutu-grafigi", "Başarılı HTTP isteklerinin gecikme dağılımı",
               "İşaretler tekrar medyanlarını gösterir", seed_key)

        original = ("p1.lab.test", "p2.lab.test", "p3.lab.test", "p4.lab.test", "p5.lab.test", P6)
        fig, axes = plt.subplots(1, 2, figsize=(11, 4.7), sharex=True, sharey=True, layout="constrained")
        for ax, group, title in zip(axes, (original, compared), ("Ana politikalar", "HTTP TTFB tabanlı TTL stratejileri")):
            group = [route for route in group if LABELS[route] in set(successful["label"])]
            if not group:
                ax.set_visible(False)
                continue
            for route in group:
                label = LABELS[route]
                values = successful.loc[successful["label"].eq(label), "http_ms"]
                sns.ecdfplot(x=values, color=palette[label], linestyle=line_styles[label],
                             linewidth=1.65, label=label, ax=ax)
            ax.set(title=title, xlabel="HTTP gecikmesi (ms)", ylabel="", xlim=(0, None), ylim=(0, 1.02))
            ax.xaxis.set_major_formatter(tick)
            ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=0))
            ax.legend(loc="lower right", ncols=2, framealpha=.92)
        fig.supylabel("Başarılı HTTP isteklerinin birikimli oranı")
        finish(fig, "11-http-ecdf", "HTTP gecikmesinin ampirik birikimli dağılımı")

    pair = (P4_RULE, P6)
    pair_labels = [LABELS[route] for route in pair]
    paired_cases = [case for case in present_cases
                    if all(by_case.get((case, route), {}).get(p95_key) is not None for route in pair)]
    scenario_order = [SCENARIOS[case] for case in paired_cases]
    pair_data = pd.DataFrame([{**row, "case_label": SCENARIOS[row["scenario"]]}
                              for row in cases if row["route"] in pair and row["scenario"] in paired_cases])
    pair_repeats = [dict(seed=str(run.seed), case_label=SCENARIOS[run.case], **metrics([run], route))
                    for run in runs if run.case in paired_cases for route in pair if route in run.requests]
    if paired_cases:
        fig, axes = plt.subplots(1, 2, figsize=(11.5, 6.1), sharey=True, layout="constrained")
        for ax, measure, x_label in (
            (axes[0], p95_key, "P95 HTTP gecikmesi (ms)"),
            (axes[1], dns_key, "100 istemci isteği başına yetkili sorgu"),
        ):
            sns.barplot(data=pair_data, y="case_label", x=measure, hue="label", order=scenario_order,
                        hue_order=pair_labels, palette=palette, saturation=1, width=.72,
                        legend=False, errorbar=None, ax=ax)
            for bar_group in ax.containers:
                for bar in bar_group:
                    y = bar.get_y() + bar.get_height() / 2
                    ax.text(.99, y, number(bar.get_width()), transform=ax.get_yaxis_transform(),
                            va="center", ha="right", fontsize=8)
            ax.set(xlabel=x_label, ylabel="", xlim=(0, max(pair_data[measure].max(),
                                                         max((r[measure] for r in pair_repeats if r[measure] is not None), default=0)) * 1.19))
            ax.xaxis.set_major_formatter(tick)
            ax.grid(False, axis="y")
            # Eşleşen tohumların P95'i, havuzlanmış sonuçtan ayrı gösterilir.
            if measure == p95_key:
                point_rows = [
                    {**row, "position": scenario_order.index(row["case_label"])
                     + (-.18 if row["route"] == P4_RULE else .18) + .52 * offsets[row["seed"]]}
                    for row in pair_repeats if row[measure] is not None
                ]
                sns.scatterplot(data=pd.DataFrame(point_rows), x=measure, y="position", style="seed",
                                markers=seed_markers, color="white", edgecolor=ink, linewidth=.8,
                                s=16, legend=False, zorder=4, ax=ax)
                ax.set(xlabel=x_label, ylabel="")
        key = [Line2D([], [], color=palette[label], linewidth=6, label=label) for label in pair_labels]
        finish(fig, "12-p4-kural-p6-karsilastirma", "P4 kural TTL ve P6 ortak seçim",
               "İşaretler senaryo başına P95 tekrarlarını gösterir", key + seed_key)

    categories = (5, 10, 15, 30)
    chosen = Counter()
    per_seed = Counter()
    for row in ttl:
        if row["route"] == P6 and row["source"] == "authority":
            chosen[row["ttl_s"]] += row["count"]
            per_seed[row["seed"], row["ttl_s"]] += row["count"]
    if chosen:
        fig, ax = plt.subplots(figsize=(7.7, 4.4), layout="constrained")
        totals = pd.DataFrame([dict(ttl=str(value), count=chosen[value]) for value in categories])
        sns.barplot(data=totals, x="ttl", y="count", color=palette[LABELS[P6]], saturation=1,
                    errorbar=None, width=.55, ax=ax)
        ax.bar_label(ax.containers[0], padding=4)
        point_rows = [dict(position=i + offsets[str(seed)], count=per_seed[seed, value], seed=str(seed))
                      for i, value in enumerate(categories) for seed in seeds]
        sns.scatterplot(data=pd.DataFrame(point_rows), x="position", y="count", style="seed",
                        markers=seed_markers, color="white", edgecolor=ink, linewidth=.8, s=36,
                        legend=False, clip_on=False, zorder=4, ax=ax)
        ax.set(xlabel="P6’nın seçtiği TTL (sn)", ylabel="Yetkili DNS yanıtı sayısı", ylim=(0, None))
        ax.yaxis.set_major_locator(MaxNLocator(integer=True))
        ax.grid(False, axis="x")
        finish(fig, "13-p6-ttl-dagilimi", "P6 tarafından seçilen TTL değerleri",
               "Çubuklar üç tekrarın toplamı · işaretler ayrı NetEm tekrarları", seed_key)


def save_figure(output, name, figure, *, bbox_inches=None):
    from matplotlib import pyplot as plt

    figure.savefig(output / f"{name}.png", dpi=300, facecolor="white", bbox_inches=bbox_inches)
    svg = output / f"{name}.svg"
    figure.savefig(svg, facecolor="white", metadata={"Date": None}, bbox_inches=bbox_inches)
    # Matplotlib yol satırlarına eklenen sondaki boşluklar SVG görüntüsünü etkilemez.
    svg.write_bytes(b"\n".join(line.rstrip(b" \t") for line in svg.read_bytes().splitlines()) + b"\n")
    plt.close(figure)


def plot_outages(output, runs, outages, *, label_map=LABELS):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    from matplotlib.lines import Line2D
    from matplotlib.ticker import FuncFormatter
    import seaborn as sns

    sns.set_theme(style="whitegrid")
    palette = policy_palette()
    muted, ink = "#64748b", "#1e293b"
    tick = FuncFormatter(lambda value, _: f"{value:g}".replace(".", ","))
    outage_runs = [run for run in runs if run.case in ("outage", "outage-late")]
    if not outage_runs:
        return
    outage_routes = [r for r in ("p1.lab.test", "p2.lab.test", FIXED, P4_RULE, V0_FIXED, V1_FIXED, V0, P6)
                     if r in outage_runs[0].requests]
    fig, axes = plt.subplots(len(outage_runs), 1, figsize=(10.4, 2.7 * len(outage_runs)), sharex=True,
                             squeeze=False, layout="constrained")
    horizon = max(29, max((row[time] - row["stop_at_s"] for row in outages
                          for time in ("first_alternate_http_at_s", "first_returned_to_a_at_s")
                          if row[time] is not None), default=0) + 1)
    for ax, run in zip(axes.flat, outage_runs):
        stop, restart = run.effect("stop"), run.effect("start")
        down, up = run.health("DOWN"), run.health("UP")
        ax.set_title(f"{SCENARIOS[run.case]} · {run.seed}", loc="left")
        ax.axvspan(0, restart - stop, color="#f1d9d4", alpha=.68, linewidth=0)
        ax.plot([down - stop, up - stop], [0, 0], "|-", color="#80544e", linewidth=2.4, markersize=13)
        for y, row in enumerate((next(item for item in outages
                                      if item["seed"] == run.seed and item["scenario"] == run.case and item["route"] == route)
                                 for route in outage_routes), start=1):
            label = LABELS[row["route"]]
            alternative = row["first_alternate_http_at_s"]
            recovered = row["first_returned_to_a_at_s"]
            # Eksik bir geçişe süre atamadan, gösterimde neden nokta olmadığını belirt.
            if alternative is None:
                ax.text(.99, y, "DOWN–UP arasında gözlenmedi", transform=ax.get_yaxis_transform(),
                        va="center", ha="right", color=muted, fontsize=8)
            else:
                ax.scatter(alternative - stop, y, marker="^", s=48, color=palette[label], zorder=4)
            if recovered is not None:
                ax.scatter(recovered - stop, y, marker="o", s=46, facecolors="white",
                           edgecolors=palette[label], linewidths=1.4, zorder=4)
        ax.set_yticks(range(len(outage_routes) + 1), ["DNS sağlığı", *[label_map[route] for route in outage_routes]])
        ax.set(ylim=(len(outage_routes) + .55, -.55), xlim=(0, horizon))
        ax.xaxis.set_major_formatter(tick)
        ax.grid(False, axis="y")
    axes[-1, 0].set_xlabel("A durduktan sonra geçen süre (sn)")
    key = [
        Line2D([], [], linewidth=7, color="#efd0c9", label="A kapalı"),
        Line2D([], [], marker="|", color="#80544e", label="DNS sağlık durumu DOWN"),
        Line2D([], [], marker="^", color=ink, linestyle="none", label="DOWN–UP aralığında ilk başarılı alternatif"),
        Line2D([], [], marker="o", color=ink, markerfacecolor="white", linestyle="none",
               label="A’dan ilk başarılı dönüş yanıtı"),
    ]
    fig.suptitle("Arıza tespiti, alternatif bağlantı ve toparlanma", fontweight="bold")
    fig.legend(handles=key, loc="outside lower center", ncol=2)
    save_figure(output, "05-ariza", fig)


def followup_report(output, runs, cases, outages, forecasts, sensitivity):
    """Gerçek takip kayıtlarından karşılaştırma, aşama ve tahmin grafikleri üret."""
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    import pandas as pd
    import seaborn as sns

    sns.set_theme(style="whitegrid")
    phase_fields = {"tcp_connect_ms": "TCP bağlantısı", "http_ttfb_ms": "HTTP ilk bayt",
                    "http_body_ms": "Gövde okuma", "http_ms": "Toplam HTTP"}
    stages = []
    for run in runs:
        for route, rows in run.requests.items():
            ok = [r for r in rows if not r["error"] and r.get("tcp_connect_ms") is not None]
            if ok:
                stages.append(dict(seed=run.seed, scenario=run.case, route=route, successful=len(ok),
                                   **{field: median(r[field] for r in ok) for field in phase_fields}))
    save_csv(output / "istemci-asamalari.csv", stages)
    plot_outages(output, runs, outages)
    compared = [P4_RULE, P6, "p6-fixed.lab.test"]
    if not any(r["route"] in compared for r in cases):
        compared = list(runs[0].requests)
    data = pd.DataFrame([dict(r, scenario=SCENARIOS[r["scenario"]]) for r in cases if r["route"] in compared])
    fig, axes = plt.subplots(1, 3, figsize=(15, 4.6), layout="constrained")
    for ax, field, label in zip(axes, ("http_p95_ms", "failure_pct", "queries_per_100_requests"),
                               ("Başarılı HTTP P95 (ms)", "Başarısız istek (%)", "100 istekte yetkili DNS")):
        sns.barplot(data=data, y="scenario", x=field, hue="label", palette=policy_palette(),
                    errorbar=None, ax=ax, legend=ax is axes[0])
        ax.set(xlabel=label, ylabel="", xlim=(0, None))
    # Lejant başlığını gizlerken özgün çizim yerleşimini koru.
    axes[0].get_legend().set_title(" ")
    save_figure(output, "takip-karsilastirma", fig)

    if forecasts:
        plot_prediction(output, sensitivity)

    write_followup_report(output, runs, cases, outages, forecasts, sensitivity)


def plot_prediction(output, sensitivity):
    from matplotlib import pyplot as plt
    import pandas as pd
    import seaborn as sns

    windows = pd.read_csv(output / "p6-pencereler.csv")
    scored = windows[windows["complete"] & windows["signed_error_ms"].notna()].copy()
    scored["Senaryo"] = scored["scenario"].map(SCENARIOS)
    scored["Tohum"] = scored["seed"].astype(str)
    fig, axes = plt.subplots(1, 2, figsize=(12, 5), layout="constrained")
    sns.scatterplot(data=scored, x="predicted_ms", y="observed_success_ms", hue="Senaryo",
                    style="Tohum", ax=axes[0])
    if not scored.empty:
        hi = max(scored["predicted_ms"].max(), scored["observed_success_ms"].max())
        axes[0].plot([0, hi], [0, hi], ":", color="grey")
    else:
        axes[0].text(.5, .5, "Puanlanabilir tam pencere yok", transform=axes[0].transAxes, ha="center")
    axes[0].set(xlabel="Tahmin edilen TTFB (ms)", ylabel="Gerçekleşen başarılı probe TTFB (ms)", xlim=(0, None), ylim=(0, None))
    scores = pd.DataFrame(sensitivity)
    if not scores.empty:
        counts = pd.crosstab(scores["dns_cost_ms_seconds"], scores["ttl_s"])
        counts.plot.barh(stacked=True, ax=axes[1])
        axes[1].legend(title="TTL (sn)", loc="upper center", ncol=4, bbox_to_anchor=(.5, -.14))
        axes[1].set_yticks(range(len(counts)), [f"{value:g}" for value in counts.index])
    else:
        axes[1].text(.5, .5, "Puanlanmış aday yok", transform=axes[1].transAxes, ha="center")
    axes[1].set(xlabel="Aynı aday listesinde karar sayısı", ylabel="DNS maliyet katsayısı (ms·sn)")
    save_figure(output, "takip-p6-tahmin-ve-duyarlilik", fig)


def write_followup_report(output, runs, cases, outages, forecasts, sensitivity):
    def fmt(value):
        return "—" if value is None else f"{value:.2f}".replace(".", ",")

    requests = [r for run in runs for rows in run.requests.values() for r in rows]
    failures = sum(r["error"] is not None for r in requests)
    decisions = sum(len(rows) for run in runs for rows in run.decisions.values())
    lines = ["# NetPulse-DNS hedefli doğrulama", "",
             f"{len(runs)} koşuda {len(requests)} istemci isteği, {decisions} yetkili karar ve {failures} başarısız istek kaydedildi.",
             "İstemci HTTP süresi yeni TCP bağlantısı ve gövde okumasını içeriyor.",
             "İlk bayt süresi TCP bağlantısı kurulduktan sonra başlar. Gövde süresi HTTP başlıklarından sonra başlar.",
             "Başarısız istekler gecikme özetleri dışında yer alır.", "",
             "## P4 kural TTL ve P6", "",
             "| Senaryo | P4 / P6 P95 (ms) | P4 / P6 hata | P4 / P6 yetkili sorgu |",
             "| --- | ---: | ---: | ---: |"]
    index = {(r["scenario"], r["route"]): r for r in cases}
    for case in dict.fromkeys(run.case for run in runs):
        if (case, P4_RULE) not in index or (case, P6) not in index:
            continue
        a, b = (index[case, route] for route in (P4_RULE, P6))
        lines.append(f'| {SCENARIOS[case]} | {fmt(a["http_p95_ms"])} / {fmt(b["http_p95_ms"])} | '
                     f'{a["failures"]} / {b["failures"]} | {a["authoritative_queries"]} / {b["authoritative_queries"]} |')
    lines += ["", "## Kararlı ve yakın senaryoda istemci ölçüm aşamaları", "",
              "Her koşuda P4 TTFB sabit ve P5 kural rotalarının A'ya yaptığı en uzun başarılı istek gösteriliyor. "
              "Sayılar eski istemci kayıtlarını geriye dönük olarak aşamalara ayırmaz.", "",
              "| Senaryo | Tohum | Politika ve istek | TCP / ilk bayt / gövde / toplam HTTP (ms) |",
              "| --- | ---: | --- | ---: |"]
    for run in runs:
        if run.case not in ("stable", "near"):
            continue
        candidates = [(route, r) for route in (FIXED, "p5-rule.lab.test") for r in run.requests.get(route, ())
                      if r["backend"] == "A" and r["error"] is None and r.get("tcp_connect_ms") is not None]
        if candidates:
            route, request = max(candidates, key=lambda item: item[1]["http_ms"])
            values = " / ".join(fmt(request[k]) for k in ("tcp_connect_ms", "http_ttfb_ms", "http_body_ms", "http_ms"))
            lines.append(f'| {SCENARIOS[run.case]} | {run.seed} | {LABELS[route]} · {request["index"]} | {values} |')
    lines += ["", "## Arıza fazları", "",
              "Kalan TTL, arıza öncesindeki son yetkili karardan hesaplanan yaklaşık süredir.", "",
              "| Faz | Tohum | A durdu / DOWN oldu (istemci başlangıcından sn) | P6'nın adresi / kalan TTL (sn) | P1 / P2 / P6 HTTP hata |",
              "| --- | ---: | ---: | ---: | ---: |"]
    p6_outages = {(r["seed"], r["scenario"]): r for r in outages if r["route"] == P6}
    for run in runs:
        if run.case in ("outage", "outage-late"):
            failures = [str(sum(r["error"] is not None for r in run.requests[name])) if name in run.requests else "—"
                        for name in ("p1.lab.test", "p2.lab.test", P6)]
            phase = p6_outages.get((run.seed, run.case), {})
            lines.append(f"| {SCENARIOS[run.case]} | {run.seed} | "
                         f'{fmt(run.effect("stop"))} / {fmt(run.health("DOWN"))} | '
                         f'{phase.get("authority_backend_before_stop") or "—"} / '
                         f'{fmt(phase.get("authority_ttl_remaining_at_stop_s"))} | '
                     f"{' / '.join(failures)} |")
    lines += ["", "## Tahmin doğruluğu", "",
              "Tahmin karar anındaki Kalman TTFB düzeyidir. Sapma, gerçekleşen eksi tahmindir. "
              "Tam pencere hem probe hem istemci kayıt sınırı içinde biter. "
              "Hata ölçütleri başarılı probe'lara koşulludur. Tüm probe'lar başarısızsa gecikme hatası hesaplanmaz.", "",
              "| Senaryo | Tam / eksik | Tam pencerelerde erişilemeyen probe | MAE / sapma (ms) | Hatasız pencere MAE / sapma (ms) |",
              "| --- | ---: | ---: | ---: | ---: |"]
    for row in forecasts:
        case = SCENARIOS.get(row["scenario"], "Tümü")
        lines.append(f'| {case} | {row["complete"]} / {row["censored"]} | '
                     f'{row["unavailable_probes"]}/{row["completed_probes"]} | '
                     f'{fmt(row["mae_ms"])} / {fmt(row["bias_ms"])} | '
                     f'{fmt(row["healthy_mae_ms"])} / {fmt(row["healthy_bias_ms"])} |')
    step_windows = [row for run in runs if run.case == "step" for row in predictive_windows(run)
                    if row["signed_error_ms"] is not None]
    if step_windows:
        first = {r["seed"]: min(v["decision_at_s"] for v in step_windows if v["seed"] == r["seed"])
                 for r in step_windows}
        initial = [r["absolute_error_ms"] for r in step_windows if r["decision_at_s"] == first[r["seed"]]]
        later = [r["absolute_error_ms"] for r in step_windows if r["decision_at_s"] > first[r["seed"]]]
        if later:
            lines += ["", f"Kalıcı gecikme artışında ilk puanlanabilir pencerelerin MAE'si {fmt(mean(initial))} ms "
                      f"({len(initial)} pencere), sonraki pencerelerin MAE'si {fmt(mean(later))} ms "
                      f"({len(later)} pencere). Bu ayrım değişim anını içeren ufkun etkisini gösterir."]
    lines += ["", "## DNS maliyeti duyarlılığı", "",
              "Aşağıdaki sayılar aynı kaydedilmiş aday listelerinin yeniden puanlanmasından gelir. "
              "Başka TTL'lerin oluşturacağı yeni sorgu zamanları ve HTTP sonuçları ölçülmüş değildir.", "",
              "| DNS maliyeti (ms·sn) | 5 sn | 10 sn | 15 sn | 30 sn | Kaydedilen karardan farklı sunucu |",
              "| ---: | ---: | ---: | ---: | ---: | ---: |"]
    for cost in sorted({r["dns_cost_ms_seconds"] for r in sensitivity}):
        rows = [r for r in sensitivity if r["dns_cost_ms_seconds"] == cost]
        counts = Counter(r["ttl_s"] for r in rows)
        changes = sum(r["backend"] != r["logged_backend"] for r in rows)
        lines.append(f"| {cost:g} | {counts[5]} | {counts[10]} | {counts[15]} | {counts[30]} | {changes} |")
    lines += ["", "## Yorum ve sınırlamalar", "",
              "Tam pencerelerde hata ve erişilemezlik izleme ayrı tutulmalı. Aynı kayıtlarla ağırlık ayarlamak "
              "ve faydasını ölçmek genellenebilirlik sağlamaz. Önce bağımsız müdahale dizilerinde sabit "
              "politika referans alınmalı. Bir kez yayımlanan TTL mevcut cache kaydından geri alınamaz.", "",
              "Tohumlar dalgalanma profilini etkiler. Eşzamanlı rotalar aynı laboratuvar yükünü paylaşır. "
              "Sonuçlar bu koşuların betimsel karşılaştırmasıdır.", "",
              output_links(output, ("Arıza grafiği", "05-ariza.svg"),
                           ("Politika karşılaştırması", "takip-karsilastirma.svg"),
                           ("İstemci aşamaları", "istemci-asamalari.csv"))]
    if forecasts:
        lines.append("[P6 tahmini ve DNS maliyeti](takip-p6-tahmin-ve-duyarlilik.svg) · "
                     "[TTL pencereleri](p6-pencereler.csv)")
    write_generated_summary(output, lines)


def output_links(output, *items):
    return " · ".join(f"[{label}]({name})" for label, name in items if (output / name).is_file())


def write_generated_summary(output, lines):
    # Sürüm denetimindeki, elle doğrulanmış RAPOR.md dosyasına dokunma.
    (output / "OTOMATIK-OZET.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment", type=Path, help="Çalıştırıcının ürettiği deney dizini")
    parser.add_argument("--output", type=Path, help="Tablo ve grafik çıktı dizini (varsayılan: deney/analysis)")
    parser.add_argument("--outage-only", action="store_true", help="Yalnız arıza tablosunu ve grafiğini güncelle")
    args = parser.parse_args()
    output = args.output or args.experiment / "analysis"
    output.mkdir(parents=True, exist_ok=True)
    config = yaml.safe_load((args.experiment / "lab.yaml").read_text(encoding="utf-8"))
    if args.outage_only:
        _, runs = load_runs(args.experiment)
        ips = {b["id"]: b["address"] for b in config["backends"]}
        rows = [dict(scenario=run.case, **row) for run in runs if run.case in ("outage", "outage-late")
                for row in outage_rows(run, ips)]
        save_csv(output / "ariza-zamanlari.csv", rows)
        plot_outages(output, runs, rows)
    else:
        runs, overall, cases, ttl, outages = analyze(args.experiment, output)
        forecasts, sensitivity = predictive_tables(output, runs, config["p6"])
        plan = json.loads((args.experiment / "plan.json").read_text(encoding="utf-8"))
        if plan.get("profile") == "final":
            final_analysis(output, runs, cases, outages)
        elif plan.get("profile") == "followup":
            followup_report(output, runs, cases, outages, forecasts, sensitivity)
        else:
            plot(output, runs, overall, cases, ttl, outages)
    print(output.resolve())


if __name__ == "__main__":
    main()
