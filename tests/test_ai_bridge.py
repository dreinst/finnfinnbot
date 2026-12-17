import http.client
import importlib.util
import ipaddress
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BRIDGE = os.path.join(os.path.dirname(__file__), "..", "deploy", "gufinn_ai_bridge.py")


class Upstream(BaseHTTPRequestHandler):
    calls = []

    def log_message(self, *_args):
        return

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.calls.append((self.path, self.headers.get("Authorization"), self.headers.get("User-Agent"), body))
        out = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class BridgeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        Path(tmp.name, "key").write_text("k" * 43)
        old_key_file = os.environ.get("GUFINN_AI_BRIDGE_KEY_FILE")
        if old_key_file is None:
            self.addCleanup(lambda: os.environ.pop("GUFINN_AI_BRIDGE_KEY_FILE", None))
        else:
            self.addCleanup(lambda: os.environ.__setitem__("GUFINN_AI_BRIDGE_KEY_FILE", old_key_file))
        os.environ["GUFINN_AI_BRIDGE_KEY_FILE"] = os.path.join(tmp.name, "key")
        spec = importlib.util.spec_from_file_location("gufinn_ai_bridge_test", BRIDGE)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.mod.NETWORK = ipaddress.ip_network("127.0.0.0/8")
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.mod.UPSTREAM = ("127.0.0.1", self.upstream.server_address[1])
        self.bridge = ThreadingHTTPServer(("127.0.0.1", 0), self.mod.Handler)
        for server in (self.upstream, self.bridge):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        Upstream.calls.clear()

    def request(self, key=None):
        con = http.client.HTTPConnection("127.0.0.1", self.bridge.server_address[1], timeout=5)
        headers = {"Content-Type": "application/json"}
        if key is not None:
            headers["Authorization"] = "Bearer " + key
        con.request("POST", "/v1/chat/completions", body=b'{"model":"uji"}', headers=headers)
        response = con.getresponse()
        data = response.read()
        status = response.status
        con.close()
        return status, data

    def test_tanpa_atau_dengan_kunci_salah_ditolak(self):
        for key in (None, "salah"):
            status, data = self.request(key)
            self.assertEqual(status, 401)
            self.assertEqual(json.loads(data), {"error": "tidak diizinkan"})
        self.assertEqual(Upstream.calls, [])

    def test_kunci_benar_diteruskan_tanpa_kredensial_pengguna(self):
        status, data = self.request("k" * 43)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data), {"ok": True})
        self.assertEqual(len(Upstream.calls), 1)
        path, authorization, agent, body = Upstream.calls[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(authorization, "Bearer managed-by-gufinn")
        self.assertEqual(agent, "Mozilla/5.0")
        self.assertEqual(json.loads(body), {"model": "uji"})
