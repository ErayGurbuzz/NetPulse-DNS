"""Background TCP/HTTP probes and consecutive-success/failure health state.

TCP connect time is the duration of socket.create_connection(), not ICMP RTT,
HTTP response time, or a measurement of backend application processing.
"""
from dataclasses import dataclass, replace
import json
import logging
import socket
from threading import Event, Lock, Thread
from time import monotonic, perf_counter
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
    ewma_connect_ms: float | None = None
    measured_at: float | None = None
    last_success_at: float | None = None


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
        if not isinstance(payload, dict) or payload.get("status") != "UP" or payload.get("server") != backend.id:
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
        *, clock=monotonic, recorder=None,
    ):
        self.settings = settings
        self._checker = checker
        self.clock = clock
        self.recorder = recorder
        self._lock = Lock()
        self._states = {backend.id: BackendSnapshot() for backend in settings.backends}
        self._stop = Event()
        self._thread: Thread | None = None
        self._round = 0

    def snapshot(self) -> dict[str, BackendSnapshot]:
        with self._lock:
            return dict(self._states)

    def run_once(self) -> None:
        """One complete measurement cycle; also useful for deterministic tests."""
        self._round += 1
        for backend in self.settings.backends:
            try:
                measurement = self._checker(backend, self.settings.probe)
            except Exception as exc:
                logger.exception("Unexpected probe error backend=%s", backend.id)
                measurement = ProbeMeasurement(False, error=str(exc))
            measured_at = self.clock()
            with self._lock:
                previous = self._states[backend.id]
                updated = self._transition(previous, measurement)
                updated = replace(
                    updated, measured_at=measured_at,
                    last_success_at=measured_at if measurement.success else previous.last_success_at,
                )
                self._states[backend.id] = updated
                if self.recorder is not None:
                    self.recorder.emit(
                        "probe_sample", backend=backend.id, round_id=self._round,
                        measured_at=measured_at, last_success_at=updated.last_success_at,
                        success=measurement.success, tcp_connect_ms=measurement.tcp_connect_ms,
                        retained_tcp_connect_ms=updated.tcp_connect_ms,
                        ewma_connect_ms=updated.ewma_connect_ms, status=updated.status,
                        consecutive_failures=updated.consecutive_failures,
                        consecutive_successes=updated.consecutive_successes,
                        error=measurement.error or None,
                    )
                    if updated.status != previous.status:
                        self.recorder.emit(
                            "health_change", backend=backend.id, round_id=self._round,
                            measured_at=measured_at, previous_status=previous.status,
                            status=updated.status,
                        )
            if updated.status != previous.status:
                logger.info("health_change backend=%s %s->%s", backend.id, previous.status, updated.status)
            logger.info(
                "probe backend=%s status=%s success=%s tcp_connect_ms=%s ewma_ms=%s failures=%s successes=%s error=%s",
                backend.id,
                updated.status,
                measurement.success,
                f"{measurement.tcp_connect_ms:.3f}" if measurement.tcp_connect_ms is not None else "-",
                f"{updated.ewma_connect_ms:.3f}" if updated.ewma_connect_ms is not None else "-",
                updated.consecutive_failures,
                updated.consecutive_successes,
                measurement.error or "-",
            )

    def _transition(self, state: BackendSnapshot, measurement: ProbeMeasurement) -> BackendSnapshot:
        config = self.settings.probe
        if measurement.success:
            successes = state.consecutive_successes + 1
            # UNKNOWN becomes UP on the first success; DOWN requires k_rise.
            status = "UP" if state.status == "UNKNOWN" or successes >= config.k_rise else state.status
            # EWMA is updated exactly once per successful *probe*, never per DNS query.
            # A recovering backend starts a fresh EWMA to avoid stale pre-failure samples.
            ewma = None
            if status == "UP" and measurement.tcp_connect_ms is not None:
                previous = state.ewma_connect_ms if state.status == "UP" else None
                alpha = self.settings.p4.alpha
                ewma = (measurement.tcp_connect_ms if previous is None else
                        alpha * measurement.tcp_connect_ms + (1 - alpha) * previous)
            return BackendSnapshot(
                status=status,
                tcp_connect_ms=measurement.tcp_connect_ms,
                consecutive_failures=0,
                consecutive_successes=successes if status == "DOWN" else 0,
                ewma_connect_ms=ewma,
            )

        failures = state.consecutive_failures + 1
        status = "DOWN" if failures >= config.k_fail else state.status
        return BackendSnapshot(
            status=status,
            # Keep most recent successful measurement during a transient failure.
            tcp_connect_ms=state.tcp_connect_ms,
            consecutive_failures=failures if status != "DOWN" else 0,
            consecutive_successes=0,
            ewma_connect_ms=state.ewma_connect_ms if status == "UP" else None,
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
