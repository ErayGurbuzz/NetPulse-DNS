"""Arşivdeki eşzamanlı TTFB farklarını ve deneysel v2 puanını çevrimdışı değerlendir."""
import argparse
from collections import Counter, defaultdict
from itertools import combinations
from math import erfc, exp, pi, sqrt
from pathlib import Path
from statistics import mean, pvariance

from tools.analyze import P6, load_runs, save_csv

CASES = ("stable", "near", "jitter")
LAGS = (1, 2, 4)


def series(run):
    rounds = {r["round_id"]: r for r in run.events if r["event_type"] == "probe_round"}
    x = defaultdict(dict)
    for r in run.events:
        if r["event_type"] == "probe_sample" and r["success"] and r["round_id"] in rounds:
            x[r["round_id"]][r["backend"]] = r["http_ttfb_ms"]
    start = run.origin + (run.effect("netem") + 2 if run.case == "jitter" else 0)
    return rounds, x, start


def increments(d, rounds, lag, interval):
    # Eksik tur veya atlanmış monotonik zaman dilimi üzerinden fark oluşturma.
    return [d[i+lag]-d[i] for i in d if all(j in d for j in range(i, i+lag+1))
            and abs(rounds[i+lag]["scheduled_at"]-rounds[i]["scheduled_at"]-lag*interval) < .01]


def fit(values, interval):
    n = [len(v) for v in values]
    variances = [pvariance(v) if len(v) >= 2 else None for v in values]
    result = {f"n{k}": m for k, m in zip(LAGS, n)}
    result.update({f"v{k}_ms2": v for k, v in zip(LAGS, variances)})
    result["ratio_v4_v1"] = result["Rd_ms2"] = result["qd_raw_ms2_per_s"] = result["qd_ms2_per_s"] = None
    if None not in variances:
        times = [k*interval for k in LAGS]
        t0, v0 = mean(times), mean(variances)
        q = sum((t-t0)*(v-v0) for t, v in zip(times, variances)) / sum((t-t0)**2 for t in times)
        # Negatif eğim fiziksel süreç varyansı olamaz. Ham eğimi teşhis tablosunda koru.
        result.update(ratio_v4_v1=variances[-1]/variances[0] if variances[0] else None,
                      Rd_ms2=max(1e-9, (v0-max(0, q)*t0)/2), qd_raw_ms2_per_s=q, qd_ms2_per_s=max(0, q))
    v1 = variances[0]
    center = mean(values[0]) if v1 else None
    result["excess_kurtosis_lag1"] = mean((v-center)**4 for v in values[0])/v1**2-3 if v1 else None
    return result


def staleness(m, p, q, ttl):
    def excess(v):
        if v <= 1e-12:
            return max(m, 0)
        sigma = sqrt(v)
        z = m/sigma
        return m*erfc(-z/sqrt(2))/2+sigma*exp(-z*z/2)/sqrt(2*pi)

    return max(0, mean(excess(p+q*ttl*(i+.5)/16) for i in range(16))-excess(p))


def pair_level(rounds, x, decision, host, competitor, params):
    r, q = params["Rd_ms2"], params["qd_ms2_per_s"]
    last = m = p = None
    at = decision["decision_at"]
    for i, row in sorted(rounds.items()):
        if i > decision["round_id"]:
            break
        if host not in x[i] or competitor not in x[i]:
            continue
        t, z = row["finished_at"], x[i][host]-x[i][competitor]
        if last is None or t-last >= 6:
            m, p = z, r
        else:
            p += q*(t-last)
            gain = p/(p+r)
            m, p = m+gain*(z-m), p*(1-gain)
        last = t
    if last is not None and at-last < 6:
        return m, p+q*max(0, at-last), q, z
    return None


