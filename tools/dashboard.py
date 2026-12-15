"""Gerçek DNS olaylarını yerel, salt okunur bir izleme ekranında sun."""
import argparse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
from threading import Lock

TOOLS = Path(__file__).resolve().parent
TAIL_BYTES = 1024 * 1024


class EventView:
    def __init__(self, path):
        self.path = path
        self.lock = Lock()
        self.run_id = None
        self.decisions = {}

    def read_tail(self):
        if self.path:
            with self.path.open("rb") as stream:
                stream.seek(max(0, self.path.stat().st_size - TAIL_BYTES))
                return stream.read(TAIL_BYTES).decode("utf-8", errors="replace")
        command = ("docker", "compose", "exec", "-T", "dns", "tail", "-c", str(TAIL_BYTES),
                   "/tmp/netpulse-events.jsonl")
        return subprocess.run(command, cwd=TOOLS.parent, check=True, capture_output=True,
                              timeout=5, encoding="utf-8", errors="replace").stdout

    def current(self):
        """Son tamamlanan turu ve aynı DNS sürecine ait son kararları göster."""
        with self.lock:
            text = self.read_tail()
            rows = []
            for line in text.rpartition("\n")[0].splitlines():
                if not line.startswith("{"):
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    # Tail kesiminin başında yarım bir satır bulunabilir.
                    continue
                if "run_id" in row and "event_type" in row:
                    rows.append(row)
            if not rows:
                return {"round": None, "samples": [], "decisions": {}, "events": [], "archive": bool(self.path)}
            run_id = rows[-1]["run_id"]
            if run_id != self.run_id:
                self.run_id, self.decisions = run_id, {}
            events = [row for row in rows if row["run_id"] == run_id]
            completed = [row for row in events if row["event_type"] == "probe_round"][-30:]
            round_ids = {row["round_id"] for row in completed}
            samples = [row for row in events if row["event_type"] == "probe_sample" and row["round_id"] in round_ids]
            for row in events:
                if row["event_type"] == "dns_decision":
                    self.decisions[row["name"]] = {key: val for key, val in row.items() if key != "snapshots"}
            return dict(round=completed[-1] if completed else None, samples=samples,
                        decisions=dict(self.decisions), archive=bool(self.path),
                        events=[row for row in events
                                if row["event_type"] in ("health_change", "selection_change")][-14:][::-1])


def serve(view, port):
    page = (TOOLS / "dashboard.html").read_bytes()

    class DashboardHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/":
                self.send_content(200, "text/html; charset=utf-8", page)
            elif self.path == "/api/state":
                try:
                    response = view.current()
                except (OSError, subprocess.SubprocessError):
                    self.send_content(503, "application/json", b'{"error":"DNS olay kaynagina erisilemiyor"}')
                    return
                response["read_at"] = datetime.now(timezone.utc).isoformat()
                self.send_content(200, "application/json", json.dumps(response, allow_nan=False).encode("utf-8"))
            else:
                self.send_error(404)

        def send_content(self, code, content_type, body):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", port), DashboardHandler) as server:
        print(f"NetPulse-DNS http://127.0.0.1:{port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--log", type=Path, help="Canlı Docker kaydı yerine bir JSONL kopyası oku")
    args = parser.parse_args()
    try:
        serve(EventView(args.log), args.port)
    except KeyboardInterrupt:
        pass
