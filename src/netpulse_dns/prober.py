"""TCP ve HTTP ölçümlerini toplar, sağlık durumunu tamamlanan turlarla günceller."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
import http.client
import io
import json
import logging
from math import ceil
import socket
from threading import Event, Lock, RLock, Thread
from time import monotonic, perf_counter
from types import MappingProxyType
from typing import Callable, Mapping

from .config import Backend, ProbeSettings, Settings
from .events import record_event

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProbeMeasurement:
    success: bool
    tcp_connect_ms: float | None = None
    error: str = ""
    http_ttfb_ms: float | None = None


@dataclass(frozen=True)
class BackendSnapshot:
    status: str = "UNKNOWN"
    tcp_connect_ms: float | None = None
    consecutive_failures: int = 0
    consecutive_successes: int = 0
    ewma_connect_ms: float | None = None
    measured_at: float | None = None
    last_success_at: float | None = None
    http_ttfb_ms: float | None = None
    round_id: int | None = None
    last_success_round_id: int | None = None
    stale: bool = False
    ewma_ttfb_ms: float | None = None


@dataclass(frozen=True)
class ProbeSample:
    started_at: float
    finished_at: float
    measurement: ProbeMeasurement


@dataclass(frozen=True)
class ProbeRound:
    round_id: int
    scheduled_at: float
    started_at: float
    finished_at: float
    samples: Mapping[str, ProbeSample]
    snapshots: Mapping[str, BackendSnapshot]


class _HTTPProbeReader(io.RawIOBase):
    """HTTP ayrıştırıcısına okuma süresi bütçesini ve ilk baytı sağlayan soket akışı."""

    def __init__(self, sock: socket.socket, deadline: float):
        super().__init__()
        self.sock = sock
        self.deadline = deadline
        self.first_byte_at: float | None = None

    def makefile(self, mode):
        return io.BufferedReader(self)

    def readable(self):
        return True

    def readinto(self, buffer):
        # Parça parça gelen yanıtlar da HTTP aşamasının toplam süresine tabidir.
        remaining = self.deadline - perf_counter()
        if remaining <= 0:
            raise TimeoutError("HTTP deadline exceeded")
        self.sock.settimeout(remaining)
        size = self.sock.recv_into(buffer)
        if size and self.first_byte_at is None:
            self.first_byte_at = perf_counter()
        return size


def check_backend(backend: Backend, settings: ProbeSettings) -> ProbeMeasurement:
    """TCP el sıkışmasını ve ayrı bir bağlantıdaki HTTP /health yanıtını ölç."""
    start = perf_counter()
    try:
        with socket.create_connection((backend.address, settings.http_port), timeout=settings.timeout_seconds):
            tcp_ms = (perf_counter() - start) * 1000.0
    except OSError as exc:
        return ProbeMeasurement(False, error=f"TCP: {exc}")

    # HTTP bütçesi ikinci bağlantının kurulmasını, isteği ve sağlık gövdesini kapsar.
    deadline = perf_counter() + settings.timeout_seconds
    reader = None
    error = ""
    try:
        with closing(http.client.HTTPConnection(backend.address, settings.http_port,
                                                timeout=settings.timeout_seconds)) as connection:
            connection.connect()
            request_started_at = perf_counter()
            if request_started_at >= deadline:
                raise TimeoutError("HTTP deadline exceeded")
            connection.sock.settimeout(deadline - request_started_at)
            connection.request("GET", "/health", headers={"User-Agent": "NetPulse-DNS-Prober",
                                                          "Connection": "close"})
            reader = _HTTPProbeReader(connection.sock, deadline)
            # TTFB, isteğin gönderilmeye başlanmasından ilk yanıt baytına kadar geçer.
            with http.client.HTTPResponse(reader) as response:
                response.begin()
                if response.status != 200:
                    raise ValueError(f"HTTP status {response.status}")
                body = response.read(4097)
                if len(body) > 4096 or response.length not in (None, 0):
                    raise ValueError("Oversized or incomplete HTTP health body")
                payload = json.loads(body.decode("utf-8"))
                if not isinstance(payload, dict) or payload.get("status") != "UP" or payload.get("server") != backend.id:
                    raise ValueError("Unexpected HTTP health response")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        error = f"HTTP: {exc}"

    ttfb_ms = None
    if reader is not None and reader.first_byte_at is not None:
        ttfb_ms = (reader.first_byte_at - request_started_at) * 1000.0
    return ProbeMeasurement(not error, tcp_ms, error, ttfb_ms)


class ProbeMonitor:
    """DNS sorgularından bağımsız ölçüm yapar ve turları tek parça halinde yayınlar."""

    def __init__(
        self,
        settings: Settings,
        checker: Callable[[Backend, ProbeSettings], ProbeMeasurement] = check_backend,
        *, clock=monotonic, recorder=None, observe: Callable[[ProbeRound], None] | None = None,
    ):
        self.settings = settings
        self._checker = checker
        self.clock = clock
        self.recorder = recorder
        self._observers = [observe] if observe is not None else []
        self._lock = RLock()
        self._round_lock = Lock()
        self._history: deque[ProbeRound] = deque(maxlen=8)
        self._initial_states = {backend.id: BackendSnapshot() for backend in settings.backends}
        self._max_sample_age = settings.probe.max_sample_age
        self._stop = Event()
        self._thread: Thread | None = None

    def history(self) -> tuple[ProbeRound, ...]:
        """Son sekiz tamamlanmış turu eskiden yeniye döndür."""
        with self._lock:
            return tuple(self._history)

    def snapshot(self) -> dict[str, BackendSnapshot]:
        """Karar anında güncelliğini yitirmiş başarılı ölçümleri uygunluk dışına al."""
        with self._lock:
            states = self._history[-1].snapshots if self._history else self._initial_states
        now = self.clock()
        return {
            backend_id: replace(state, status="UNKNOWN", tcp_connect_ms=None, http_ttfb_ms=None,
                                ewma_connect_ms=None, ewma_ttfb_ms=None, stale=True)
            if state.status == "UP" and state.last_success_at is not None
            and now - state.last_success_at >= self._max_sample_age else state
            for backend_id, state in states.items()
        }

    @contextmanager
    def routing_view(self, *, include_history=False):
        """Politika güncellemesi ve DNS seçimi aynı yayın sınırını paylaşır."""
        with self._lock:
            yield self.snapshot(), (self.history() if include_history else ())

    def subscribe(self, observe: Callable[[ProbeRound], None]) -> None:
        """Yeni politika örneklerini eldeki turlarla başlat ve sonraki turları ilet."""
        with self._lock:
            for completed in self._history:
                observe(completed)
            self._observers.append(observe)

    def _sample(self, backend: Backend) -> ProbeSample:
        started_at = self.clock()
        try:
            measurement = self._checker(backend, self.settings.probe)
        except Exception as exc:
            logger.exception("Beklenmeyen ölçüm hatası backend=%s", backend.id)
            measurement = ProbeMeasurement(False, error=str(exc))
        return ProbeSample(started_at, self.clock(), measurement)

    def run_once(self, *, scheduled_at: float | None = None) -> ProbeRound:
        """Her sunucu için bir görev çalıştır ve bütün sonuçlar gelince turu yayınla."""
        with self._round_lock:
            latest = self._history[-1] if self._history else None
            previous = latest.snapshots if latest else self._initial_states
            round_id = latest.round_id + 1 if latest else 1
            started_at = self.clock()
            if scheduled_at is None:
                scheduled_at = started_at
            with ThreadPoolExecutor(max_workers=len(self.settings.backends)) as pool:
                samples = {backend.id: sample for backend, sample in zip(
                    self.settings.backends, pool.map(self._sample, self.settings.backends))}
            snapshots = {
                backend_id: self._transition(previous[backend_id], sample, round_id)
                for backend_id, sample in samples.items()
            }
            completed = ProbeRound(round_id, scheduled_at, started_at, self.clock(),
                                   MappingProxyType(samples), MappingProxyType(snapshots))
            # Aynı kilit, geçmişe eklemeyi ve yeni karar snapshot'ının görünürlüğünü birleştirir.
            with self._lock:
                self._history.append(completed)
                for observe in self._observers:
                    try:
                        observe(completed)
                    except Exception:
                        logger.exception("Ölçüm turu işlenemedi round_id=%d", round_id)
            self._record_round(completed, previous)
            return completed

    def _transition(self, state: BackendSnapshot, sample: ProbeSample, round_id: int) -> BackendSnapshot:
        """Ardışık başarı ve hata sayaçlarını, son başarılı ölçümü ve EWMA'yı güncelle."""
        config = self.settings.probe
        measurement = sample.measurement
        if measurement.success:
            successes = state.consecutive_successes + 1
            # UNKNOWN ilk başarıda UP olur. DOWN durumundan dönüş için k_rise gerekir.
            status = "UP" if state.status != "DOWN" or successes >= config.k_rise else "DOWN"
            expired = (state.last_success_at is not None and
                       sample.finished_at - state.last_success_at >= self._max_sample_age)
            # İki seride de yeni örneğin ağırlığı alfa. Bayat geçmişten sonra seri baştan başlar.
            alpha = self.settings.p4.alpha

            def ewma(value, previous):
                if status != "UP" or value is None:
                    return None
                return value if expired or previous is None else alpha * value + (1 - alpha) * previous

            return BackendSnapshot(
                status=status, tcp_connect_ms=measurement.tcp_connect_ms,
                consecutive_successes=successes if status == "DOWN" else 0,
                ewma_connect_ms=ewma(measurement.tcp_connect_ms, state.ewma_connect_ms),
                ewma_ttfb_ms=ewma(measurement.http_ttfb_ms, state.ewma_ttfb_ms),
                measured_at=sample.finished_at, last_success_at=sample.finished_at,
                http_ttfb_ms=measurement.http_ttfb_ms, round_id=round_id, last_success_round_id=round_id,
            )

        failures = state.consecutive_failures + 1
        status = "DOWN" if failures >= config.k_fail else state.status
        # Başarısız örnek, eşik dolana kadar elde tutulan başarılı değerlerin yerine geçmez.
        return replace(
            state, status=status, consecutive_failures=failures if status != "DOWN" else 0,
            consecutive_successes=0, ewma_connect_ms=state.ewma_connect_ms if status == "UP" else None,
            ewma_ttfb_ms=state.ewma_ttfb_ms if status == "UP" else None,
            measured_at=sample.finished_at, round_id=round_id,
        )

    def _record_round(self, completed: ProbeRound, previous: Mapping[str, BackendSnapshot]) -> None:
        """Ham ölçümleri, sağlık geçişlerini ve turun zaman sınırlarını kaydet."""
        for backend_id, sample in completed.samples.items():
            state = completed.snapshots[backend_id]
            measurement = sample.measurement
            previous_status = previous[backend_id].status
            logger.info("probe round_id=%d backend=%s status=%s success=%s tcp_connect_ms=%s "
                        "http_ttfb_ms=%s ewma_ms=%s error=%s", completed.round_id, backend_id, state.status,
                        measurement.success, measurement.tcp_connect_ms, measurement.http_ttfb_ms,
                        state.ewma_connect_ms, measurement.error or "-")
            if state.status != previous_status:
                logger.info("health_change backend=%s %s->%s", backend_id, previous_status, state.status)
            if self.recorder is None:
                continue
            record_event(
                self.recorder, "probe_sample", backend=backend_id, round_id=completed.round_id,
                started_at=sample.started_at, measured_at=sample.finished_at, finished_at=sample.finished_at,
                last_success_at=state.last_success_at, last_success_round_id=state.last_success_round_id,
                success=measurement.success, tcp_connect_ms=measurement.tcp_connect_ms,
                http_ttfb_ms=measurement.http_ttfb_ms, retained_tcp_connect_ms=state.tcp_connect_ms,
                retained_http_ttfb_ms=state.http_ttfb_ms, ewma_connect_ms=state.ewma_connect_ms,
                ewma_ttfb_ms=state.ewma_ttfb_ms,
                status=state.status, consecutive_failures=state.consecutive_failures,
                consecutive_successes=state.consecutive_successes, error=measurement.error or None,
            )
            if state.status != previous_status:
                record_event(self.recorder, "health_change", backend=backend_id, round_id=completed.round_id,
                             measured_at=sample.finished_at, previous_status=previous_status, status=state.status)
        if self.recorder is not None:
            record_event(self.recorder, "probe_round", round_id=completed.round_id,
                         scheduled_at=completed.scheduled_at, started_at=completed.started_at,
                         finished_at=completed.finished_at, sample_count=len(completed.samples))

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("Prober is already running")
        self._thread = Thread(target=self._run, name="netpulse-prober", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2 * self.settings.probe.timeout_seconds + 1)

    def _run(self) -> None:
        if self._stop.is_set():
            return
        interval = self.settings.probe.interval_seconds
        history = self.history()
        latest = history[-1] if history else self.run_once()
        deadline = latest.scheduled_at + interval
        while not self._stop.is_set():
            now = self.clock()
            # Tur uzadığında kaçırılan zaman dilimlerini atla, birikmiş turları peş peşe çalıştırma.
            if deadline < now:
                deadline += ceil((now - deadline) / interval) * interval
            if self._stop.wait(max(0, deadline - now)):
                break
            self.run_once(scheduled_at=deadline)
            deadline += interval
