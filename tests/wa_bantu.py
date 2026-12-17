"""Perlengkapan bersama tes WhatsApp: database sementara, WAHA tiruan, server web, dan pembuat event bertanda tangan."""
import hashlib
import hmac
import http.client
import json
import logging
import os
import tempfile
import threading
import time
import unittest

from finnfinn import config, db, web, wa

from .waha_tiruan import WahaTiruan

OWNER = "6281234567890"
LAIN = "6289999999999"
KUNCI = "kunci-uji"
RAHASIA = "rahasia-hmac"
ORIGIN = "https://gufinn.example"
ENV = ("WAHA_URL", "WAHA_API_KEY", "WAHA_SESSION", "WA_HMAC", "WA_OWNERS", "WA_STT", "GUFINN_ORIGIN", "GUFINN_ACCESS_HASH",
       "OWNER_IDS", "FIRST_OWNER", "TELEGRAM_ENABLED", "DEV_NO_AUTH", "OCR_ENABLED",
       "GUFINN_AI_BASE_URL", "GUFINN_AI_API_KEY", "GUFINN_AI_MODEL", "GUFINN_AI_TIMEOUT", "GUFINN_STIKER_DIR")


def event(mid, text=None, frm=OWNER + "@c.us", ts=None, alt=None, from_me=False, message=None, session="gufinn", **payload):
    info = {"Chat": frm, "Sender": frm, "IsFromMe": from_me}
    if alt is not None:
        info["SenderAlt"] = alt
    p = {"id": f"{'true' if from_me else 'false'}_{frm}_{mid}", "timestamp": int(time.time() if ts is None else ts),
         "from": frm, "fromMe": from_me, "body": text or "", "hasMedia": False,
         "_data": {"Info": info, "Message": message if message is not None else {"conversation": text or ""}}, **payload}
    return {"event": "message", "session": session, "payload": p}


def sign(raw, key=RAHASIA):
    return hmac.new(key.encode(), raw, hashlib.sha512).hexdigest()


class WaBase(unittest.TestCase):
    """Setiap tes: database baru, WAHA tiruan baru, server web baru, env WhatsApp terisi."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log_off = logging.root.manager.disable  # tes lain mematikan logging di tingkat modul; tes WA memeriksa isi log
        logging.disable(logging.NOTSET)
        self.saved = {k: getattr(config, k) for k in ENV}
        db.init(os.path.join(self.tmp.name, "t.db"))
        self.waha = WahaTiruan(KUNCI)
        config.WAHA_URL, config.WAHA_API_KEY, config.WAHA_SESSION = self.waha.url, KUNCI, "gufinn"
        config.WA_HMAC, config.WA_OWNERS, config.WA_STT = RAHASIA, [OWNER], True
        config.GUFINN_ORIGIN = ORIGIN
        config.GUFINN_ACCESS_HASH = hashlib.sha256(b"kunci-web").hexdigest()
        config.OWNER_IDS, config.FIRST_OWNER, config.TELEGRAM_ENABLED, config.DEV_NO_AUTH = set(), None, False, False
        config.OCR_ENABLED = True
        config.GUFINN_AI_BASE_URL = config.GUFINN_AI_API_KEY = config.GUFINN_AI_MODEL = ""
        config.GUFINN_AI_TIMEOUT = 45
        config.GUFINN_STIKER_DIR = os.path.join(self.tmp.name, "tanpa-stiker")  # tes stiker mengisi foldernya sendiri
        web._buckets.clear()
        web._windows.clear() if hasattr(web, "_windows") else None
        wa._sent.clear()
        wa._lid_fail.clear()
        self.srv = web.ServerWeb(("127.0.0.1", 0), web.Handler)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()
        self.port = self.srv.server_address[1]

    def tearDown(self):
        wa.wait_idle()
        self.srv.shutdown()
        self.srv.server_close()
        self.waha.close()
        for k, v in self.saved.items():
            setattr(config, k, v)
        db.close()
        self.tmp.cleanup()
        logging.disable(self.log_off)

    def http(self, method, path, body=None, headers=None, raw=None):
        con = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers or {})
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            h.setdefault("Content-Type", "application/json")
        con.request(method, path, body=data, headers=h)
        r = con.getresponse()
        out = r.read()
        con.close()
        ct = r.getheader("Content-Type", "")
        return r.status, (json.loads(out) if ct.startswith("application/json") and out else out), r.headers

    def post_event(self, ev, key=RAHASIA, wait=True):
        raw = json.dumps(ev).encode()
        status = self.http("POST", "/api/wa/webhook", raw=raw, headers={
            "Content-Type": "application/json", "X-Webhook-Hmac": sign(raw, key), "X-Webhook-Hmac-Algorithm": "sha512"})[0]
        if wait:
            wa.wait_idle()
        return status
