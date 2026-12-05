"""Background TCP/HTTP probes and consecutive-success/failure health state.

TCP connect time is the duration of socket.create_connection(), not ICMP RTT,
HTTP response time, or a measurement of backend application processing.
"""
from dataclasses import dataclass
import json
import logging
import socket
from threading import Event, Lock, Thread
from time import perf_counter
from typing import Callable
from urllib.request import ProxyHandler, Request, build_opener

from .config import Backend, ProbeSettings, Settings

logger = logging.getLogger("netpulse_dns.prober")
_http = build_opener(ProxyHandler({}))


@dataclass(frozen=True)
class ProbeMeasurement:
    success: bool
    tcp_connect_ms: float | None = None
    error: str = ""


@dataclass(frozen=True)
class BackendSnapshot:
    status: str = "UNKNOWN"
    tcp_connect_ms: float | None = None
    consecutive_failures: int = 0
    consecutive_successes: int = 0


def check_backend(backend: Backend, settings: ProbeSettings) -> ProbeMeasurement:
    """Time a TCP connect, then verify /health on a separate HTTP connection."""
    start = perf_counter()
    try:
        with socket.create_connection((backend.address, settings.http_port), timeout=settings.timeout_seconds):
            tcp_ms = (perf_counter() - start) * 1000.0
    except OSError as exc:
        return ProbeMeasurement(False, error=f"TCP: {exc}")

    try:
        request = Request(
            f"http://{backend.address}:{settings.http_port}/health",
            headers={"User-Agent": "NetPulse-DNS-Prober"},
        )
        with _http.open(request, timeout=settings.timeout_seconds) as response:
            if response.status != 200:
                raise ValueError(f"HTTP status {response.status}")
            payload = json.loads(response.read(4096).decode("utf-8"))
        if payload.get("status") != "UP" or payload.get("server") != backend.id:
            raise ValueError("Unexpected HTTP health response")
    except (OSError, ValueError, KeyError) as exc:
        return ProbeMeasurement(False, error=f"HTTP: {exc}")

    return ProbeMeasurement(True, tcp_connect_ms=tcp_ms)


class ProbeMonitor:
    """Probes independently of DNS requests; publishes consistent snapshots."""

    def __init__(
        self,
        settings: Settings,
        checker: Callable[[Backend, ProbeSettings], ProbeMeasurement] = check_backend,
    ):
        self.settings = settings
        self._checker = checker
        self._lock = Lock()
        self._states = {backend.id: BackendSnapshot() for backend in settings.backends}
        self._stop = Event()
        self._thread: Thread | None = None

    def snapshot(self) -> dict[str, BackendSnapshot]:
        with self._lock:
            return dict(self._states)

    def run_once(self) -> None:
        """One complete measurement cycle; also useful for deterministic tests."""
        for backend in self.settings.backends:
            try:
                measurement = self._checker(backend, self.settings.probe)
            except Exception as exc:
                logger.exception("Unexpected probe error backend=%s", backend.id)
                measurement = ProbeMeasurement(False, error=str(exc))
            with self._lock:
                previous = self._states[backend.id]
                updated = self._transition(previous, measurement)
                self._states[backend.id] = updated
            if updated.status != previous.status:
                logger.info("health_change backend=%s %s->%s", backend.id, previous.status, updated.status)
            logger.info(
                "probe backend=%s status=%s success=%s tcp_connect_ms=%s failures=%s successes=%s error=%s",
                backend.id,
                updated.status,
                measurement.success,
                f"{measurement.tcp_connect_ms:.3f}" if measurement.tcp_connect_ms is not None else "-",
                updated.consecutive_failures,
                updated.consecutive_successes,
                measurement.error or "-",
            )

    def _transition(self, state: BackendSnapshot, measurement: ProbeMeasurement) -> BackendSnapshot:
        config = self.settings.probe
        if measurement.success:
            successes = state.consecutive_successes + 1
            # On startup UNKNOWN becomes UP on the first successful check;
            # recovering from DOWN requires k_rise consecutive successes.
            status = "UP" if state.status == "UNKNOWN" or successes >= config.k_rise else state.status
            return BackendSnapshot(
                status=status,
                tcp_connect_ms=measurement.tcp_connect_ms,
                consecutive_failures=0,
                consecutive_successes=successes if status == "DOWN" else 0,
            )

        failures = state.consecutive_failures + 1
        status = "DOWN" if failures >= config.k_fail else state.status
        return BackendSnapshot(
            status=status,
            # Keep the last *successful* TCP measurement while UP; after k_fail
            # the backend is excluded by health-aware policies anyway.
            tcp_connect_ms=state.tcp_connect_ms,
            consecutive_failures=failures if status != "DOWN" else 0,
            consecutive_successes=0,
        )

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("Prober is already running")
        self._thread = Thread(target=self._run, name="netpulse-prober", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.settings.probe.timeout_seconds * len(self.settings.backends) * 2 + 1)

    def _run(self) -> None:
        while not self._stop.wait(self.settings.probe.interval_seconds):
            self.run_once()
