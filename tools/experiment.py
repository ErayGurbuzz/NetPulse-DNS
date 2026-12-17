"""Docker laboratuvarında kısa DNS ve HTTP deneyleri çalıştır."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from math import ceil, isfinite
from pathlib import Path
from shutil import copyfile
import subprocess
from threading import Event
from time import monotonic, sleep, time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
BACKENDS = ("app-a", "app-b", "app-c")
DEFAULT_ROUTES = (
    "p4-fixed.lab.test", "p4-rule.lab.test", "p5-rule.lab.test",
    "p6-fixed.lab.test", "p6.lab.test",
)
# Her satır süre, başlangıçtaki A/B/C gecikmeleri ve istemci başladıktan sonraki müdahalelerdir.
SCENARIOS = {
    "stable": (12, (10, 55, 100), ()),
    "jitter": (34, (25, 30, 90), ((4, "netem", "app-a", 25, 15),)),
    "near": (12, (35, 38, 80), ()),
    "gradual": (26, (10, 55, 100), ((5, "netem", "app-a", 30), (9, "netem", "app-a", 60),
                                   (13, "netem", "app-a", 90), (17, "netem", "app-a", 120))),
    "step": (26, (10, 55, 100), ((6, "netem", "app-a", 130),)),
    "outage": (28, (10, 55, 100), ((5, "stop", "app-a"), (16, "start", "app-a"))),
    "gray": (26, (10, 55, 100), ((6, "http", "app-a", 200),)),
    "ttl": (36, (10, 55, 100), ((6, "netem", "app-a", 130),)),
}

# 94 saniye, 30 saniyelik TTL için üç tam ufka ve sonraki sorguya yer bırakır.
FOLLOWUP = {
    "stable": (94, (10, 55, 100), ()),
    "near": (94, (35, 38, 80), ()),
    "jitter": (94, (25, 30, 90), ((4, "netem", "app-a", 25, 15),)),
    "step": (94, (10, 55, 100), ((12, "netem", "app-a", 130),)),
    "outage": (94, (10, 55, 100), ((7, "stop", "app-a"), (20, "start", "app-a"))),
    "outage-late": (94, (10, 55, 100), ((53, "stop", "app-a"), (66, "start", "app-a"))),
}
FINAL = {
    "stable": (180, (10, 55, 100), ()),
    "near": (180, (35, 38, 80), ()),
    "jitter": (180, (25, 30, 90), ((4, "netem", "app-a", 25, 15), (45, "netem", "app-a", 60, 15),
                                   (90, "netem", "app-a", 12, 8), (135, "netem", "app-a", 45, 15))),
    "stationary-jitter": (180, (25, 25, 90), ((4, "netem", "app-a", 25, 10),
                                             (4, "netem", "app-b", 25, 10))),
    "outage": (180, (10, 55, 100), ((7, "stop", "app-a"), (20, "start", "app-a"))),
    "outage-late": (180, (10, 55, 100), ((53, "stop", "app-a"), (66, "start", "app-a"))),
    "stable-solo": (60, (10, 55, 100), ()),
}
FINAL_ROUTES = ("p4-fixed.lab.test", "p4-rule.lab.test", "p6-fixed.lab.test",
                "p6-v0-fixed.lab.test", "p6.lab.test", "p6-v0.lab.test")

DOCKER = ("docker", "compose")


def compose(*args, capture=False, timeout=30):
    return subprocess.run((*DOCKER, *args), cwd=ROOT, check=True, timeout=timeout,
                          text=True, stdout=subprocess.PIPE if capture else None).stdout


def queue(service):
    return compose("exec", "-T", "-u", "0", service, "tc", "qdisc", "show", "dev", "eth0", capture=True)


def shape(service, delay, jitter=0, *, seed=None):
    args = [f"{delay}ms"]
    if jitter:
        args += [f"{jitter}ms", "distribution", "normal"]
        if seed is not None:
            args += ["seed", str(seed)]
    compose("exec", "-T", "-u", "0", service, "tc", "qdisc", "replace", "dev", "eth0", "root",
            "netem", "delay", *args)


def http_delay(service, delay=0):
    code = ("from pathlib import Path; import sys; "
            "p=Path('/tmp/netpulse-http-delay-ms'); value=int(sys.argv[1]); "
            "tmp=p.with_suffix('.tmp'); "
            "(tmp.write_text(str(value)), tmp.replace(p)) if value else p.unlink(missing_ok=True)")
    compose("exec", "-T", service, "python", "-c", code, str(delay))


def save_client_output(stream, path, ready):
    """İstemci hazır olduğunda müdahale zamanlayıcısını başlat, satırları kayıpsız aktar."""
    with path.open("x", encoding="utf-8") as log:
        for line in stream:
            event = json.loads(line)
            log.write(line)
            log.flush()
            if event["event"] == "client_ready":
                ready.set()


def container_event_time(service, state_field):
    """Docker'ın Linux VM üzerinde kaydettiği gerçek durma/başlama zamanını oku."""
    container_id = compose("ps", "-aq", service, capture=True).strip()
    timestamp = subprocess.check_output(("docker", "inspect", "--format",
                                         "{{.State." + state_field + "}}", container_id),
                                        cwd=ROOT, text=True, timeout=10).strip()
    return datetime.fromisoformat(timestamp).timestamp()


