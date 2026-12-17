import collections
import hashlib
import hmac
import ipaddress
import json
import logging
import mimetypes
import os
import re
import secrets
import sqlite3
import threading
import time
import traceback
import urllib.parse
from datetime import date, datetime
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import belajar, bot, config, db, kode_masuk, notif, orang, proyeksi, push, receivables, report, tg, teks_wa, wa, wachat  # wachat memasang pengolah pesan WhatsApp

log = logging.getLogger("finnfinn.web")
WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
BOOT = str(int(time.time()))
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' https://telegram.org https://cdn.tailwindcss.com https://cdn.jsdelivr.net "
        "'unsafe-inline' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; img-src 'self' data: blob: https://t.me https://*.telegram.org "
        "https://*.telegram-cdn.org; worker-src 'self' blob:; connect-src 'self' https://cdn.jsdelivr.net; "
        "frame-ancestors https://web.telegram.org https://*.telegram.org"),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
GUFINN_CSP = (
    "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net 'wasm-unsafe-eval'; "
    "style-src 'self' https://fonts.googleapis.com 'unsafe-inline'; font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data: blob:; worker-src 'self' blob:; connect-src 'self' https://cdn.jsdelivr.net; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
WEB_COOKIE = "__Host-gufinn"
WEB_SESSION_SECONDS = 7 * 86400

TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".webmanifest": "application/manifest+json",
    ".gz": "application/gzip",
}
BODY_MAX = 65536
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
TIME_RE = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
HOST_RE = re.compile(r"(localhost|127\.0\.0\.1)(:\d+)?")
TAHUN_PROYEKSI = (2000, 2100)  # hitungan bulan mundur dan maju di proyeksi.py meluap di dekat tahun 1 dan 9999
GALAT_SERVER = "Terjadi galat di server. Coba lagi sebentar."

_buckets = {}  # key → (tokens, last monotonic)
_windows = {}  # key → deque waktu permintaan (batas per jendela, misalnya 3 per 15 menit)
_lock = threading.Lock()
WA_LINK_REPLY = "Kalau nomor itu terdaftar, tautan dan kode masuk sudah dikirim lewat WhatsApp."
KODE_SALAH = "Kode salah atau sudah tidak berlaku. Minta kode baru lewat WhatsApp."  # salah, kedaluwarsa, terpakai: sama
# Batas tebakan kode yang salah per IP per 15 menit, pengaman semprot lintas nomor. Kode benar tidak memakan jatah.
# Batas tebakan per kode ada di kode_masuk.GAGAL_MAKS. Tidak ada batas global: batas itu ikut menghitung kode benar,
# jadi penyerang tanpa login bisa menutup jalur kode semua orang.
KODE_BATAS_IP = 30


def validate_init_data(init_data, bot_token):
    """Telegram Mini App initData HMAC check → the user dict, or None (bad hash, stale auth_date, no user)."""
    pairs = dict(urllib.parse.parse_qsl(init_data or "", keep_blank_values=True))
    given = pairs.pop("hash", None)
    if not given or "user" not in pairs:
        return None
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    try:
        if not hmac.compare_digest(hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest(), given):
            return None
        auth = int(pairs.get("auth_date", 0))
        if time.time() - auth > 86400 or auth - time.time() > 300:
            return None
        u = json.loads(pairs["user"])
    except (ValueError, TypeError, OverflowError):
        return None
    return u if isinstance(u, dict) and isinstance(u.get("id"), int) else None


def dev_bypass_allowed(peer, host):
    """DEV_NO_AUTH applies only to loopback/RFC1918 peers that addressed localhost or 127.0.0.1 (Traefik carries the FQDN)."""
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return (ip.is_loopback or ip.is_private) and HOST_RE.fullmatch(host.strip().lower()) is not None


def _allow(key, per_min):
    """Token bucket (per_min tokens, refilled over 60 s) → False when the bucket is empty."""
    now = time.monotonic()
    with _lock:
        if len(_buckets) > 10000:
            for k in [k for k, (_, last) in _buckets.items() if now - last > 60]:
                del _buckets[k]
        tokens, last = _buckets.get(key, (per_min, now))
        tokens = min(per_min, tokens + (now - last) * per_min / 60)
        _buckets[key] = (max(tokens - 1, 0), now)
        return tokens >= 1


def _window(key, limit, seconds):
    """Paling banyak `limit` permintaan per `seconds` detik untuk satu kunci → False kalau sudah penuh."""
    now = time.monotonic()
    with _lock:
        if len(_windows) > 10000:
            for k in [k for k, q in _windows.items() if not q or now - q[-1] > seconds]:
                del _windows[k]
        q = _windows.setdefault(key, collections.deque())
        while q and now - q[0] >= seconds:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True


def _window_kembalikan(key):
    """Kembalikan satu jatah _window (misalnya percobaan yang ternyata benar). Yang dibuang catatan terbaru; kalau itu
    milik permintaan serentak lain, jumlahnya tetap sama dan waktunya hanya bergeser sedikit."""
    with _lock:
        q = _windows.get(key)
        if q:
            q.pop()


