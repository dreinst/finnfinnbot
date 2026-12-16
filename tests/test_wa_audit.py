"""Regresi audit WhatsApp dengan WAHA tiruan."""
import os
import sqlite3
import subprocess
import sys
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from finnfinn import db, stt, wachat

from . import ujung_wa
from .wa_bantu import KUNCI, ORIGIN, OWNER, RAHASIA, WaBase, event


class KotakMasukTest(WaBase):
    def test_restart_memproses_sisa_dan_mengulang_simpan_secara_atomik(self):
        self.post_event(event("KOPI", "kopi 21rb"))
        self.post_event(event("BENSIN", "bensin 50rb"))
        folder = Path(self.tmp.name)
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
               "DB_PATH": str(folder / "t.db"), "PORT": "0", "TELEGRAM_ENABLED": "0",
               "WAHA_URL": self.waha.url, "WAHA_API_KEY": KUNCI, "WAHA_SESSION": "gufinn",
               "WA_HMAC": RAHASIA, "WA_OWNERS": OWNER, "GUFINN_ORIGIN": ORIGIN}
        kode = """
import os, sys, threading
from pathlib import Path
from finnfinn import config, db, wa, web
from tests.wa_bantu import event

db.init(config.DB_PATH)
nomor_asli = wa.sender_number
def tunggu_webhook_lain(*args):
    while not Path("mulai-sisip").exists():
        threading.Event().wait(0.02)
    return nomor_asli(*args)
wa.sender_number = tunggu_webhook_lain
sisip = db._insert_tx
def mati_setelah_sisip(con, tx):
    hasil = sisip(con, tx)
    Path("proses-sisip").touch()
    threading.Event().wait()
    return hasil
db._insert_tx = mati_setelah_sisip
server = web.ServerWeb(("127.0.0.1", 0), web.Handler)
Path("port").write_text(str(server.server_address[1]))
server.serve_forever()
"""
        with subprocess.Popen([sys.executable, "-c", kode], cwd=folder, env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proses:
            port = self.port
            try:
                berkas = folder / "port"
                self.port = ujung_wa.tunggu(
                    lambda: int(isi) if berkas.exists() and (isi := berkas.read_text()) else None, "port server", 5)
                self.assertEqual(self.post_event(event("SIMPAN", "ok"), wait=False), 200)
                self.assertEqual(self.post_event(event("TEH", "teh 15rb"), wait=False), 200)
                self.assertEqual([r[0] for r in db.connect().execute("SELECT pesan_id FROM wa_inbox ORDER BY id")],
                                 ["SIMPAN", "TEH"])
                cadangan = Path(db.snapshot(str(folder / "cadangan.db")))
                self.assertNotIn(b"teh 15rb", cadangan.read_bytes())
                with closing(sqlite3.connect(cadangan)) as con:
                    self.assertEqual(con.execute("SELECT COUNT(*) FROM wa_inbox").fetchone()[0], 0)
                (folder / "mulai-sisip").touch()
                ujung_wa.tunggu((folder / "proses-sisip").exists, "transaksi sedang diproses", 5)
            finally:
                self.port = port
                proses.kill()

        def hasil():
            with closing(sqlite3.connect(env["DB_PATH"])) as con:
                tx = con.execute("SELECT jumlah FROM transactions").fetchall()
                draf = con.execute("SELECT jumlah FROM drafts ORDER BY id").fetchall()
                return (tx, draf) if tx and len(draf) == 2 and (15000,) in draf else None

        with subprocess.Popen([sys.executable, "-m", "finnfinn"], cwd=folder, env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proses:
            try:
                self.assertEqual(ujung_wa.tunggu(hasil, "pemulihan kotak masuk", 5),
                                 ([(50000,)], [(21000,), (15000,)]))
                self.assertEqual(self.post_event(event("SIMPAN", "ok")), 200)
                self.assertEqual(self.post_event(event("TEH", "teh 15rb")), 200)
                self.assertEqual(hasil(), ([(50000,)], [(21000,), (15000,)]))
                self.assertEqual(db.connect().execute("SELECT COUNT(*) FROM wa_inbox").fetchone()[0], 0)
            finally:
                proses.terminate()

    def test_webhook_menjawab_503_jika_penyimpanan_gagal(self):
        with patch.object(db, "inbox_add", side_effect=sqlite3.OperationalError):
            self.assertEqual(self.post_event(event("KOPI", "kopi 21rb")), 503)


class SuaraDanTautanTest(WaBase):
    def test_batas_proses_suara_240_detik(self):
        self.assertEqual(stt.DEADLINE, 240)
        self.assertEqual(stt.MAX_SECONDS, 120)

    def test_tautan_web_dikirim_saat_transkripsi_masih_berjalan(self):
        mulai, lanjut, terkirim = threading.Event(), threading.Event(), threading.Event()
        self.waha.files["gufinn/suara.ogg"] = b"audio tiruan"

        def transkripsi(_):
            mulai.set()
            lanjut.wait(5)
            return {"teks": "kopi dua puluh ribu", "detik": 11}

        kirim = wachat.kirim_tautan_masuk

        def tautan(*args):
            kirim(*args)
            terkirim.set()

        with patch.object(stt, "run", side_effect=transkripsi), patch.object(wachat, "kirim_tautan_masuk", side_effect=tautan):
            self.post_event(event("SUARA", hasMedia=True, message={"audioMessage": {"seconds": 11}},
                                  media={"url": "http://localhost/api/files/gufinn/suara.ogg"}), wait=False)
            try:
                self.assertTrue(mulai.wait(3))
                self.assertEqual(self.http("POST", "/api/web/wa-link", {"nomor": OWNER}, {"Origin": ORIGIN})[0], 200)
                self.assertTrue(terkirim.wait(2))
            finally:
                lanjut.set()


class PerlengkapanAuditTest(unittest.TestCase):
    def test_sakelar_memakai_token_dan_fokus_keyboard(self):
        css = (Path(__file__).resolve().parents[1] / "web/gufinn.css").read_text()
        self.assertRegex(css, r"\.wa-toggle input\s*\{[^}]*appearance:\s*none")
        self.assertRegex(css, r"\.wa-toggle input:checked\s*\{[^}]*var\(--lime\)")
        self.assertRegex(css, r"\.wa-toggle input:focus-visible\s*\{[^}]*outline:")

    def test_docker_memakai_berkas_constraints(self):
        docker = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
        self.assertIn("COPY requirements.txt constraints.txt .", docker)
        self.assertIn("pip install -r requirements.txt -c constraints.txt", docker)

    def test_jeda_polling_tidak_menghabiskan_kuota_api(self):
        now = 0
        hitung = 0

        def tidur(detik):
            nonlocal now
            now += detik

        def cek():
            nonlocal hitung
            hitung += 1
            return now >= 30

        with patch.object(ujung_wa.time, "monotonic", side_effect=lambda: now), patch.object(ujung_wa.time, "sleep", side_effect=tidur):
            ujung_wa.tunggu(cek, "hasil OCR")
        self.assertLessEqual(hitung, 50)
