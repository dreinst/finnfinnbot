"""WAHA tiruan untuk tes: mencatat sendText dan sendSticker, menyajikan berkas media, menjawab LID dan status sesi.

Bisa dipakai dari tes unit (kelas WahaTiruan) atau dijalankan sendiri untuk uji ujung ke ujung:
    python3 tests/waha_tiruan.py --port 3999 --key kunci --files tests/fixtures/wa --log /tmp/kirim.jsonl
"""
import argparse
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class WahaTiruan:
    def __init__(self, key="kunci-uji", session="gufinn", port=0, files_dir=None, log_path=None):
        self.key, self.session, self.files_dir, self.log_path = key, session, files_dir, log_path
        self.sent, self.files, self.lids, self.requests = [], {}, {}, []
        self.status = {"name": session, "status": "WORKING", "me": {"id": "6281200000001@c.us", "pushName": "Gufinn"}}
        self.reject_reply_to = False
        self.stickers, self.urutan, self.sticker_status = [], [], 201  # urutan: jalur POST sesuai urutan kiriman
        self.lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _out(self, code, obj=None, raw=None, ctype="application/json"):
                body = raw if raw is not None else json.dumps(obj if obj is not None else {}).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _auth(self):
                with owner.lock:
                    owner.requests.append((self.command, self.path, self.headers.get("X-Api-Key")))
                if self.headers.get("X-Api-Key") != owner.key:
                    self._out(401, {"error": "kunci salah"})
                    return False
                return True

            def do_GET(self):
                if not self._auth():
                    return
                path = self.path.split("?")[0]
                if path.startswith("/api/files/"):
                    name = path[len("/api/files/"):]
                    data = owner.files.get(name)
                    if data is None and owner.files_dir:
                        full = os.path.normpath(os.path.join(owner.files_dir, os.path.basename(name)))
                        if os.path.isfile(full):
                            with open(full, "rb") as f:
                                data = f.read()
                    return self._out(200, raw=data, ctype="application/octet-stream") if data is not None else self._out(404)
                if path.startswith(f"/api/{owner.session}/lids/"):
                    from urllib.parse import unquote
                    lid = unquote(path.rsplit("/", 1)[1])
                    pn = owner.lids.get(lid)
                    return self._out(200, {"lid": lid, "pn": pn}) if pn else self._out(404, {"error": "tidak ada"})
                if path == f"/api/sessions/{owner.session}":
                    return self._out(200, owner.status)
                self._out(404)

            def do_POST(self):
                if not self._auth():
                    return
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                with owner.lock:
                    owner.urutan.append(self.path)
                if self.path == "/api/sendSticker":
                    if owner.sticker_status >= 400:
                        return self._out(owner.sticker_status, {"error": "stiker ditolak"})
                    with owner.lock:
                        owner.stickers.append(body)
                    return self._out(201, {"id": f"true_{body.get('chatId')}_ST{len(owner.stickers):05d}"})
                if self.path == "/api/sendText":
                    if owner.reject_reply_to and body.get("reply_to"):
                        return self._out(400, {"error": "reply_to ditolak"})
                    with owner.lock:
                        owner.sent.append(body)
                        mid = f"true_{body.get('chatId')}_GF{len(owner.sent):05d}"
                        if owner.log_path:
                            with open(owner.log_path, "a") as f:
                                f.write(json.dumps({"kejadian": "sendText", "_id": f"GF{len(owner.sent):05d}"}) + "\n")
                    return self._out(201, {"id": mid, "timestamp": 1})
                self._out(404)

        self.srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.srv.daemon_threads = True
        self.thread = threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.srv.server_address[1]}"

    def texts(self):
        with self.lock:
            return [b["text"] for b in self.sent]

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=3999)
    ap.add_argument("--key", default="kunci-uji")
    ap.add_argument("--session", default="gufinn")
    ap.add_argument("--files", default=None)
    ap.add_argument("--log", default=None)
    ap.add_argument("--lid", action="append", default=[], help="lid=nomor, misalnya 123@lid=6281234567890@c.us")
    a = ap.parse_args()
    w = WahaTiruan(a.key, a.session, a.port, a.files, a.log)
    for pair in a.lid:
        k, v = pair.split("=", 1)
        w.lids[k] = v
    print("WAHA tiruan di", w.url, flush=True)
    threading.Event().wait()
