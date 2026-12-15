"""A small HTTP backend shared by the three Docker services."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from time import sleep

SERVER_ID = os.environ.get("SERVER_ID", "UNKNOWN")
APP_PORT = int(os.environ.get("APP_PORT", "8000"))
DELAY_FILE = Path("/tmp/netpulse-http-delay-ms")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ("/", "/health"):
            self.send_error(404, "Not found")
            return

        # Gray Failure yalnızca uygulama yanıtını geciktirir. TCP el sıkışması normal kalır.
        try:
            delay_ms = int(DELAY_FILE.read_text())
        except FileNotFoundError:
            delay_ms = 0
        if delay_ms:
            sleep(delay_ms / 1000)

        payload = json.dumps({"server": SERVER_ID, "status": "UP"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


if __name__ == "__main__":
    print(f"[backend {SERVER_ID}] listening on 0.0.0.0:{APP_PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", APP_PORT), Handler).serve_forever()
