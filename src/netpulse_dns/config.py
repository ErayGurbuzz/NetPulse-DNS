"""Read and validate the laboratory configuration."""
from dataclasses import dataclass, field
from ipaddress import IPv4Address
from math import isfinite
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class Backend:
    id: str
    address: str

    def __post_init__(self):
        if not self.id.strip():
            raise ValueError("Backend id cannot be empty")
        IPv4Address(self.address)


@dataclass(frozen=True)
class ProbeSettings:
    interval_seconds: float = 2.0
    timeout_seconds: float = 1.0
    http_port: int = 8000
    k_fail: int = 2
    k_rise: int = 2

    def __post_init__(self):
        times = (self.interval_seconds, self.timeout_seconds)
        if any(not isfinite(value) or value <= 0 for value in times):
            raise ValueError("Probe interval and timeout must be positive and finite")
        if not 1 <= self.http_port <= 65535:
            raise ValueError("Probe HTTP port must be between 1 and 65535")
        if self.k_fail < 1 or self.k_rise < 1:
            raise ValueError("Probe k_fail and k_rise must be positive integers")


@dataclass(frozen=True)
class P4Settings:
    """Fixed-hysteresis policy parameters shared with the probe EWMA."""

    alpha: float = 0.3
    hysteresis_fraction: float = 0.10

    def __post_init__(self):
        if not 0 < self.alpha <= 1:
            raise ValueError("P4 alpha must be in (0, 1]")
        if not 0 <= self.hysteresis_fraction < 1:
            raise ValueError("P4 hysteresis_fraction must be in [0, 1)")


@dataclass(frozen=True)
class NamedRoute:
    name: str
    policy: str
    ttl: int = 5
    ttl_strategy: str = "fixed"

    def __post_init__(self):
        from .policies import policy_names
        if not self.name or "." not in self.name:
            raise ValueError("DNS name must be a qualified domain name")
        if self.policy not in policy_names():
            raise ValueError(f"Unsupported policy: {self.policy}")
        if self.ttl_strategy != "fixed":
            raise ValueError(f"Unsupported TTL strategy: {self.ttl_strategy}")
        if not 0 <= self.ttl <= 86400:
            raise ValueError("DNS TTL must be between 0 and 86400 seconds")


@dataclass(frozen=True)
class Settings:
    name: str
    bind: str
    port: int
    ttl: int
    backends: tuple[Backend, ...]
    policy: str = "p1"
    probe: ProbeSettings = field(default_factory=ProbeSettings)
    p4: P4Settings = field(default_factory=P4Settings)

    names: tuple[NamedRoute, ...] = ()
    zone: str | None = None
    nameserver_address: str = "172.29.123.10"
    negative_ttl: int = 5

    def __post_init__(self):
        if not self.name or "." not in self.name:
            raise ValueError("DNS name must be a qualified domain name")
        if not 1 <= self.port <= 65535:
            raise ValueError("DNS port must be between 1 and 65535")
        if not 0 <= self.ttl <= 86400:
            raise ValueError("DNS TTL must be between 0 and 86400 seconds")
        if not self.backends:
            raise ValueError("At least one backend is required")
        from .policies import policy_names
        if self.policy not in policy_names():
            raise ValueError(f"Unsupported policy: {self.policy}; available: {', '.join(policy_names())}")
        ids = [backend.id for backend in self.backends]
        addresses = [backend.address for backend in self.backends]
        if len(set(ids)) != len(ids) or len(set(addresses)) != len(addresses):
            raise ValueError("Backend identifiers and IP addresses must be unique")
        IPv4Address(self.bind)
        names = [route.name for route in self.routes]
        if len(set(names)) != len(names):
            raise ValueError("DNS names must be unique")
        zone = (self.zone or self.name.split(".", 1)[1]).rstrip(".").lower()
        if not zone or any(not label for label in zone.split(".")):
            raise ValueError("DNS zone must be nonempty")
        object.__setattr__(self, "zone", zone)
        IPv4Address(self.nameserver_address)
        if not 0 <= self.negative_ttl <= 86400:
            raise ValueError("Negative TTL must be between 0 and 86400 seconds")
        if any(not name.endswith("." + zone) or name == "ns." + zone for name in names):
            raise ValueError("Routing names must belong to the zone and cannot use its nameserver name")

    @property
    def routes(self) -> tuple[NamedRoute, ...]:
        return (NamedRoute(self.name, self.policy, self.ttl), *self.names)


def from_mapping(data: dict[str, Any]) -> Settings:
    dns = data["dns"]
    probe = data.get("probe", {})
    p4 = data.get("p4", {})
    ttl = int(dns.get("ttl", 5))
    rows = dns.get("names", [])
    if not isinstance(rows, list):
        raise ValueError("dns.names must be a list")
    routes = tuple(NamedRoute(
        name=str(row["name"]).rstrip(".").lower(),
        policy=str(row["policy"]).lower(),
        ttl=int(row.get("ttl", ttl)),
        ttl_strategy=str(row.get("ttl_strategy", "fixed")).lower(),
    ) for row in rows)
    if "name" in dns:
        primary = NamedRoute(str(dns["name"]).rstrip(".").lower(),
                             str(dns.get("policy", "p1")).lower(), ttl)
    elif routes:
        primary, routes = routes[0], routes[1:]
    else:
        raise ValueError("dns.name or a nonempty dns.names is required")
    return Settings(
        name=primary.name,
        bind=str(dns.get("bind", "0.0.0.0")),
        port=int(dns.get("port", 1053)),
        ttl=primary.ttl,
        policy=primary.policy,
        names=routes,
        zone=dns.get("zone"),
        nameserver_address=str(dns.get("nameserver_address", "172.29.123.10")),
        negative_ttl=int(dns.get("negative_ttl", 5)),
        backends=tuple(Backend(str(row["id"]), str(row["address"])) for row in data["backends"]),
        p4=P4Settings(
            alpha=float(p4.get("alpha", 0.3)),
            hysteresis_fraction=float(p4.get("hysteresis_fraction", 0.10)),
        ),
        probe=ProbeSettings(
            interval_seconds=float(probe.get("interval_seconds", 2.0)),
            timeout_seconds=float(probe.get("timeout_seconds", 1.0)),
            http_port=int(probe.get("http_port", 8000)),
            k_fail=int(probe.get("k_fail", 2)),
            k_rise=int(probe.get("k_rise", 2)),
        ),
    )


def load_settings(path: str | Path) -> Settings:
    with Path(path).open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise ValueError("Configuration must be a YAML mapping")
    return from_mapping(data)