def _tx_error(tx, leaves):
    """→ Indonesian message for the first invalid field of a full Tx dict, else None."""
    if tx.get("jenis") not in ("masuk", "keluar"):
        return "jenis harus masuk atau keluar"
    if type(tx.get("jumlah")) is not int or not 1 <= tx["jumlah"] <= 100_000_000_000:
        return "jumlah harus antara 1 dan 100.000.000.000"
    if not isinstance(tx.get("catatan", ""), str) or len(tx.get("catatan", "")) > 80:
        return "catatan maks 80 karakter"
    wallet = tx.get("dompet", "")
    if not isinstance(wallet, str) or len(wallet) > 40 or any(ord(c) < 32 for c in wallet):
        return "nama dompet maks 40 karakter"
    try:
        if not isinstance(tx.get("tanggal"), str) or not DATE_RE.fullmatch(tx["tanggal"]):
            raise ValueError
        date.fromisoformat(tx["tanggal"])
    except ValueError:
        return "tanggal harus YYYY-MM-DD"
    w = tx.get("waktu", "")
    if not isinstance(w, str) or (w and not TIME_RE.fullmatch(w)):
        return "waktu harus HH:MM"
    if (tx["jenis"], tx.get("kategori"), tx.get("subkategori")) not in leaves:
        return "kategori tidak dikenal"
    return None


def _cat_error(items):
    if not isinstance(items, list) or not items:
        return "kategori kosong"
    seen = set()
    for c in items:
        if not isinstance(c, dict) or c.get("jenis") not in ("masuk", "keluar"):
            return "jenis harus masuk atau keluar"
        if not all(isinstance(c.get(k), str) and c[k].strip() for k in ("kategori", "subkategori")):
            return "kategori dan subkategori wajib diisi"
        if "id" in c and type(c["id"]) is not int:
            return "id harus angka"
        if c.get("aktif", 1) not in (0, 1) or not isinstance(c.get("ikon", ""), str) or type(c.get("urutan", 0)) is not int:
            return "kategori tidak valid"
        key = (c["jenis"], c["kategori"], c["subkategori"])
        if key in seen:
            return "kategori ganda: " + " / ".join(key)
        seen.add(key)
    return None


class ServerWeb(ThreadingHTTPServer):
    request_queue_size = 64


