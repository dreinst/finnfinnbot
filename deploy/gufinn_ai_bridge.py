"""Forwarder HTTP internal Gufinn: wajib API key, lalu meneruskan ke proxy Kimi loopback."""
import hmac
import http.client
import ipaddress
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = os.environ.get("GUFINN_AI_BRIDGE_HOST", "10.0.1.1")
PORT = int(os.environ.get("GUFINN_AI_BRIDGE_PORT", "8463"))
NETWORK = ipaddress.ip_network(os.environ.get("GUFINN_AI_BRIDGE_NETWORK", "10.0.1.0/24"))
KEY_FILE = os.environ.get("GUFINN_AI_BRIDGE_KEY_FILE", "/root/gufinn-ai/bridge.key")
KEY = Path(KEY_FILE).read_text().strip()
UPSTREAM = ("127.0.0.1", 8463)
MAX_BODY = 2 * 1024 * 1024
MAX_RESPONSE = 3 * 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    server_version = "GufinnAI"
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def log_message(self, _format, *_args):
        return

    def _json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self):
        try:
            peer = ipaddress.ip_address(self.client_address[0])
        except ValueError:
            return False
        supplied = self.headers.get("Authorization", "")
        return peer in NETWORK and hmac.compare_digest(supplied, "Bearer " + KEY)

    def do_GET(self):
        if not self._authorized():
            return self._json(401, {"error": "tidak diizinkan"})
        if self.path != "/v1/models":
            return self._json(404, {"error": "rute tidak ditemukan"})
        self._forward("GET")

    def do_POST(self):
        if not self._authorized():
            return self._json(401, {"error": "tidak diizinkan"})
        if self.path != "/v1/chat/completions" or self.headers.get("Transfer-Encoding"):
            return self._json(404, {"error": "rute tidak ditemukan"})
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._json(400, {"error": "panjang isi tidak valid"})
        if not 0 < length <= MAX_BODY:
            return self._json(413, {"error": "isi permintaan terlalu besar"})
        self._forward("POST", self.rfile.read(length))

    def _forward(self, method, body=None):
        con = http.client.HTTPConnection(*UPSTREAM, timeout=120)
        try:
            con.request(method, self.path, body=body, headers={
                "Authorization": "Bearer managed-by-gufinn", "Content-Type": "application/json",
                "Accept": "application/json", "User-Agent": "Mozilla/5.0", "Connection": "close"})
            response = con.getresponse()
            data = response.read(MAX_RESPONSE + 1)
            if len(data) > MAX_RESPONSE:
                return self._json(502, {"error": "jawaban upstream terlalu besar"})
            self.send_response(response.status)
            self.send_header("Content-Type", response.getheader("Content-Type") or "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
        except (OSError, http.client.HTTPException):
            self._json(502, {"error": "upstream tidak tersedia"})
        finally:
            con.close()


if __name__ == "__main__":
    if len(KEY) < 32:
        raise SystemExit("API key bridge harus minimal 32 karakter")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    server.serve_forever()