def export_authority(path):
    """Yalnızca bu senaryonun süreç kimliğine ait tamamlanmış JSONL satırlarını al."""
    code = """from pathlib import Path
import json
data = Path('/tmp/netpulse-events.jsonl').read_text(encoding='utf-8')
lines = data[:data.rfind(chr(10))].splitlines()
run_id = json.loads(lines[-1])['run_id']
for line in lines:
    if json.loads(line)['run_id'] == run_id:
        print(line)
"""
    path.write_text(compose("exec", "-T", "dns", "python", "-c", code, capture=True), encoding="utf-8")


def run_scenario(name, routes, interval, output, seed, http_timeout, scenario):
    seconds, initial, actions = scenario
    if name == "ttl":
        routes = (*routes, "p4-ttl30.lab.test") if "p4-ttl30.lab.test" not in routes else routes
    baseline = dict(zip(BACKENDS, initial))
    for service in BACKENDS:
        if any(line.startswith("qdisc netem ") for line in queue(service).splitlines()):
            raise RuntimeError(f"{service}: mevcut NetEm kuralı var")
    shaped, stopped, delayed = set(), set(), set()
    with (output / f"{name}-actions.jsonl").open("x", encoding="utf-8") as timeline:
        def log(**fields):
            timeline.write(json.dumps(dict(fields, unix_time=time())) + "\n")
            timeline.flush()

        try:
            log(event="scenario", name=name, initial_delays_ms=baseline, routes=routes,
                seed=seed, interval_s=interval, http_timeout_s=http_timeout)
            for service, delay in baseline.items():
                shaped.add(service)
                shape(service, delay)
            # Her senaryo yeni politika durumu ve boş resolver önbelleğiyle başlar.
            compose("restart", "dns", "unbound")
            compose("up", "-d", "--wait", "--no-build", timeout=60)
            sleep(6)
            run_client(name, routes, interval, output, seconds, actions, baseline, stopped, delayed, log,
                       seed, http_timeout)
            export_authority(output / f"{name}-authority.jsonl")
        finally:
            errors = []
            for service in BACKENDS:
                try:
                    if service in stopped:
                        compose("start", service)
                    if service in delayed:
                        http_delay(service)
                    if service in shaped and any(line.startswith("qdisc netem ") for line in queue(service).splitlines()):
                        compose("exec", "-T", "-u", "0", service, "tc", "qdisc", "del", "dev", "eth0", "root")
                except (OSError, subprocess.SubprocessError) as exc:
                    errors.append(f"{service}: {exc}")
            compose("up", "-d", "--wait", "--no-build", timeout=60)
            if errors:
                raise RuntimeError("Deney temizliği tamamlanamadı: " + ", ".join(errors))


