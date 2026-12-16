"""Uji lokal dengan OCR dan STT asli: python3 -m tests.ujung_wa.

Pasang requirements.txt dan siapkan model Whisper base di cache sebelum menjalankan tes.
"""
import hashlib
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path

from finnfinn import config, db

from .wa_bantu import KUNCI, OWNER, RAHASIA, event, sign
from .waha_tiruan import WahaTiruan

FIXTURES = Path(__file__).with_name("fixtures") / "wa"


def tunggu(cek, label, timeout=40):
    akhir = time.monotonic() + timeout
    while time.monotonic() < akhir:
        if hasil := cek():
            return hasil
        time.sleep(0.7)
    raise AssertionError(f"Waktu tunggu habis: {label}")


def uji(waha, folder):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    lokasi_db = str(folder / "uji.db")
    env = {**os.environ, "PORT": str(port), "DB_PATH": lokasi_db, "GUFINN_ORIGIN": origin,
           "GUFINN_ACCESS_HASH": hashlib.sha256(b"kunci-web-uji").hexdigest(),
           "TELEGRAM_ENABLED": "0", "DEV_NO_AUTH": "0", "OCR": "on", "REPORT_TIME_OVERRIDE": "00:00",
           "GUFINN_PUSH_PUBLIC_KEY": "", "GUFINN_PUSH_PRIVATE_KEY": "", "WAHA_SESSION": "gufinn",
           "WAHA_URL": waha.url, "WAHA_API_KEY": KUNCI, "WA_HMAC": RAHASIA, "WA_OWNERS": OWNER,
           "WA_STT": "on", "WA_STT_MODEL": "base", "HF_HUB_OFFLINE": "1",
           "PYTHONPATH": str(FIXTURES.resolve().parents[2])}
    sesi = {}

    def http(method, path, body=None, headers=None, raw=None, status=200):
        if body is not None:
            raw = json.dumps(body).encode()
        h = {"Origin": origin, "Content-Type": "application/json", **sesi, **(headers or {})}
        with closing(HTTPConnection("127.0.0.1", port, timeout=10)) as con:
            con.request(method, path, body=raw, headers=h)
            resp = con.getresponse()
            data = resp.read()
            assert resp.status == status, f"{method} {path.split('?')[0]}: HTTP {resp.status}, seharusnya {status}"
            if cookie := resp.getheader("Set-Cookie"):
                sesi["Cookie"] = cookie.split(";", 1)[0]
            return json.loads(data) if resp.getheader("Content-Type", "").startswith("application/json") else data

    def sehat():
        try:
            return http("GET", "/healthz")
        except ConnectionRefusedError:
            return None

    @contextmanager
    def server():
        with (folder / "aplikasi.log").open("ab") as log:
            with subprocess.Popen([sys.executable, "-m", "finnfinn"], cwd=folder, env=env, stdout=log, stderr=log) as app:
                try:
                    tunggu(sehat, "server Gufinn", 10)
                    yield
                finally:
                    app.terminate()
                    try:
                        app.wait(timeout=12)
                    except subprocess.TimeoutExpired:
                        app.kill()
                        app.wait()

    def webhook(payload):
        raw = json.dumps(payload).encode()
        http("POST", "/api/wa/webhook", raw=raw, headers={
            "X-Webhook-Hmac": sign(raw), "X-Webhook-Hmac-Algorithm": "sha512"})

    def pesan(teks):
        return next((msg for msg in waha.texts() if teks in msg), "")

    def draf(sumber):
        return next((row for row in http("GET", "/api/drafts") if row["sumber"] == sumber), None)

    def media(mid, file, mime, message, teks=""):
        webhook(event(mid, teks, hasMedia=True, message=message, media={
            "url": f"http://localhost:3000/api/files/gufinn/{file}", "mimetype": mime}))

    def baca_db(sql):
        with closing(sqlite3.connect(lokasi_db)) as con:
            return con.execute(sql).fetchall()

    hari = datetime.now(config.WIB)
    # Uji pengiriman susulan memakai database dengan riwayat laporan.
    db.init(lokasi_db)
    db.claim("harian", (hari.date() - timedelta(days=1)).isoformat())
    db.close()
    with server():
        http("POST", "/api/web/wa-link", {"nomor": OWNER})
        tautan = tunggu(lambda: pesan("/gufinn/masuk?t="), "tautan masuk")
        token = re.search(r"/gufinn/masuk\?t=([\w-]{43})", tautan)[1]
        http("GET", f"/gufinn/masuk?t={token}")
        http("POST", "/api/web/wa-login", {"t": token})
        http("POST", "/api/web/wa-login", {"t": token}, status=401)
        status = http("GET", "/api/wa")
        assert status["status"] == "WORKING" and status["nomor"] == "•••• 0001"
        http("POST", "/api/wa/uji", {})
        http("POST", "/api/wa/pengaturan", {"aktif": False})
        webhook(event("UJIDIBUANG", "kopi 99rb"))
        http("POST", "/api/wa/uji", {}, status=409)
        # Tunggu balasan webhook selesai diabaikan sebelum koneksi dibuka lagi.
        tunggu(lambda: "event diabaikan" in (folder / "aplikasi.log").read_text(), "jeda webhook")
        http("POST", "/api/wa/pengaturan", {"aktif": True})

        teks = event("UJITEKS", "kopi tuku 38rb gopay")
        webhook(teks)
        webhook(teks)
        teks_row = tunggu(lambda: draf("teks"), "draf teks")
        assert teks_row["jumlah"] == 38000 and teks_row["dompet"] == "GoPay"
        tunggu(lambda: pesan("*Rp 38.000*"), "balasan draf teks")

        media("UJIFOTO", "struk-01.png", "image/png", {"imageMessage": {"caption": "tunai"}})
        struk = tunggu(lambda: draf("struk"), "draf dari OCR", 135)
        assert struk["jumlah"] == 87500 and struk["dompet"] == "Tunai"
        tunggu(lambda: pesan("Draf dari struk"), "balasan draf struk")

        media("UJISUARA", "suara-10s.ogg", "audio/ogg", {"audioMessage": {"seconds": 11, "PTT": True}})
        suara = tunggu(lambda: draf("suara"), "draf dari transkripsi", 280)
        assert suara["jumlah"] > 0 and "kopi" in suara["bukti"].lower()
        tunggu(lambda: pesan("🎧"), "balasan draf suara")
        assert baca_db("SELECT jumlah,sumber FROM drafts ORDER BY id") == [
            (38000, "teks"), (87500, "struk"), (suara["jumlah"], "suara")]

        http("POST", f"/api/drafts/{teks_row['id']}/simpan", {**teks_row, "jumlah": 40000}, status=201)
        webhook(event("UJISIMPAN", message={"extendedTextMessage": {"text": "ok", "contextInfo": {"stanzaID": "UJIFOTO"}}}))
        tunggu(lambda: pesan("*Tersimpan"), "konfirmasi simpan lewat chat")  # struk lama: "*Tersimpan di Min, 6 Sep*"
        http("POST", f"/api/drafts/{suara['id']}/simpan", {**suara, "jumlah": 38000}, status=201)
        webhook(event("UJIBUANG", "kopi 41rb"))
        dibuang = tunggu(lambda: draf("teks"), "draf untuk dibuang")
        tunggu(lambda: pesan("*Rp 41.000*"), "balasan draf untuk dibuang")
        http("DELETE", f"/api/drafts/{dibuang['id']}")
        assert baca_db("SELECT jumlah,sumber,asal FROM transactions ORDER BY id") == [
            (40000, "teks", "whatsapp"), (87500, "struk", "whatsapp"), (38000, "teks", "whatsapp")]
        assert baca_db("SELECT id FROM drafts") == []

        http("POST", "/api/wa/pengaturan", {"laporan_harian": True})
        if hari.hour >= 9:
            http("POST", "/api/receivables", {"request_id": "11111111-1111-4111-8111-111111111111",
                 "debtor": "Pemilik uji", "amount": 5000, "due_date": hari.date().isoformat()}, status=201)
            http("POST", "/api/wa/pengaturan", {"pengingat_tagihan": True})
            tunggu(lambda: pesan("*Piutang jatuh tempo*"), "pengingat piutang")
        tunggu(lambda: pesan("*Laporan "), "laporan harian")
        tick = sehat()["last_tick"]

    with server():
        tunggu(lambda: sehat()["last_tick"] != tick, "penjadwal setelah restart")
        for judul in ("*Laporan ", "*Piutang jatuh tempo"):
            assert sum(judul in t for t in waha.texts()) <= 1
        assert {item["chatId"] for item in waha.sent} == {OWNER + "@c.us"}
        assert http("GET", "/api/drafts") == []
    print("Lulus: masuk, panel, teks tanpa duplikat, OCR struk, transkripsi, simpan web dan chat, buang draf, dan laporan tanpa duplikat.")
    print("Pengingat piutang:", "lulus" if hari.hour >= 9 else "dilewati karena masih sebelum 09.00 WIB")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        waha = WahaTiruan(files_dir=FIXTURES, log_path=folder / "kirim.jsonl")
        try:
            uji(waha, folder)
        except Exception:
            print((folder / "aplikasi.log").read_text(), file=sys.stderr)
            raise
        finally:
            waha.close()
