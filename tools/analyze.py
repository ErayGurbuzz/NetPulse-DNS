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
    """Aynı ölçümleri beyaz zeminli PNG ve düzenlenebilir SVG olarak çiz."""
    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import colors, pyplot as plt
    from matplotlib.lines import Line2D
    from matplotlib.ticker import FuncFormatter, MaxNLocator, PercentFormatter
    import pandas as pd
    import seaborn as sns

    ink, muted, grid = "#243447", "#637285", "#dfe5ec"
    base_colors = dict(P1="#4b6072", P2="#a75b16", P3="#187a70", P4="#6553a2", P5="#a2446f", P6="#25679f")
    variants = {
        FIXED: (.36, "o", "--"), LONG: (.53, "s", ":"), P4_RULE: (0, "^", "-"),
        "p4.lab.test": (.16, "^", "-."), "p5.lab.test": (.30, "o", "--"),
        "p5-rule.lab.test": (0, "P", "-"), "p6-fixed.lab.test": (.36, "s", "--"), P6: (0, "D", "-"),
    }
    # Bir algoritmanın TTL çeşitleri aynı rengin tonlarını ve ayrı işaretleri kullanır.
    palette, route_markers, line_styles = {}, {}, {}
    for route, label in LABELS.items():
        tint, route_markers[label], line_styles[label] = variants.get(route, (0, "o", "-"))
        rgb = colors.to_rgb(base_colors[route[:2].upper()])
        palette[label] = tuple(channel + tint * (1 - channel) for channel in rgb)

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
        Line2D([], [], marker=marker, linestyle="none", color=ink, markerfacecolor="white", label=seed)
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
        fig.savefig(output / f"{filename}.png", dpi=300, bbox_inches="tight")
        svg = output / f"{filename}.svg"
        fig.savefig(svg, bbox_inches="tight")
        # SVG yol komutlarındaki satır sonu boşluklarını temizle. Satır ayırıcıları korunur.
        svg.write_bytes(b"\n".join(line.rstrip(b" \t") for line in svg.read_bytes().splitlines()) + b"\n")
        plt.close(fig)

    def horizontal_points(ax, points, key, order, group="label"):
        # Düşey kaydırma tekrarlara ait aynı ölçüm değerlerinin görünür kalmasını sağlar.
        positions = {label: i for i, label in enumerate(order)}
        data = [{**row, "position": positions[row[group]] + offsets[row["seed"]]} for row in points]
        sns.scatterplot(data=pd.DataFrame(data), x=key, y="position", style="seed",
                        markers=seed_markers, color="white", edgecolor=ink, linewidth=.8,
                        s=27, legend=False, zorder=4, clip_on=False, ax=ax)

    def bars(ax, rows, key, x_label, points, limit=None):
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
    repeats = [dict(seed=str(seed), **metrics([r for r in runs if r.seed == seed], route))
               for seed in seeds for route in routes]
    fig, axes = plt.subplots(1, 2, figsize=(11.2, 5), sharex=True, layout="constrained")
    delay_limit = max(r["http_p95_ms"] for r in (*overall, *repeats)) * 1.23
    bars(axes[0], overall, "http_mean_ms", "Ortalama HTTP gecikmesi (ms)", repeats, delay_limit)
    bars(axes[1], overall, "http_p95_ms", "P95 HTTP gecikmesi (ms)", repeats, delay_limit)
    finish(fig, "01-gecikme", f"Başarılı HTTP isteklerinin gecikmesi · {len(runs)} koşu", caption, seed_key)

    for filename, title, key, x_label in (
        ("02-basarisizlik", "Başarısız HTTP istekleri", "failure_pct", "Başarısız istek oranı (%)"),
        ("03-dns-yuku", "Yetkili DNS sorgu yükü", "queries_per_100_requests", "100 istemci isteği başına yetkili sorgu"),
    ):
        fig, ax = plt.subplots(figsize=(7.8, 5), layout="constrained")
        bars(ax, overall, key, x_label, repeats)
        finish(fig, filename, title, caption, seed_key)

    ttl_routes = (FIXED, LONG, P4_RULE, "p5-rule.lab.test", "p6-fixed.lab.test", P6)
    ttl_runs = [run for run in runs if run.case == "ttl"]
    ttl_repeats = [dict(seed=str(run.seed), **metrics([run], route)) for run in ttl_runs for route in ttl_routes]
    # İstek başlangıcı yerine B'den başarılı HTTP yanıtının tamamlandığı an kullanılır.
    first_b = [
        dict(seed=str(run.seed), label=LABELS[route],
             time=next(row["http_finished_at"] - run.origin for row in run.requests[route]
                       if row["backend"] == "B" and row["error"] is None))
        for run in ttl_runs for route in ttl_routes
    ]
    ttl_times = [dict(label=LABELS[route],
                      time=median(row["time"] for row in first_b if row["label"] == LABELS[route]))
                 for route in ttl_routes]
    fig, axes = plt.subplots(1, 2, figsize=(11.2, 4), layout="constrained")
    bars(axes[0], [by_case["ttl", route] for route in ttl_routes],
         "http_p95_ms", "P95 HTTP gecikmesi (ms)", ttl_repeats)
    bars(axes[1], ttl_times, "time", "B’den ilk başarılı HTTP yanıtı · medyan (sn)", first_b)
    finish(fig, "04-ttl-karsilastirma", "Sabit ve dinamik TTL · TTL karşılaştırma senaryosu", caption, seed_key)

    outage_runs = [run for run in runs if run.case == "outage"]
    outage_routes = (FIXED, P4_RULE, "p6-fixed.lab.test", P6)
    fig, axes = plt.subplots(len(outage_runs), 1, figsize=(10.4, 7), sharex=True,
                             squeeze=False, layout="constrained")
    for ax, run in zip(axes.flat, outage_runs):
        stop, restart = run.effect("stop"), run.effect("start")
        down, up = run.health("DOWN"), run.health("UP")
        ax.set_title(f"NetEm tohumu {run.seed}", loc="left")
        ax.axvspan(0, restart - stop, color="#f1d9d4", alpha=.68, linewidth=0)
        ax.plot([down - stop, up - stop], [0, 0], "|-", color="#80544e", linewidth=2.4, markersize=13)
        for y, row in enumerate((next(item for item in outages
                                      if item["seed"] == run.seed and item["route"] == route)
                                 for route in outage_routes), start=1):
            label = LABELS[row["route"]]
            alternative = row["first_alternate_http_at_s"]
            recovered = row["first_returned_to_a_at_s"]
            # Eksik bir geçişe süre atamadan, gösterimde neden nokta olmadığını belirt.
            if alternative is None:
                ax.text(.99, y, "Alternatif gözlenmedi", transform=ax.get_yaxis_transform(),
                        va="center", ha="right", color=muted, fontsize=8)
            else:
                ax.scatter(alternative - stop, y, marker="^", s=48, color=palette[label], zorder=4)
            if recovered is not None:
                ax.scatter(recovered - stop, y, marker="o", s=46, facecolors="white",
                           edgecolors=palette[label], linewidths=1.4, zorder=4)
        ax.set_yticks(range(5), ["DNS sağlığı", *[LABELS[route] for route in outage_routes]])
        ax.set(ylim=(4.55, -.55), xlim=(0, 29))
        ax.xaxis.set_major_formatter(tick)
        ax.grid(False, axis="y")
    axes[-1, 0].set_xlabel("A durduktan sonra geçen süre (sn)")
    key = [
        Line2D([], [], linewidth=7, color="#efd0c9", label="A kapalı"),
        Line2D([], [], marker="|", color="#80544e", label="DNS sağlık durumu DOWN"),
        Line2D([], [], marker="^", color=ink, linestyle="none", label="İlk başarılı alternatif HTTP"),
        Line2D([], [], marker="o", color=ink, markerfacecolor="white", linestyle="none",
               label="A’dan ilk başarılı dönüş yanıtı"),
    ]
    finish(fig, "05-ariza", "Arıza tespiti, alternatif bağlantı ve toparlanma", handles=key)

    gray = [run for run in runs if run.case == "gray"]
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
        ax.set(title=f"NetEm tohumu {run.seed}", ylim=(0, None))
        ax.xaxis.set_major_formatter(tick)
        ax.yaxis.set_major_formatter(tick)
    axes[-1, 0].set_xlabel("İstemci başlangıcından sonra geçen süre (sn)")
    fig.supylabel("Gecikme (ms)")
    finish(fig, "06-gray-failure", "Gray Failure sırasında A sunucusunun ölçümleri",
           handles=axes[0, 0].get_legend_handles_labels()[0])

    picked = [run for run in runs if run.case in ("jitter", "outage")]
    backend_colors = {"A": "#536779", "B": "#177167", "C": "#8f5b1e"}
    fig, axes = plt.subplots(len(seeds), 2, figsize=(10.4, 8), sharex=True, sharey=True,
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
    for ax in axes[-1]:
        ax.set_xlabel("İstemci başlangıcından sonra geçen süre (sn)")
    fig.supylabel("DNS yanıtında bildirilen TTL (sn)")
    key = [Line2D([], [], color="#8d9aab", label="Resolver’da kalan TTL"),
           Line2D([], [], marker="D", color=palette[LABELS[P6]], markerfacecolor="white",
                  linestyle="none", label="Yetkili DNS’in seçtiği TTL")]
    key += [Line2D([], [], color=color, marker="o", linestyle="none", label=f"HTTP · {backend}")
            for backend, color in backend_colors.items()]
    key += [Line2D([], [], color="#a12a45", marker="x", linestyle="none", label="HTTP hatası")]
    finish(fig, "07-p6-secim-ttl", "P6 sunucu seçimi ve TTL · üç tekrar", handles=key)

    compared = (FIXED, P4_RULE, "p5-rule.lab.test", "p6-fixed.lab.test", P6)
    compared_labels = [LABELS[route] for route in compared]
    dns_key, p95_key = "queries_per_100_requests", "http_p95_ms"
    fig, ax = plt.subplots(figsize=(8.2, 5.3), layout="constrained")
    for rows, alpha, size in ((repeats, .28, 35), (overall, 1, 104)):
        data = pd.DataFrame([row for row in rows if row["route"] in compared])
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

    heat_routes = [*routes, LONG]
    matrix = [[by_case.get((case, route), {}).get(p95_key, float("nan")) for route in heat_routes]
              for case in SCENARIOS]
    annotations = [[number(value) for value in row] for row in matrix]
    fig, ax = plt.subplots(figsize=(11.2, 5.3), layout="constrained")
    sns.heatmap(matrix, annot=annotations, fmt="", linewidths=.55, linecolor="white",
                cmap=sns.light_palette("#2e6498", as_cmap=True), vmin=0, vmax=300,
                xticklabels=[LABELS[route] for route in heat_routes], yticklabels=list(SCENARIOS.values()),
                cbar_kws={"label": "P95 HTTP gecikmesi (ms)"}, ax=ax)
    # Matplotlib, renk ölçeğini otomatik rasterleştirebilir. SVG için ölçeği de vektör tut.
    ax.collections[0].colorbar.solids.set_rasterized(False)
    ax.grid(False)
    ax.set_xticklabels(ax.get_xticklabels(), rotation=31, ha="right")
    for label, route in zip(ax.get_xticklabels(), heat_routes):
        label.set_color(base_colors[route[:2].upper()])
    for i, case in enumerate(SCENARIOS):
        for j, route in enumerate(heat_routes):
            if (case, route) not in by_case:
                ax.text(j + .5, i + .5, "—", ha="center", va="center", color=muted)
    finish(fig, "09-p95-isi-haritasi", "Senaryo ve politika bazında P95 HTTP gecikmesi",
           "— deney kapsamı dışında")

    # Kutu ve ECDF için yalnızca gerçek, başarılı istemci sürelerini kullan.
    successful = pd.DataFrame([
        dict(label=LABELS[route], http_ms=row["http_ms"])
        for run in runs for route in routes for row in run.requests[route]
        if row["error"] is None and row["http_ms"] is not None
    ])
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
    scenario_order = list(SCENARIOS.values())
    pair_data = pd.DataFrame([{**row, "case_label": SCENARIOS[row["scenario"]]}
                              for row in cases if row["route"] in pair])
    pair_repeats = [dict(seed=str(run.seed), case_label=SCENARIOS[run.case], **metrics([run], route))
                    for run in runs for route in pair]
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
                                                     max(r[measure] for r in pair_repeats)) * 1.19))
        ax.xaxis.set_major_formatter(tick)
        ax.grid(False, axis="y")
        # Eşleşen tohumların P95'i, havuzlanmış sonuçtan ayrı gösterilir.
        if measure == p95_key:
            point_rows = [
                {**row, "position": scenario_order.index(row["case_label"])
                 + (-.18 if row["route"] == P4_RULE else .18) + .52 * offsets[row["seed"]]}
                for row in pair_repeats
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
