"""End-to-end DNS lookup and HTTP backend reachability check.

Run from the Docker network via: docker compose run --rm client
"""
import argparse
from http.client import HTTPConnection, HTTPException
import json
from math import isfinite
import os
import socket
import time

from dnslib import DNSError, DNSRecord, QTYPE, RCODE

def query_dns(host: str, port: int, name: str) -> DNSRecord:
    question = DNSRecord.question(name, qtype="A")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(3)
        sock.connect((host, port))
        sock.send(question.pack())
        reply = DNSRecord.parse(sock.recv(4096))
    if reply.header.id != question.header.id or not reply.header.qr:
        raise RuntimeError("DNS response ID or flags are unexpected")
    return reply


def address_record(reply: DNSRecord):
    if reply.header.rcode != RCODE.NOERROR:
        raise RuntimeError(f"DNS response status: {RCODE[reply.header.rcode]}")
    records = [rr for rr in reply.rr if rr.rtype == QTYPE.A]
    if len(records) != 1:
        raise RuntimeError(f"Expected exactly one A record, got: {records}")
    return records[0]


def lookup(host: str, port: int, name: str) -> str:
    return str(address_record(query_dns(host, port, name)).rdata)


def check_backend(ip: str, port: int, *, timeout: float = 3, timings=None) -> tuple[str, str]:
    """Yeni TCP bağlantısında ilk baytı ve yanıt gövdesinin okuma süresini ölç."""
    connection = HTTPConnection(ip, port, timeout=timeout)
    if timings is None:
        timings = {}
    try:
        started = time.monotonic()
        connection.connect()
        timings["tcp_connect_ms"] = (time.monotonic() - started) * 1000
        started = time.monotonic()
        connection.request("GET", "/health", headers={"User-Agent": "NetPulse-DNS", "Connection": "close"})
        # İlk baytı tüketmeden ölç. HTTP ayrıştırıcısı durum satırını ve başlıkları okumaya devam eder.
        if not connection.sock.recv(1, socket.MSG_PEEK):
            raise HTTPException("Sunucu HTTP yanıtı göndermeden bağlantıyı kapattı")
        timings["http_ttfb_ms"] = (time.monotonic() - started) * 1000
        with connection.getresponse() as response:
            if not 200 <= response.status < 300:
                raise HTTPException(f"HTTP durum kodu {response.status}")
            started = time.monotonic()
            body = response.read()
            timings["http_body_ms"] = (time.monotonic() - started) * 1000
        data = json.loads(body.decode("utf-8"))
    finally:
        connection.close()
    if not isinstance(data, dict) or not isinstance(data.get("server"), str):
        raise ValueError("Unexpected HTTP health response")
    return data["server"], data["status"]


def measure_request(host: str, port: int, name: str, http_port: int, http_timeout: float = 3) -> dict:
    """İstemcinin DNS yanıtını, TTL'yi ve gerçek HTTP sonucunu birlikte kaydet."""
    start = time.monotonic()
    result = dict(event="request", name=name, resolver=host, started_at=start, ttl=None, ip=None,
                  backend=None, rcode=None, dns_ms=None, http_ms=None, error=None,
                  tcp_connect_ms=None, http_ttfb_ms=None, http_body_ms=None)
    try:
        reply = query_dns(host, port, name)
        result["rcode"] = RCODE[reply.header.rcode]
        record = address_record(reply)
        result.update(ip=str(record.rdata), ttl=record.ttl)
    except (OSError, DNSError, RuntimeError, ValueError) as exc:
        result["error"] = f"DNS: {exc}"
    finally:
        result["dns_finished_at"] = time.monotonic()
        result["dns_ms"] = (result["dns_finished_at"] - start) * 1000

    if result["ip"] is not None:
        http_start = time.monotonic()
        try:
            server, status = check_backend(result["ip"], http_port, timeout=http_timeout, timings=result)
            result["backend"] = server
            if status != "UP":
                raise RuntimeError(f"Backend {server} returned {status}")
        except (OSError, HTTPException, RuntimeError, ValueError, KeyError) as exc:
            result["error"] = f"HTTP: {exc}"
        finally:
            result["http_finished_at"] = time.monotonic()
            result["http_ms"] = (result["http_finished_at"] - http_start) * 1000
    return result


def sample_routes(host, port, names, http_port, count, interval, http_timeout):
    """Her DNS adını diğer adların HTTP bekleme süresinden bağımsız örnekle."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Lock

    output = Lock()
    origin = time.monotonic()
    print(json.dumps({"event": "client_ready", "time": origin, "unix_time": time.time()}), flush=True)

    def sample_name(name):
        deadline = origin
        for index in range(1, count + 1):
            result = measure_request(host, port, name, http_port, http_timeout)
            row = dict(result, index=index, elapsed_s=result["started_at"] - origin)
            with output:
                print(json.dumps(row), flush=True)
            if index < count:
                deadline = max(deadline + interval, time.monotonic())
                time.sleep(max(0, deadline - time.monotonic()))

    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        list(pool.map(sample_name, names))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify DNS A answers and HTTP connectivity")
    parser.add_argument("--count", type=int, default=6)
    parser.add_argument("--interval", type=float, default=0.2)
    parser.add_argument("--expect", help="Comma-separated backend IDs, one per request")
    parser.add_argument("--jsonl", nargs="+", metavar="NAME", help="Collect real DNS and HTTP measurements")
    parser.add_argument("--http-timeout", type=float, default=3, help="HTTP timeout in JSONL mode")
    args = parser.parse_args(argv)
    expected = [item.strip() for item in args.expect.split(",")] if args.expect else None
    if expected is not None and (len(expected) != args.count or not all(expected)):
        parser.error("--expect must contain one backend ID per request")
    if args.count < 1 or not isfinite(args.interval) or args.interval < 0:
        parser.error("--count must be positive and --interval nonnegative")
    if not isfinite(args.http_timeout) or args.http_timeout <= 0:
        parser.error("--http-timeout must be positive and finite")

    host = os.getenv("DNS_HOST", "dns")
    port = int(os.getenv("DNS_PORT", "1053"))
    name = os.getenv("DNS_NAME", "app.lab.test")
    http_port = int(os.getenv("HTTP_PORT", "8000"))
    if args.jsonl:
        sample_routes(host, port, args.jsonl, http_port, args.count, args.interval, args.http_timeout)
        return 0
    print(f"DNS: {host}:{port} | name: {name}", flush=True)
    print("No  Chosen IP        Backend  Health", flush=True)
    failures = 0
    for index in range(1, args.count + 1):
        ip = "-"
        backend = "-"
        try:
            ip = lookup(host, port, name)
            backend, health = check_backend(ip, http_port)
            if health != "UP":
                raise RuntimeError(f"Backend {backend} returned unhealthy state: {health}")
            if expected is not None and backend != expected[index - 1]:
                raise RuntimeError(f"Expected {expected[index - 1]}, got {backend}")
            print(f"{index:<3} {ip:<16} {backend:<8} {health}", flush=True)
        except (OSError, DNSError, HTTPException, RuntimeError, ValueError, KeyError) as exc:
            failures += 1
            print(f"{index:<3} {ip:<16} {backend:<8} ERROR: {exc}", flush=True)
        if index < args.count:
            time.sleep(args.interval)
    print(f"Summary: {args.count - failures}/{args.count} passed, {failures} failed", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
