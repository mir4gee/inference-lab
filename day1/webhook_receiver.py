"""Tiny Alertmanager webhook receiver for the lab: prints one line per alert and appends the raw JSON to a log.

Usage: python webhook_receiver.py [bind_host] [port] [logfile]
Binds to the docker bridge gateway by default so only local containers can reach it.
"""
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

HOST = sys.argv[1] if len(sys.argv) > 1 else "172.17.0.1"
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 5001
LOG = sys.argv[3] if len(sys.argv) > 3 else "../logs/webhook.log"
MAX_BODY = 1_000_000


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        n = min(int(self.headers.get("Content-Length", 0)), MAX_BODY)
        body = self.rfile.read(n)
        try:
            payload = json.loads(body)
            lines = [
                f"{time.strftime('%H:%M:%S')} {a['status'].upper():8} {a['labels'].get('alertname')} "
                f"{a['annotations'].get('summary', '')}"
                for a in payload.get("alerts", [])
            ]
        except (ValueError, KeyError, AttributeError):
            lines = [f"{time.strftime('%H:%M:%S')} unparseable body ({len(body)} bytes)"]
        with open(LOG, "a") as f:
            f.write("\n".join(lines) + "\n" + body.decode(errors="replace") + "\n")
        print("\n".join(lines), flush=True)
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_):
        pass


HTTPServer((HOST, PORT), Handler).serve_forever()
