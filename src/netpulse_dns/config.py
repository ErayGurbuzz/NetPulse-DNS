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

    @property
    def max_sample_age(self) -> float:
        # Ardışık hata eşiğinin kapsadığı turları ve TCP + HTTP zaman bütçesini hesaba kat.
        return self.k_fail * self.interval_seconds + 2 * self.timeout_seconds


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
class P5Settings:
    k: float = 0.5
    h: float = 5.0
    clip: float = 3.0
    scale_floor_ms: float = 1.0
    min_pairs: int = 3

    def __post_init__(self):
        values = (self.k, self.h, self.clip, self.scale_floor_ms)
        if any(not isfinite(value) or value <= 0 for value in values) or self.k >= self.clip:
            raise ValueError("P5 requires positive values and k < clip")
        if not isinstance(self.min_pairs, int) or not 2 <= self.min_pairs <= 8:
            raise ValueError("P5 min_pairs must be between 2 and 8")


@dataclass(frozen=True)
class P6Settings:
    measurement_variance: float = 4.0
    process_floor: float = 1.0
    process_ceiling: float = 2500.0
    process_alpha: float = 0.2
    uncertainty_weight: float = 1.0
    failure_cost_rate: float = 4.0
    degradation_weight: float = 0.15
    query_cost_ms_seconds: float = 60.0
    min_samples: int = 3

    def __post_init__(self):
        positive = (self.measurement_variance, self.process_floor, self.process_ceiling, self.process_alpha)
        weights = (self.uncertainty_weight, self.failure_cost_rate, self.degradation_weight,
                   self.query_cost_ms_seconds)
        if any(not isfinite(value) or value <= 0 for value in positive):
            raise ValueError("P6 variances and process_alpha must be positive")
        if any(not isfinite(value) or value < 0 for value in weights):
            raise ValueError("P6 cost weights must be finite and nonnegative")
        if self.process_floor > self.process_ceiling or self.process_alpha > 1:
            raise ValueError("P6 requires process_floor <= process_ceiling and process_alpha <= 1")
        if not isinstance(self.min_samples, int) or self.min_samples < 2:
            raise ValueError("P6 min_samples must be an integer >= 2")


@dataclass(frozen=True)
class NamedRoute:
    name: str
    policy: str
    ttl: int = 5
    ttl_strategy: str = "fixed"
    metric: str | None = None

    def __post_init__(self):
        from .policies import policy_names
        if not self.name or "." not in self.name:
            raise ValueError("DNS name must be a qualified domain name")
        if self.policy not in policy_names():
            raise ValueError(f"Unsupported policy: {self.policy}")
        if self.ttl_strategy not in ("fixed", "rule", "decision"):
            raise ValueError(f"Unsupported TTL strategy: {self.ttl_strategy}")
        if not 0 <= self.ttl <= 86400:
            raise ValueError("DNS TTL must be between 0 and 86400 seconds")
        predictive = self.policy in ("p6", "p6-v0")
        if self.ttl_strategy == "decision" and not predictive:
            raise ValueError("Decision TTL requires P6")
        if predictive and (self.ttl_strategy == "rule" or (self.ttl_strategy == "fixed" and self.ttl == 0)):
            raise ValueError("P6 requires decision TTL or a positive fixed TTL")
        if self.metric not in (None, "tcp", "ttfb") or ((predictive or self.policy == "p5") and self.metric == "tcp"):
            raise ValueError("Unsupported policy latency metric")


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
    p5: P5Settings = field(default_factory=P5Settings)
    p6: P6Settings = field(default_factory=P6Settings)
    ttl_strategy: str = "fixed"
    metric: str | None = None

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
        return (NamedRoute(self.name, self.policy, self.ttl, self.ttl_strategy, self.metric), *self.names)


def _named_route(row, ttl, *, default_policy=None):
    policy = str(row["policy"] if default_policy is None else row.get("policy", default_policy)).lower()
    strategy = row.get("ttl_strategy", "decision" if policy in ("p6", "p6-v0") else "fixed")
    metric = row.get("metric")
    return NamedRoute(str(row["name"]).rstrip(".").lower(), policy, int(row.get("ttl", ttl)),
                      str(strategy).lower(), str(metric).lower() if metric is not None else None)


def from_mapping(data: dict[str, Any]) -> Settings:
    dns = data["dns"]
    probe = data.get("probe", {})
    p4 = data.get("p4", {})
    ttl = int(dns.get("ttl", 5))
    rows = dns.get("names", [])
    if not isinstance(rows, list):
        raise ValueError("dns.names must be a list")
    routes = tuple(_named_route(row, ttl) for row in rows)
    if "name" in dns:
        primary = _named_route(dns, ttl, default_policy="p1")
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
        ttl_strategy=primary.ttl_strategy,
        metric=primary.metric,
        names=routes,
        zone=dns.get("zone"),
        nameserver_address=str(dns.get("nameserver_address", "172.29.123.10")),
        negative_ttl=int(dns.get("negative_ttl", 5)),
        backends=tuple(Backend(str(row["id"]), str(row["address"])) for row in data["backends"]),
        p4=P4Settings(
            alpha=float(p4.get("alpha", 0.3)),
            hysteresis_fraction=float(p4.get("hysteresis_fraction", 0.10)),
        ),
        p5=P5Settings(**data.get("p5", {})),
        p6=P6Settings(**data.get("p6", {})),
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