def replay(run, archive, calibration):
    rounds, x, start = series(run)
    cutoff = min(max(r["finished_at"] for r in rounds.values()),
                 max(r["http_finished_at"] for rows in run.requests.values() for r in rows))
    for d in run.decisions[P6]:
        at = d["decision_at"]
        candidates = [r for r in d["meta"]["candidates"] if r["samples"] >= 3]
        means = {r["backend"]: r["mean_ms"] for r in candidates}
        regime = "near" if run.case == "jitter" and at < start else run.case
        alternatives = {}
        for host in means:
            competitor = min((b for b in means if b != host), key=means.get, default=None)
            if competitor:
                params = calibration[regime, "".join(sorted((host, competitor)))]
                alternatives[host] = (competitor, pair_level(rounds, x, d, host, competitor, params))
        def base(a):
            return a["mean_ms"]+a["risk_ms"]+a["dns_cost_ms"]

        def penalty(a):
            _, state = alternatives.get(a["backend"], (None, None))
            return staleness(*state[:3], a["ttl"]) if state else 0.0

        v0 = min(candidates, key=base)
        v2 = min(candidates, key=lambda a: base(a)+penalty(a))
        host, ttl = v2["backend"], v2["ttl"]
        competitor, level = alternatives.get(host, (None, None))
        # Tam ufukta aynı turlardaki gözlenen pozitif farktan son gözlenen pozitif farkı çıkar.
        # Gerçekleşen bir artım negatif olabilir. Başarısız örneği sıfırla doldurma.
        future = [x[i] for i, row in rounds.items() if at <= row["started_at"] and row["finished_at"] < at+ttl]
        observed = [max(0, y[host]-y[competitor]) for y in future if host in y and competitor in y]
        actual = mean(observed)-max(0, level[-1]) if level and observed and at+ttl <= cutoff else None
        yield dict(calibration=archive, seed=run.seed, scenario=run.case, sequence=d["sequence"],
                   v0_backend=v0["backend"], v0_ttl=v0["ttl"], v1_backend=d["backend"], v1_ttl=d["ttl"],
                   v2_backend=host, v2_ttl=ttl, reference=competitor, predicted_increment_ms=penalty(v2),
                   complete=at+ttl<=cutoff, future_pairs=len(observed), missing_pairs=len(future)-len(observed),
                   observed_increment_ms=actual)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("followup", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--plot", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    rows, points, replays = [], [], []
    _, holdout = load_runs(args.followup)
    for root in (args.baseline, args.followup):
        _, runs = load_runs(root)
        pool = defaultdict(lambda: [[], [], []])
        for run in (r for r in runs if r.case in CASES):
            rounds, x, start = series(run)
            for a, b in combinations(sorted({host for y in x.values() for host in y}), 2):
                pair = a+b
                d = {i: y[a]-y[b] for i, y in x.items() if a in y and b in y and rounds[i]["started_at"] >= start}
                values = [increments(d, rounds, lag, 2) for lag in LAGS]
                rows.append(dict(archive=root.name, scenario=run.case, seed=run.seed, pair=pair, **fit(values, 2)))
                points.extend(dict(archive=root.name, scenario=run.case, seed=run.seed, pair=pair,
                                   round=i, time_s=rounds[i]["started_at"]-run.origin, difference_ms=v)
                              for i, v in sorted(d.items()))
                for destination, values_at_lag in zip(pool[run.case, pair], values):
                    destination.extend(values_at_lag)
        calibration = {key: fit(v, 2) for key, v in pool.items()}
        rows.extend(dict(archive=root.name, scenario=case, pair=pair, seed="all", **v)
                    for (case, pair), v in calibration.items())
        for run in (r for r in holdout if r.case in CASES):
            replays.extend(replay(run, root.name, calibration))
    save_csv(args.output / "ttfb-fark-serileri.csv", points)
    save_csv(args.output / "ttfb-fark-varyansi.csv", rows)
    save_csv(args.output / "p6-esik-oncesi-cevrimdisi.csv", replays)
    if args.plot:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import pyplot as plt
        from matplotlib.ticker import FuncFormatter
        import seaborn as sns
        from tools.analyze import save_figure

        sns.set_theme(style="whitegrid")
        fig, axes = plt.subplots(1, 3, figsize=(11, 3.8), layout="constrained")
        for ax, case, title in zip(axes, CASES, ("Belirgin fark", "Yakın", "Dalgalanma")):
            for root, pattern, name in ((args.baseline, "--", "İlk deney"), (args.followup, "-", "Takip")):
                for r in (r for r in rows if r["archive"] == root.name and r["scenario"] == case and r["seed"] == "all"):
                    color, marker = {"AB": ("#27678e", "o"), "AC": ("#ba582b", "s"),
                                     "BC": ("#477850", "^")}[r["pair"]]
                    ax.plot(LAGS, [r[f"v{k}_ms2"] for k in LAGS], pattern, marker=marker,
                            color=color, label=f"{r['pair']} · {name}")
            ax.set(title=title, xlabel="Gecikme (tur)", ylabel="Fark artışı varyansı (ms², log ölçek)", xticks=LAGS,
                   yscale="log")
            ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}".replace(".", ",")))
        handles, labels = axes[0].get_legend_handles_labels()
        fig.legend(handles, labels, loc="outside lower center", ncol=3, fontsize=8, frameon=False)
        save_figure(args.output, "ttfb-fark-varyansi", fig)
    print(Counter((r["calibration"], r["v0_backend"] != r["v2_backend"], r["v0_ttl"] != r["v2_ttl"]) for r in replays))


if __name__ == "__main__":
    main()