def run_client(name, routes, interval, output, seconds, actions, baseline, stopped, delayed, log,
               seed, http_timeout):
    ready = Event()
    count = ceil(seconds / interval) + 1
    container = f"netpulse-experiment-{uuid4().hex[:10]}"
    command = (*DOCKER, "run", "--rm", "--no-deps", "-T", "--name", container, "-e", "DNS_HOST=unbound",
               "client", "python", "/app/tools/smoke_test.py", "--count", str(count),
               "--interval", str(interval), "--http-timeout", str(http_timeout), "--jsonl", *routes)
    with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, text=True, encoding="utf-8") as process:
        with ThreadPoolExecutor(max_workers=1) as reader:
            saved = reader.submit(save_client_output, process.stdout, output / f"{name}-client.jsonl", ready)
            try:
                if not ready.wait(20):
                    raise RuntimeError("Deney istemcisi başlatılamadı")
                started_at = monotonic()
                log(event="client_started")
                for offset, action, service, *values in actions:
                    sleep(max(0, started_at + offset - monotonic()))
                    log(event=action, service=service, values=values, planned_s=offset,
                        started_s=monotonic() - started_at)
                    effect_at = None
                    if action == "netem":
                        # Negatif kontrolde eşit dağılım, ayrı paket gecikmesi dizileri.
                        used_seed = (seed ^ 0x10000000 if seed is not None and name == "stationary-jitter"
                                     and service == "app-b" else seed)
                        shape(service, *values, seed=used_seed)
                    elif action == "http":
                        delayed.add(service)
                        http_delay(service, *values)
                    elif action == "stop":
                        stopped.add(service)
                        compose("stop", "--timeout", "1", service)
                        effect_at = container_event_time(service, "FinishedAt")
                    elif action == "start":
                        compose("start", service)
                        stopped.remove(service)
                        effect_at = container_event_time(service, "StartedAt")
                        shape(service, baseline[service])
                    log(event="action_completed", action=action, service=service,
                        effect_unix_time=time() if effect_at is None else effect_at,
                        **({"netem_seed": used_seed} if action == "netem" and len(values) > 1 else {}))
                if process.wait(timeout=count * max(interval, 7) + 10):
                    raise RuntimeError("Deney istemcisi hata ile sonlandı")
                saved.result()
            finally:
                if process.poll() is None:
                    subprocess.run(("docker", "stop", "--time", "1", container), cwd=ROOT, timeout=10, check=False)
                    process.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=(*SCENARIOS, "all", "followup", "final"))
    parser.add_argument("--routes", nargs="+")
    parser.add_argument("--interval", type=float, default=1)
    parser.add_argument("--http-timeout", type=float, default=3)
    parser.add_argument("--seeds", type=int, nargs="+", help="Repeat with these NetEm jitter seeds")
    args = parser.parse_args()
    if args.scenario == "followup" and args.seeds is None:
        args.seeds = [104729, 130363, 155921]
    final = args.scenario == "final"
    if final and args.seeds is None:
        args.seeds = [196613, 262147]
    if not isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be positive and finite")
    if not isfinite(args.http_timeout) or args.http_timeout <= 0:
        parser.error("--http-timeout must be positive and finite")
    if args.seeds and (len(set(args.seeds)) != len(args.seeds) or any(s < 1 or s >= 2**64 for s in args.seeds)):
        parser.error("--seeds requires distinct positive 64-bit values")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    output = ROOT / "results" / f"experiment-{stamp}-{uuid4().hex[:6]}"
    output.mkdir(parents=True)
    print(output, flush=True)
    followup = args.scenario == "followup"
    scenarios = FINAL if final else FOLLOWUP if followup else SCENARIOS if args.scenario == "all" else {
        args.scenario: SCENARIOS[args.scenario]}
    defaults = FINAL_ROUTES if final else ("p1.lab.test", "p2.lab.test", *DEFAULT_ROUTES) if followup else DEFAULT_ROUTES
    routes = tuple(dict.fromkeys(args.routes or defaults))
    route_overrides = {"stable-solo": ("p6-fixed.lab.test",)} if final else {}
    for file in ("lab.yaml", "unbound.conf"):
        copyfile(ROOT / "config" / file, output / file)
    plan = dict(routes=routes, scenarios=scenarios, profile=args.scenario,
                seeds=args.seeds, interval_s=args.interval, http_timeout_s=args.http_timeout)
    if route_overrides:
        plan["route_overrides"] = route_overrides
    (output / "plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    compose("up", "-d", "--wait", "--no-build", timeout=60)
    for seed in args.seeds or (None,):
        run_dir = output if seed is None else output / f"seed-{seed}"
        run_dir.mkdir(exist_ok=True)
        for name, scenario in scenarios.items():
            print(f"{seed}: {name}", flush=True)
            run_scenario(name, route_overrides.get(name, routes), args.interval, run_dir, seed, args.http_timeout, scenario)


if __name__ == "__main__":
    main()
