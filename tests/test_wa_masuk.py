"""Butir 5: masuk ke web lewat tautan WhatsApp (token sekali pakai, batas laju, Origin, log)."""
import concurrent.futures
import contextlib
import hashlib
import io
import logging
import re
import socket
import time
from pathlib import Path
from unittest import mock

from finnfinn import config, db, wa, web

from .wa_bantu import KUNCI, LAIN, ORIGIN, OWNER, WaBase, event

TAUTAN = re.compile(re.escape(ORIGIN) + r"/gufinn/masuk\?t=([A-Za-z0-9_-]{43})(?=\s|$)")
NOMOR = "0" + OWNER[2:]


class Penampung(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.baris = []

    def emit(self, record):
        self.baris.append(self.format(record))


class MasukWaTest(WaBase):
    def post(self, path, body, ip=None, origin=ORIGIN, **headers):
        if origin is not None:
            headers["Origin"] = origin
        if ip:
            headers["X-Forwarded-For"] = ip
        out = self.http("POST", path, body=body, headers=headers)
        wa.wait_idle()
        return out

    def minta(self, nomor=NOMOR, **kw):
        return self.post("/api/web/wa-link", {"nomor": nomor}, **kw)

    def masuk(self, token, **kw):
        return self.post("/api/web/wa-login", {"t": token}, **kw)

    def token(self):
        return TAUTAN.search(self.waha.texts()[-1]).group(1)

    def baris_token(self):
        return [dict(r) for r in db.connect().execute("SELECT * FROM wa_login_tokens")]

    def test_tautan_ke_pemilik_dan_hanya_hash_yang_disimpan(self):
        status, body, _ = self.minta()
        self.assertEqual((status, body), (200, {"ok": True, "pesan": web.WA_LINK_REPLY}))
        self.assertEqual([m["chatId"] for m in self.waha.sent], [OWNER + "@c.us"])
        teks = self.waha.texts()[0]
        self.assertIn("Berlaku 10 menit, sekali pakai.", teks)
        self.assertIn("abaikan", teks)
        self.assertFalse(self.waha.sent[0]["linkPreview"])
        token = self.token()
        (baris,) = self.baris_token()
        self.assertEqual(baris["token_hash"], hashlib.sha256(token.encode()).hexdigest())
        self.assertNotIn(token, repr(baris))
        self.assertAlmostEqual(baris["expires_at"], time.time() + 600, delta=5)

    def test_bentuk_nomor_apa_pun(self):
        for i, nomor in enumerate(("+62 812-3456-7890", "6281234567890", "812 3456 7890")):
            self.assertEqual(self.minta(nomor, ip=f"10.0.0.{i}")[0], 200)
        self.assertEqual(len(self.waha.sent), 3)

    def test_nomor_tak_terdaftar_jawabannya_sama(self):
        terdaftar = self.minta(ip="10.0.0.1")
        lain = self.minta(LAIN, ip="10.0.0.2")
        self.assertEqual(terdaftar[:2], lain[:2])
        self.assertEqual(len(self.waha.sent), 1)
        self.assertEqual(len(self.baris_token()), 1)

    def test_batas_tiga_per_ip(self):
        for i in range(3):
            self.assertEqual(self.minta(f"62811000000{i}", ip="10.0.0.1")[0], 200)
        self.assertEqual(self.minta(ip="10.0.0.1")[0], 429)
        self.assertEqual(self.waha.sent, [])
        self.assertEqual(self.minta(ip="10.0.0.2")[0], 200)

    def test_batas_tiga_per_nomor_sama_untuk_yang_tak_terdaftar(self):
        for nomor in (NOMOR, LAIN):
            web._windows.clear()
            hasil = [self.minta(nomor, ip=f"10.0.1.{i}")[0] for i in range(4)]
            self.assertEqual(hasil, [200, 200, 200, 429])
        self.assertEqual(len(self.waha.sent), 3)

    def test_jendela_batas_lepas_sesudah_15_menit(self):
        with mock.patch.object(web, "time") as jam:
            jam.monotonic.return_value = 1000.0
            self.assertEqual([web._window("k", 3, 900) for _ in range(4)], [True, True, True, False])
            jam.monotonic.return_value = 1899.0
            self.assertFalse(web._window("k", 3, 900))
            jam.monotonic.return_value = 1900.0
            self.assertTrue(web._window("k", 3, 900))

    def test_origin_dan_jenis_isi(self):
        for origin in (None, "https://jahat.example", ORIGIN + ".jahat.example", "null"):
            self.assertEqual(self.minta(origin=origin)[0], 403)
        self.assertEqual(self.waha.sent, [])
        self.assertEqual(self.minta()[0], 200)
        token = self.token()
        self.assertEqual(self.masuk(token, origin="https://jahat.example")[0], 403)
        self.assertEqual(self.masuk(token, origin=None)[0], 403)
        self.assertEqual(self.masuk(token, **{"Content-Type": "text/plain"})[0], 403)
        self.assertEqual(self.masuk(token)[0], 200)  # penolakan di atas tidak memakai token

    def test_masuk_sekali_saja_dan_sesinya_berlaku(self):
        self.minta()
        token = self.token()
        status, body, headers = self.masuk(token)
        self.assertEqual((status, body), (200, {"ok": True}))
        cookie = headers["Set-Cookie"]
        for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(flag, cookie)
        self.assertNotIn(token, cookie)
        status, me, _ = self.http("GET", "/api/me", headers={"Cookie": cookie.split(";")[0]})
        self.assertEqual((status, me["mode"]), (200, "owner"))
        status, body, headers = self.masuk(token)
        self.assertEqual(status, 401)
        self.assertIsNone(headers["Set-Cookie"])

    def test_dua_puluh_serentak_hanya_satu_yang_masuk(self):
        self.minta()
        token = self.token()
        with concurrent.futures.ThreadPoolExecutor(20) as pool:
            hasil = list(pool.map(lambda i: self.http(
                "POST", "/api/web/wa-login", body={"t": token},
                headers={"Origin": ORIGIN, "X-Forwarded-For": f"10.0.2.{i}"})[0], range(20)))
        self.assertEqual(sorted(hasil), [200] + [401] * 19)

    def test_kedaluwarsa(self):
        self.minta()
        token = self.token()
        db.connect().execute("UPDATE wa_login_tokens SET expires_at=?", (int(time.time()),))
        status, _, headers = self.masuk(token)
        self.assertEqual(status, 401)
        self.assertIsNone(headers["Set-Cookie"])

    def test_get_tautan_tidak_memakai_token(self):
        self.minta()
        token = self.token()
        for _ in range(3):
            status, halaman, headers = self.http("GET", f"/gufinn/masuk?t={token}")
            self.assertEqual(status, 200)
            self.assertIn(b"Masuk ke Gufinn", halaman)
            self.assertIsNone(headers["Set-Cookie"])
            self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.http("HEAD", f"/gufinn/masuk?t={token}")
        self.assertEqual(self.http("GET", f"/api/web/wa-login?t={token}")[0], 404)
        self.assertIsNone(self.baris_token()[0]["used_at"])
        self.assertEqual(self.masuk(token)[0], 200)

    def test_token_ngawur_dan_batas_percobaan(self):
        for t in ("", "a" * 43, "../x", 12, None):
            self.assertEqual(self.masuk(t)[0], 401)
        for _ in range(5):
            self.masuk("b" * 43)
        self.assertEqual(self.masuk("c" * 43)[0], 429)

    def test_log_waha_tiruan_tanpa_tautan(self):
        lokasi = Path(self.tmp.name) / "kirim.jsonl"
        self.waha.log_path = lokasi
        self.minta()
        catatan = lokasi.read_text()
        self.assertIn("sendText", catatan)
        self.assertNotIn(self.token(), catatan)
        self.assertNotIn(OWNER, catatan)

    def test_batas_nomor_mencakup_semua_format(self):
        for i, nomor in enumerate((NOMOR, "+" + OWNER, OWNER)):
            self.assertEqual(self.minta(nomor, ip=f"10.0.3.{i}")[0], 200)
        self.assertEqual(self.minta(NOMOR, ip="10.0.3.4")[0], 429)
        self.assertEqual(len(self.waha.sent), 3)

    def test_token_tidak_masuk_log(self):
        tampung = Penampung()
        logging.root.addHandler(tampung)
        level = logging.root.level
        logging.root.setLevel(logging.DEBUG)
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(err):
                self.minta()
                token = self.token()
                self.http("GET", f"/gufinn/masuk?t={token}")
                self.http("HEAD", f"/gufinn/masuk?t={token}")
                with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:  # baris permintaan rusak
                    s.sendall(f"GET /gufinn/masuk?t={token} HTTP/1.1 lebih\r\n\r\n".encode())
                    while s.recv(4096):
                        pass
                self.masuk(token)
                self.masuk(token)
                gagal = "Z" * 43
                config.WAHA_API_KEY = "salah"  # pengiriman gagal: galatnya juga tidak boleh membawa token
                with mock.patch("finnfinn.wachat.secrets.token_urlsafe", return_value=gagal):
                    self.minta(ip="10.0.0.9")
        finally:
            config.WAHA_API_KEY = KUNCI
            logging.root.removeHandler(tampung)
            logging.root.setLevel(level)
        semua = "\n".join(tampung.baris) + err.getvalue()
        self.assertIn("tautan masuk web gagal", semua)
        self.assertNotIn(token, semua)
        self.assertNotIn(gagal, semua)

    def test_perintah_chat_masuk_web(self):
        self.post_event(event("L1", "masuk web"))
        self.assertEqual(self.masuk(self.token())[0], 200)

    def test_perintah_chat_dari_orang_lain_diabaikan(self):
        self.post_event(event("L2", "masuk web", frm=LAIN + "@c.us"))
        self.assertEqual(self.waha.sent, [])
        self.assertEqual(self.baris_token(), [])

    def test_tanpa_kunci_akses(self):
        config.GUFINN_ACCESS_HASH = ""
        self.assertEqual(self.minta()[0], 503)
        self.post_event(event("L3", "link"))
        self.assertEqual(len(self.waha.sent), 1)
        self.assertNotIn("/gufinn/masuk", self.waha.texts()[0])
        self.assertEqual(self.baris_token(), [])

    def test_whatsapp_diputus(self):
        db.meta_set("wa_putus", "1")
        self.assertEqual(self.minta()[0], 503)
        self.assertEqual(self.waha.sent, [])
