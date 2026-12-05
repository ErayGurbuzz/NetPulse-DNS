"""Thread-safe JSON Lines event stream for laboratory measurements."""
from datetime import datetime, timezone
import json
from threading import Lock
from time import monotonic
from uuid import uuid4


class EventRecorder:
    def __init__(self, stream, *, run_id=None, clock=monotonic, wall_clock=None):
        self.stream = stream
        self.run_id = run_id or uuid4().hex
        self.clock = clock
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._lock = Lock()
        self._sequence = 0

    def emit(self, event_type, **fields):
        with self._lock:
            self._sequence += 1
            event = {
                **fields,
                "schema_version": 1,
                "run_id": self.run_id,
                "sequence": self._sequence,
                "monotonic_s": self.clock(),
                "timestamp_utc": self.wall_clock().isoformat(),
                "event_type": event_type,
            }
            self.stream.write(json.dumps(event, allow_nan=False) + "\n")
            self.stream.flush()