class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def log_request(self, *_):
        pass

    def log_message(self, *_):
        pass  # galat bawaan http.server bisa mengutip baris permintaan, padahal /gufinn/masuk?t= memuat token

    def finish(self):
        super().finish()
        db.close()  # one thread per request: don't leave the connection to GC

    def _send(self, code, body, ctype, cache=None, *, cookie=None, gufinn=False):
        self._terjawab = True
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if cache:
            self.send_header("Cache-Control", cache)
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        for k, v in HEADERS.items():
            self.send_header(k, GUFINN_CSP if gufinn and k == "Content-Security-Policy" else v)
        if gufinn:
            self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location):
        self._terjawab = True
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        for k, v in HEADERS.items():
            self.send_header(k, v)
        self.end_headers()

    def _json(self, code, obj, *, cookie=None):
        self._send(code, json.dumps(obj).encode(), "application/json", "no-store", cookie=cookie)

    def _static(self, rel):
        path = os.path.normpath(os.path.join(WEB_DIR, urllib.parse.unquote(rel)))
        if not path.startswith(WEB_DIR + os.sep) or not os.path.isfile(path):
            return self._json(404, {"error": "tidak ditemukan"})
        ext = os.path.splitext(path)[1].lower()
        cache = "public,max-age=31536000,immutable" if ext == ".gz" else "no-cache"
        with open(path, "rb") as f:
            body = f.read()
        if rel in ("index.html", "gufinn.html"):
            body = body.replace(b"__V__", BOOT.encode())
        self._send(200, body, TYPES.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream", cache, gufinn=rel == "gufinn.html")

    def _healthz(self):
        try:
            db.connect().execute("SELECT 1")
        except Exception as e:
            log.error("healthz db: %s", e)
            return self._json(500, {"ok": False, "db": "error"})
        self._json(200, {"ok": True, "db": "ok", "last_tick": db.meta_get("last_tick"),
                         "ticker": "ok" if time.monotonic() - report.last_tick < 300 else "stale", "poll": bot.poll_status})

    def _avatar(self, user_id):
        """Proxy the user's real Telegram profile photo (never the bot token) so <img> can show it without initData headers."""
        try:
            file_id = tg.tg_user_photo(user_id)
            data = tg.tg_get_file(file_id, 512 * 1024) if file_id else None
        except Exception as e:
            log.warning("ambil foto profil gagal: %s", e)
            data = None
        if not data:
            return self._json(404, {"error": "tidak ada foto"})
        self._send(200, data, "image/jpeg", "private, max-age=3600")

    def _web_cookie_hash(self):
        try:
            item = SimpleCookie(self.headers.get("Cookie", "")).get(WEB_COOKIE)
        except CookieError:
            return None
        if not item or not config.GUFINN_ACCESS_HASH or not re.fullmatch(r"[A-Za-z0-9_-]{43}", item.value):
            return None
        return self._session_hash(item.value)

    @staticmethod
    def _session_hash(token):
        return hmac.new(config.GUFINN_ACCESS_HASH.encode(), token.encode(), hashlib.sha256).hexdigest()

    def _same_origin(self):
        return bool(config.GUFINN_ORIGIN) and self.headers.get_all("Origin", []) == [config.GUFINN_ORIGIN]

    def _web_session(self, path):
        if self.command != "POST":
            return self._json(404, {"error": "tidak ditemukan"})
        if not self._same_origin() or self.headers.get_content_type() != "application/json":
            return self._json(403, {"error": "Permintaan harus berasal dari Gufinn."})
        flags = "Path=/; Secure; HttpOnly; SameSite=Strict"
        if path == "/api/web/logout":
            token_hash = self._web_cookie_hash()
            if token_hash:
                db.delete_web_session(token_hash)
            return self._json(200, {"ok": True}, cookie=f"{WEB_COOKIE}=; Max-Age=0; {flags}")
        if not re.fullmatch(r"[0-9a-f]{64}", config.GUFINN_ACCESS_HASH):
            return self._json(503, {"error": "Akses web belum disiapkan."})
        ip = (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[-1].strip()
        if not _allow(("web-login", ip), 8):
            return self._json(429, {"error": "Terlalu banyak percobaan. Coba lagi sebentar."})
        body = self._body()
        if body is None:
            return
        key = body.get("key") if isinstance(body, dict) else None
        if not isinstance(key, str) or len(key) > 128 or not hmac.compare_digest(
            hashlib.sha256(key.encode()).hexdigest(), config.GUFINN_ACCESS_HASH
        ):
            return self._json(401, {"error": "Kunci akses salah."})
        self._json(200, {"ok": True}, cookie=self._start_session(db.PEMILIK))  # kunci akses lama hanya untuk pemilik

    def _client_ip(self):
        return (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[-1].strip()

    def _start_session(self, user_id):
        token = secrets.token_urlsafe(32)
        db.save_web_session(self._session_hash(token), int(time.time()) + WEB_SESSION_SECONDS, user_id)
        return f"{WEB_COOKIE}={token}; Max-Age={WEB_SESSION_SECONDS}; Path=/; Secure; HttpOnly; SameSite=Strict"

    def _wa_login(self, path):
        """Masuk lewat WhatsApp. wa-link selalu menjawab sama apa pun nomornya; hanya nomor orang aktif yang dikirimi.
        wa-login memakai token sekali (dari tombol di halaman tautan, bukan dari GET tautannya). wa-kode memakai nomor dan kode
        8 angka dari pesan yang sama, untuk aplikasi Layar Utama iPhone yang tidak berbagi cookie dengan Safari."""
        if self.command != "POST":
            return self._json(404, {"error": "tidak ditemukan"})
        if not self._same_origin() or self.headers.get_content_type() != "application/json":
            return self._json(403, {"error": "Permintaan harus berasal dari Gufinn."})
        if not re.fullmatch(r"[0-9a-f]{64}", config.GUFINN_ACCESS_HASH):
            return self._json(503, {"error": "Akses web belum disiapkan."})
        ip = self._client_ip()
        if path == "/api/web/wa-link":
            if not wa.active():
                return self._json(503, {"error": "Masuk lewat WhatsApp belum tersedia. Pakai kunci akses."})
            if not _window(("wa-link-ip", ip), 3, 900):
                return self._json(429, {"error": "Terlalu banyak permintaan. Coba lagi dalam 15 menit."})
            body = self._body()
            if body is None:
                return
            raw = body.get("nomor") if isinstance(body, dict) else None
            nomor = config.nomor_wa(raw) if isinstance(raw, str) and len(raw) <= 40 else ""
            if not nomor:
                return self._json(400, {"error": "Tulis nomor WhatsApp yang benar, misalnya 0812 3456 7890."})
            if not _window(("wa-link-no", nomor), 3, 900):
                return self._json(429, {"error": "Terlalu banyak permintaan. Coba lagi dalam 15 menit."})
            if orang.uid_nomor(nomor) is not None:  # thread terpisah menjaga waktu jawaban tetap seragam
                wa.enqueue_job(lambda: wachat.kirim_tautan_masuk(nomor), "tautan masuk web")
            log.info("permintaan tautan masuk lewat WhatsApp")
            return self._json(200, {"ok": True, "pesan": WA_LINK_REPLY})
        if path == "/api/web/wa-kode":
            # Jatah IP dipesan sebelum kode diperiksa (permintaan serentak tidak bisa melewati batas), lalu dikembalikan
            # kalau kodenya benar. Jadi hanya percobaan gagal yang menghabiskan jatah. Kode benar dari IP yang jatahnya
            # sudah habis tetap ditolak: kalau diperiksa juga, batas ini tidak lagi menahan tebakan sama sekali.
            if not _window(("wa-kode-ip", ip), KODE_BATAS_IP, 900):
                return self._json(429, {"error": "Terlalu banyak percobaan kode. Coba lagi dalam 15 menit."})
            body = self._body()
            if body is None:
                return
            raw = body.get("nomor") if isinstance(body, dict) else None
            nomor = config.nomor_wa(raw) if isinstance(raw, str) and len(raw) <= 40 else ""
            if not nomor:
                return self._json(400, {"error": "Tulis nomor WhatsApp yang menerima kode, misalnya 0812 3456 7890."})
            # Nomor tak terdaftar atau nonaktif tetap diperiksa lewat jalan yang sama dan mendapat jawaban yang sama.
            user_id = kode_masuk.pakai(orang.uid_nomor(nomor), body.get("kode"))
            if user_id is None:
                return self._json(401, {"error": KODE_SALAH})
            _window_kembalikan(("wa-kode-ip", ip))
            log.info("masuk web lewat kode WhatsApp")
            return self._json(200, {"ok": True}, cookie=self._start_session(user_id))
        if not _window(("wa-login-ip", ip), 10, 900):
            return self._json(429, {"error": "Terlalu banyak percobaan. Coba lagi dalam 15 menit."})
        body = self._body()
        if body is None:
            return
        token = body.get("t") if isinstance(body, dict) else None
        user_id = db.use_wa_login(hashlib.sha256(token.encode()).hexdigest()) \
            if isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", token) else None
        if user_id is None:
            return self._json(401, {"error": "Tautan masuk sudah dipakai atau kedaluwarsa. Minta tautan baru."})
        log.info("masuk web lewat tautan WhatsApp")
        return self._json(200, {"ok": True}, cookie=self._start_session(user_id))

    def _user(self):
        """Pengguna yang sudah masuk → dict dengan uid (id pengguna data, None untuk tamu Telegram), atau None sesudah
        jawaban 401/429 dikirim. Pengguna data langsung ditetapkan sebagai pengguna aktif db untuk permintaan ini."""
        auth = self.headers.get("Authorization", "")
        if auth.startswith("tma ") and auth[4:].strip():
            # Tanpa cek ini, BOT_TOKEN kosong membuat tanda tangan initData bisa dipalsukan.
            u = validate_init_data(auth[4:].strip(), config.BOT_TOKEN) if config.TELEGRAM_ENABLED and config.BOT_TOKEN else None
            if u is not None:
                u["uid"] = db.PEMILIK if u["id"] in config.OWNER_IDS else None
        elif not auth and (token_hash := self._web_cookie_hash()) and (user_id := db.web_session_user(token_hash)):
            if self.command not in ("GET", "HEAD") and not self._same_origin():
                self._json(403, {"error": "Permintaan harus berasal dari Gufinn."})
                return None
            pemilik = user_id == db.PEMILIK
            u = {"id": (config.FIRST_OWNER or 0) if pemilik else -user_id, "first_name": orang.nama(user_id),
                 "uid": user_id, "web": True, "peran": "pemilik" if pemilik else "anggota"}
        elif config.DEV_NO_AUTH and dev_bypass_allowed(self.client_address[0], self.headers.get("Host", "")):
            u = {"id": config.FIRST_OWNER or 0, "first_name": "Dev"}
            u["uid"] = db.PEMILIK if u["id"] in config.OWNER_IDS else None
        else:
            u = None
        if u is None:
            ip = (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[-1].strip()  # last hop: the one the proxy appended
            if _allow(("ip", ip), 20):
                self._json(401, {"error": "initData tidak valid"})
            else:
                self._json(429, {"error": "terlalu banyak permintaan"})
            return None
        if not _allow(("uid", u["uid"] or u["id"]), 120):
            self._json(429, {"error": "terlalu banyak permintaan"})
            return None
        db.pakai(u["uid"])
        return u

    def _body(self):
        """Parsed JSON body ({} when empty or null), or None after a 413/400 response was sent."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0 or n > BODY_MAX:
            self._json(413, {"error": "terlalu besar"})
            return None
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            self._json(400, {"error": "JSON tidak valid"})
            return None
        return {} if body is None else body

    def _wa_webhook(self):
        """Webhook WAHA: cek HMAC sha512, simpan ke kotak masuk, lalu jawab."""
        if self.command != "POST" or not wa.configured():
            return self._json(404, {"error": "tidak ditemukan"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0 or n > wa.BODY_MAX:
            return self._json(413, {"error": "terlalu besar"})
        raw = self.rfile.read(n)
        algoritma = self.headers.get("X-Webhook-Hmac-Algorithm", "sha512")
        tanda = self.headers.get_all("X-Webhook-Hmac", [])
        if algoritma.lower() != "sha512" or len(tanda) != 1 or not wa.verify(raw, tanda[0]):
            return self._json(401, {"error": "tanda tangan salah"})
        try:
            ev = json.loads(raw)
        except ValueError:
            return self._json(400, {"error": "JSON tidak valid"})
        if not isinstance(ev, dict):
            return self._json(400, {"error": "JSON tidak valid"})
        if not wa.enqueue_event(ev):
            return self._json(503, {"error": "kotak masuk tidak tersedia"})
        return self._json(200, {"ok": True})

    def _api(self, method, path, query):
        if path == "/api/wa/webhook":
            return self._wa_webhook()
        if path in ("/api/web/login", "/api/web/logout"):
            return self._web_session(path)
        if path in ("/api/web/wa-link", "/api/web/wa-login", "/api/web/wa-kode"):
            return self._wa_login(path)
        u = self._user()
        if u is None:
            return
        owner = u["uid"] is not None  # punya data sendiri: pemilik atau anggota
        if path == "/api/me" and method == "GET":
            me = {"mode": "owner" if owner else "guest", "nama": u.get("first_name", ""), "tg_id": u["id"]}
            return self._json(200, {**me, "peran": u["peran"]} if u.get("web") else me)
        if path == "/api/remind" and method == "POST":
            body = self._body()
            if body is None:
                return
            on = isinstance(body, dict) and body.get("on") is True
            if owner or not on:
                if not owner:
                    db.guest_set_remind(u["id"], False)
                return self._json(200, {"ok": True})
            return self._json(200, {"ok": True} if db.guest_set_remind(u["id"], True) else {"ok": False, "reason": "start"})
        if path == "/api/avatar" and method == "GET":
            return self._json(404, {"error": "tidak ada foto"}) if u.get("web") else self._avatar(u["id"])
        if not owner:
            return self._json(403, {"error": "khusus owner"})
        if path in ("/api/drafts", "/api/wa", "/api/orang", "/api/notifikasi") or \
                path.startswith(("/api/drafts/", "/api/wa/", "/api/orang/")):
            if not u.get("web"):
                return self._json(403, {"error": "Masuk lewat Gufinn untuk melanjutkan."})
            if path == "/api/drafts" or path.startswith("/api/drafts/"):
                return self._draft_api(method, path)
            if path == "/api/notifikasi":
                return self._notif_api(method)
            if path == "/api/orang" or path.startswith("/api/orang/"):
                return self._orang_api(u, method, path)
            return self._wa_panel_api(u, method, path)
        if path.startswith("/api/push/"):
            if not u.get("web") and not config.DEV_NO_AUTH:
                return self._json(403, {"error": "Masuk lewat Gufinn untuk mengatur notifikasi."})
            return self._push_api(method, path)

        if path == "/api/receivables" and method == "GET":
            return self._json(200, receivables.list_all())
        if path == "/api/receivables" and method == "POST":
            return self._receivable_write()
        if method == "POST" and (match := re.fullmatch(r"/api/receivables/([0-9]{1,18})/payments", path)):
            return self._receivable_write(int(match[1]))

        if path == "/api/proyeksi" and method == "GET":
            hari = query.get("hari", [""])[0] or datetime.now(config.WIB).date().isoformat()
            try:
                if not DATE_RE.fullmatch(hari):
                    raise ValueError
                hari = date.fromisoformat(hari)
            except ValueError:
                return self._json(400, {"error": "hari harus tanggal YYYY-MM-DD, misalnya 2026-12-17"})
            if not TAHUN_PROYEKSI[0] <= hari.year <= TAHUN_PROYEKSI[1]:
                return self._json(400, {"error": "hari harus antara tahun %d dan %d" % TAHUN_PROYEKSI})
            return self._json(200, proyeksi.ringkasan(hari))
        if path == "/api/wallets" and method == "GET":
            return self._json(200, db.wallet_totals(datetime.now(config.WIB).date().isoformat()))
        if path == "/api/trash" and method == "GET":
            return self._json(200, db.list_trash())
        if method == "POST" and (restore := re.fullmatch(r"/api/trash/([0-9]{1,19})/restore", path)):
            tx_id = int(restore[1])
            if tx_id <= 2**63 - 1 and db.restore_tx(tx_id):
                return self._json(200, {"ok": True})
            return self._json(404, {"error": "Catatan tidak tersedia."})
        if path == "/api/tx" and method == "GET":
            frm, to = query.get("from", [""])[0], query.get("to", [""])[0]
            try:
                if not (DATE_RE.fullmatch(frm) and DATE_RE.fullmatch(to)):
                    raise ValueError  # fromisoformat juga menerima 20260917 dan 2026-W38-1
                span = (date.fromisoformat(to) - date.fromisoformat(frm)).days
            except ValueError:
                return self._json(400, {"error": "from/to harus YYYY-MM-DD"})
            if not 0 <= span <= 400:
                return self._json(400, {"error": "rentang maks 400 hari"})
            return self._json(200, db.list_tx(frm, to))
        if path == "/api/tx" and method == "POST":
            body = self._body()
            if body is None:
                return
            if not isinstance(body, dict):
                return self._json(400, {"error": "JSON tidak valid"})
            leaves = {(c["jenis"], c["kategori"], c["subkategori"]) for c in db.categories()}
            err = _tx_error(body, leaves)
            if err:
                return self._json(400, {"error": err})
            body["dompet"] = body.get("dompet", "").strip()
            body["sumber"] = "struk" if body.get("sumber") == "struk" else "app"
            body["asal"] = ""
            saved = db.add_tx(body)
            if u.get("web"):
                self._tx_notif(saved)
            return self._json(201, saved)
        if path.startswith("/api/tx/") and method in ("PUT", "DELETE"):
            try:
                tx_id = int(path[8:])
            except ValueError:
                return self._json(404, {"error": "tidak ditemukan"})
            if method == "DELETE":
                return self._json(200, {"ok": True}) if db.delete_tx(tx_id) else self._json(404, {"error": "tidak ditemukan"})
            body = self._body()
            if body is None:
                return
            cur = db.get_tx(tx_id)
            if cur is None:
                return self._json(404, {"error": "tidak ditemukan"})
            if not isinstance(body, dict):
                return self._json(400, {"error": "JSON tidak valid"})
            patch = {k: body[k] for k in db.TX_COLS if k in body and k != "sumber"}
            leaves = {(c["jenis"], c["kategori"], c["subkategori"]) for c in db.categories()}
            err = _tx_error({**cur, **patch}, leaves)
            if err:
                return self._json(400, {"error": err})
            if "dompet" in patch:
                patch["dompet"] = patch["dompet"].strip()
            updated = db.update_tx(tx_id, patch)
            return self._json(200, updated) if updated else self._json(404, {"error": "tidak ditemukan"})
        if path == "/api/categories" and method == "GET":
            return self._json(200, db.categories())
        if path == "/api/categories" and method == "PUT":
            body = self._body()
            if body is None:
                return
            err = _cat_error(body)
            if err:
                return self._json(400, {"error": err})
            try:
                db.save_categories(body)
            except sqlite3.IntegrityError:
                return self._json(400, {"error": "kategori ganda"})
            return self._json(200, db.categories())
        self._json(404, {"error": "tidak ditemukan"})

    def _draft_api(self, method, path):
        if method == "GET" and path == "/api/drafts":
            fields = db.DRAFT_COLS + ("id", "asal", "dikirim_at")
            return self._json(200, [{k: d[k] for k in fields} for d in db.list_drafts()])
        missing = {"error": "Draf sudah tidak tersedia."}
        if method == "DELETE" and (match := re.fullmatch(r"/api/drafts/([0-9]{1,18})", path)):
            if db.delete_draft(int(match[1])):
                return self._json(200, {"ok": True})
            return self._json(404, missing)
        match = re.fullmatch(r"/api/drafts/([0-9]{1,18})/simpan", path)
        if method != "POST" or not match:
            return self._json(404, {"error": "tidak ditemukan"})
        body = self._body()
        if body is None:
            return
        if not isinstance(body, dict) or any(not isinstance(body.get(k), str) for k in ("kategori", "subkategori")):
            return self._json(400, {"error": "Pilih kategori yang valid."})
        leaves = {(c["jenis"], c["kategori"], c["subkategori"]) for c in db.categories()}
        if err := _tx_error(body, leaves):
            return self._json(400, {"error": err})
        draft_id = int(match[1])
        draft = db.get_draft(draft_id)
        if not draft:
            return self._json(404, missing)
        tx = {k: body[k] for k in db.TX_COLS if k in body and k != "sumber"}
        tx.update(dompet=tx.get("dompet", "").strip(), asal=draft["asal"],
                  sumber="struk" if draft["sumber"] == "struk" else "teks")
        diubah = db.ubahan(draft_id)
        saved = db.commit_draft(draft_id, tx)
        if not saved:
            return self._json(404, missing)
        belajar.dari_simpan(draft, tx, diubah)
        self._tx_notif(saved)
        return self._json(201, saved)

    def _notif_api(self, method):
        if method == "GET":
            return self._json(200, notif.pengaturan())
        if method != "POST":
            return self._json(404, {"error": "tidak ditemukan"})
        body = self._body()
        if body is None:
            return
        jenis, saluran = (body.get("jenis"), body.get("saluran")) if isinstance(body, dict) else (None, None)
        if not notif.ada(jenis, saluran) or type(body.get("nyala")) is not bool:
            return self._json(400, {"error": "Pilih jenis dan saluran notifikasi yang benar."})
        notif.set_nyala(jenis, saluran, body["nyala"])
        return self._json(200, notif.pengaturan())

    def _orang_api(self, u, method, path):
        if u["uid"] != db.PEMILIK:
            return self._json(403, {"error": "Khusus pemilik."})
        if method == "GET" and path == "/api/orang":
            return self._json(200, orang.daftar())
        if method != "POST":
            return self._json(404, {"error": "tidak ditemukan"})
        body = self._body()
        if body is None:
            return
        if not isinstance(body, dict):
            return self._json(400, {"error": "JSON tidak valid"})
        try:
            if path == "/api/orang":
                if not isinstance(body.get("nomor"), str) or not isinstance(body.get("nama"), str) or len(body["nomor"]) > 40:
                    return self._json(400, {"error": "Isi nomor dan nama."})
                baru = orang.undang(body["nomor"], body["nama"])
                wa.enqueue_job(lambda: wachat.kirim_sambutan(baru["id"]), "sambutan anggota")
                return self._json(201, next(o for o in orang.daftar() if o["id"] == baru["id"]))
            match = re.fullmatch(r"/api/orang/([0-9]{1,9})", path)
            if not match or type(body.get("aktif")) is not bool:
                return self._json(400 if match else 404, {"error": "Pilih aktif atau nonaktif."})
            orang.set_aktif(int(match[1]), body["aktif"])
            return self._json(200, next(o for o in orang.daftar() if o["id"] == int(match[1])))
        except orang.Ditolak as e:
            # petunjuk perintah WhatsApp diganti padanannya di panel web
            pesan = re.sub(r" Balas \*aktifkan [^*]+\*\.", " Tekan Aktifkan di daftar.", str(e))
            return self._json(409, {"error": re.sub(r" Contoh: \*undang [^*]+\*", "", pesan).replace("*", "")})

    def _wa_panel_api(self, u, method, path):
        if method == "GET" and path == "/api/wa":
            return self._json(200, {**wa.panel(), "peran": u["peran"]} if u["uid"] != db.PEMILIK else wa.panel())
        if method != "POST" or path not in ("/api/wa/pengaturan", "/api/wa/uji"):
            return self._json(404, {"error": "tidak ditemukan"})
        if not wa.configured():
            return self._json(503, {"error": "WhatsApp belum dikonfigurasi."})
        body = self._body()
        if body is None:
            return
        if path == "/api/wa/uji":
            if not wa.active():
                return self._json(409, {"error": "Sambungkan WhatsApp untuk mengirim pesan uji."})
            if not _allow("uji-wa", 4):
                return self._json(429, {"error": "Coba kirim pesan uji lagi sebentar."})
            try:
                uji = teks_wa.pesan_uji(wa.pengaturan("laporan_harian"), wa.pengaturan("pengingat_tagihan"))
                tujuan = orang.nomor_pengguna(db.uid())
                if not tujuan:
                    raise wa.WaNonaktif("tidak ada nomor")
                db.setelan_set("wa_pilih", "")
                wa.send_text(tujuan[0], uji, wajib=True)
                return self._json(200, {"ok": True})
            except wa.WaNonaktif:
                return self._json(409, {"error": "Sambungkan WhatsApp untuk mengirim pesan uji."})
            except wa.WahaError as e:
                log.warning("pesan uji WhatsApp gagal: %s", type(e).__name__)
            return self._json(502, {"error": "Pesan uji belum terkirim."})
        if not isinstance(body, dict) or len(body) != 1:
            return self._json(400, {"error": "Pilih satu pengaturan WhatsApp."})
        key, value = next(iter(body.items()))
        if key not in (*wa.PENGATURAN, "aktif") or type(value) is not bool:
            return self._json(400, {"error": "Pengaturan WhatsApp tidak valid."})
        if key == "aktif":  # jeda WhatsApp berlaku untuk semua orang
            if u["uid"] != db.PEMILIK:
                return self._json(403, {"error": "Hanya pemilik yang bisa menjeda WhatsApp."})
            db.meta_set("wa_putus", "0" if value else "1")
        else:
            db.setelan_set(key, "1" if value else "0")
        return self._json(200, {"ok": True})

    @staticmethod
    def _tx_notif(tx):
        """Transaksi dicatat lewat web: satu kejadian notifikasi (pemasukan ke WhatsApp dan push, pengeluaran ke push)."""
        try:
            notif.catat("pemasukan" if tx["jenis"] == "masuk" else "pengeluaran", f"tx:{tx['id']}",
                        {"tx": tx["id"], "asal": "web"}, sekali=True)
        except sqlite3.Error:
            log.exception("Kejadian notifikasi transaksi gagal dicatat")

    def _receivable_write(self, row_id=None):
        body = self._body()
        if body is None:
            return
        if not receivables.valid_request(body):
            return self._json(400, {"error": "Nominal piutang atau pembayaran tidak valid."})
        code, result = receivables.add(body) if row_id is None else receivables.pay(row_id, body)
        return self._json(code, result)

    def _push_api(self, method, path):
        if path == "/api/push/key" and method == "GET":
            return self._json(200, {"key": config.GUFINN_PUSH_PUBLIC_KEY if push.enabled() else ""})
        if path not in ("/api/push/device", "/api/push/test") or method not in ("POST", "DELETE"):
            return self._json(404, {"error": "tidak ditemukan"})
        if not push.enabled():
            return self._json(503, {"error": "Notifikasi belum tersedia."})
        body = self._body()
        if body is None:
            return
        endpoint = body.get("endpoint") if isinstance(body, dict) else None
        if not push.valid_endpoint(endpoint):
            return self._json(400, {"error": "Alamat notifikasi tidak didukung."})
        con = db.connect()
        if path == "/api/push/device" and method == "DELETE":
            push.remove(endpoint, db.uid())
            return self._json(200, {"ok": True})
        if path == "/api/push/test" and method == "POST":
            if not _allow(("test-push", db.uid()), 4):
                return self._json(429, {"error": "Coba notifikasi uji lagi sebentar."})
            device = con.execute("SELECT * FROM push_devices WHERE endpoint=? AND user_id=?", (endpoint, db.uid())).fetchone()
            if device is None:
                return self._json(404, {"error": "Aktifkan notifikasi di perangkat ini dulu."})
            ok, alasan = push.kirim(device, "test")
            return self._json(200, {"ok": True}) if ok else self._json(502, {"error": alasan or "Notifikasi uji belum terkirim."})
        if method != "POST":
            return self._json(404, {"error": "tidak ditemukan"})
        data = push.subscription(body)
        if not data:
            return self._json(400, {"error": "Kunci perangkat tidak valid."})
        if con.execute("SELECT COUNT(*) FROM push_devices WHERE endpoint<>? AND user_id=?",
                       (endpoint, db.uid())).fetchone()[0] >= push.PERANGKAT_MAKS:
            return self._json(409, {"error": "Batas perangkat notifikasi tercapai."})
        # Satu peramban hanya milik orang yang terakhir mendaftarkannya (misalnya ganti akun di HP yang sama).
        con.execute(
            "INSERT INTO push_devices(endpoint,p256dh,auth,user_id) VALUES (?,?,?,?) "
            "ON CONFLICT(endpoint) DO UPDATE SET p256dh=excluded.p256dh,auth=excluded.auth,user_id=excluded.user_id",
            (*data, db.uid()),
        )
        return self._json(200, {"ok": True})

    def _dispatch(self):
        """Setiap permintaan mendapat jawaban: galat yang lolos dari pengolah dijawab 500, bukan koneksi putus."""
        self._terjawab = False
        try:
            self._route()
        except Exception as e:
            if isinstance(e, ConnectionError):  # klien sudah pergi
                return
            # Tanpa pesan galat dan tanpa query: isinya bisa memuat token atau kode dari permintaan.
            log.error("galat tak tertangkap %s %s: %s\n%s", self.command, urllib.parse.urlsplit(self.path).path,
                      type(e).__name__, "".join(traceback.format_tb(e.__traceback__)))
            self.close_connection = True
            if not self._terjawab:
                try:
                    self._json(500, {"error": GALAT_SERVER})
                except OSError:
                    pass

    def _route(self):
        db.pakai(None)  # pengguna hanya ditetapkan sesudah autentikasi, tidak pernah diwarisi
        parts = urllib.parse.urlsplit(self.path)
        path = parts.path
        if path.startswith("/api/"):
            self._api(self.command, path, urllib.parse.parse_qs(parts.query))
        elif self.command != "GET":
            self._json(404, {"error": "tidak ditemukan"})
        elif path == "/healthz":
            self._healthz()
        elif path == "/":
            if config.TELEGRAM_ENABLED:
                self._static("index.html")
            else:
                self._redirect("/gufinn")
        elif path in ("/gufinn-test", "/gufinn-test/"):
            if time.time() >= config.GUFINN_TEST_UNTIL:
                return self._json(404, {"error": "Akses testing telah ditutup."})
            self._static("gufinn.html")
        elif path in ("/gufinn", "/gufinn/", "/gufinn/masuk"):  # /gufinn/masuk?t= tidak memakai token saat dibuka
            self._static("gufinn.html")
        elif path == "/gufinn-sw.js":
            self._static("gufinn-sw.js")
        elif path.startswith("/static/"):
            self._static(path[8:])
        else:
            self._json(404, {"error": "tidak ditemukan"})

    do_GET = do_POST = do_PUT = do_DELETE = _dispatch


def serve(stop):
    """Blocking HTTP server on config.PORT until stop is set."""
    srv = ServerWeb(("0.0.0.0", config.PORT), Handler)
    srv.daemon_threads = True
    threading.Thread(target=lambda: (stop.wait(), srv.shutdown()), daemon=True).start()
    log.info("http on :%d", config.PORT)
    srv.serve_forever()
