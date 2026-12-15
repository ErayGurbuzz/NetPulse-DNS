"""Docker laboratuvarında kısa DNS ve HTTP deneyleri çalıştır."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from math import ceil, isfinite
from pathlib import Path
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

DOCKER = ("docker", "compose")


def compose(*args, capture=False, timeout=30):
    return subprocess.run((*DOCKER, *args), cwd=ROOT, check=True, timeout=timeout,
                          text=True, stdout=subprocess.PIPE if capture else None).stdout


def queue(service):
    return compose("exec", "-T", "-u", "0", service, "tc", "qdisc", "show", "dev", "eth0", capture=True)


def shape(service, delay, jitter=0):
    args = [f"{delay}ms"]
    if jitter:
        args += [f"{jitter}ms", "distribution", "normal"]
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


def run_scenario(name, routes, interval, output):
    seconds, initial, actions = SCENARIOS[name]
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
            log(event="scenario", name=name, initial_delays_ms=baseline, routes=routes)
            for service, delay in baseline.items():
                shaped.add(service)
                shape(service, delay)
            # Her senaryo yeni politika durumu ve boş resolver önbelleğiyle başlar.
            compose("restart", "dns", "unbound")
            compose("up", "-d", "--wait", "--no-build", timeout=60)
            sleep(6)
            run_client(name, routes, interval, output, seconds, actions, baseline, stopped, delayed, log)
            compose("cp", "dns:/tmp/netpulse-events.jsonl", str(output / f"{name}-authority.jsonl"))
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


def run_client(name, routes, interval, output, seconds, actions, baseline, stopped, delayed, log):
    ready = Event()
    count = ceil(seconds / interval) + 1
    container = f"netpulse-experiment-{uuid4().hex[:10]}"
    command = (*DOCKER, "run", "--rm", "--no-deps", "-T", "--name", container, "-e", "DNS_HOST=unbound",
               "client", "python", "/app/tools/smoke_test.py", "--count", str(count),
               "--interval", str(interval), "--jsonl", *routes)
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
                    if action == "netem":
                        shape(service, *values)
                    elif action == "http":
                        delayed.add(service)
                        http_delay(service, *values)
                    elif action == "stop":
                        stopped.add(service)
                        compose("stop", "--timeout", "1", service)
                    elif action == "start":
                        compose("start", service)
                        stopped.remove(service)
                        shape(service, baseline[service])
                if process.wait(timeout=count * max(interval, 7) + 10):
                    raise RuntimeError("Deney istemcisi hata ile sonlandı")
                saved.result()
            finally:
                if process.poll() is None:
                    subprocess.run(("docker", "stop", "--time", "1", container), cwd=ROOT, timeout=10, check=False)
                    process.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=(*SCENARIOS, "all"))
    parser.add_argument("--routes", nargs="+")
    parser.add_argument("--interval", type=float, default=1)
    args = parser.parse_args()
    if not isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be positive and finite")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    output = ROOT / "results" / f"experiment-{stamp}-{uuid4().hex[:6]}"
    output.mkdir(parents=True)
    print(output, flush=True)
    compose("up", "-d", "--wait", "--no-build", timeout=60)
    names = SCENARIOS if args.scenario == "all" else (args.scenario,)
    for name in names:
        print(name, flush=True)
        run_scenario(name, tuple(args.routes or DEFAULT_ROUTES), args.interval, output)


if __name__ == "__main__":
    main()
