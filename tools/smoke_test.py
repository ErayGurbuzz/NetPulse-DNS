"""End-to-end DNS lookup and HTTP backend reachability check.

Run from the Docker network via: docker compose run --rm client
"""
import argparse
import json
import os
import socket
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from dnslib import DNSRecord, QTYPE, RCODE

HTTP = build_opener(ProxyHandler({}))


def lookup(host: str, port: int, name: str) -> str:
    question = DNSRecord.question(name, qtype="A")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(3)
        sock.sendto(question.pack(), (host, port))
        packet, _ = sock.recvfrom(4096)
    reply = DNSRecord.parse(packet)
    if reply.header.id != question.header.id or reply.header.rcode != RCODE.NOERROR:
        raise RuntimeError("DNS response ID or status is unexpected")
    addresses = [str(rr.rdata) for rr in reply.rr if rr.rtype == QTYPE.A]
    if len(addresses) != 1:
        raise RuntimeError(f"Expected exactly one A record, got: {addresses}")
    return addresses[0]


def check_backend(ip: str, port: int) -> tuple[str, str]:
    request = Request(f"http://{ip}:{port}/health", headers={"User-Agent": "NetPulse-DNS"})
    with HTTP.open(request, timeout=3) as response:
        data = json.loads(response.read().decode("utf-8"))
    return data["server"], data["status"]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify DNS A answers and HTTP connectivity")
    parser.add_argument("--count", type=int, default=6)
    parser.add_argument("--interval", type=float, default=0.2)
    parser.add_argument("--expect", help="Comma-separated backend IDs, one per request")
    args = parser.parse_args(argv)
    expected = [item.strip() for item in args.expect.split(",")] if args.expect else None
    if expected is not None and (len(expected) != args.count or not all(expected)):
        parser.error("--expect must contain one backend ID per request")
    if args.count < 1 or args.interval < 0:
        parser.error("--count must be positive and --interval nonnegative")

    host = os.getenv("DNS_HOST", "dns")
    port = int(os.getenv("DNS_PORT", "1053"))
    name = os.getenv("DNS_NAME", "app.lab.test")
    http_port = int(os.getenv("HTTP_PORT", "8000"))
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
        except (OSError, URLError, RuntimeError, ValueError, KeyError) as exc:
            failures += 1
            print(f"{index:<3} {ip:<16} {backend:<8} ERROR: {exc}", flush=True)
        if index < args.count:
            time.sleep(args.interval)
    print(f"Summary: {args.count - failures}/{args.count} passed, {failures} failed", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
