"""Masuk lewat kode 8 angka dari WhatsApp (aplikasi Layar Utama iPhone tidak berbagi cookie dengan Safari)."""
import concurrent.futures
import contextlib
import hashlib
import io
import logging
import re
import sqlite3
import time
import unittest.mock
from pathlib import Path

from finnfinn import db, kode_masuk, orang, wa, web
from finnfinn import teks_wa as tw

from .wa_bantu import ORIGIN, OWNER, WaBase, event

NA, NB = "6281111111111", "6282222222222"
ASING = "0899 9999 9999"  # tidak terdaftar
KODE = re.compile(r"\*(\d{4}) (\d{4})\*")
TAUTAN = re.compile(re.escape(ORIGIN) + r"/gufinn/masuk\?t=([A-Za-z0-9_-]{43})(?=\s|$)")


class Penampung(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.baris = []

    def emit(self, record):
        self.baris.append(self.format(record))


class KodeMasukTest(WaBase):
    def setUp(self):
        super().setUp()
        patcher = unittest.mock.patch.object(wa, "SEND_PER_MIN", 10_000)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.A = orang.undang("0811 1111 1111", "Ani")["id"]
        self.B = orang.undang("0822 2222 2222", "Budi")["id"]
        self.nomor = {db.PEMILIK: OWNER, self.A: NA, self.B: NB}
        self.n = 0

    # ---------- bantuan ----------

    def minta(self, u):
        """Kirim 'masuk web' dari WhatsApp orang u → teks balasan terakhir untuk orang itu."""
        self.n += 1
        self.assertEqual(self.post_event(event(f"K{self.n}", "masuk web", frm=self.nomor[u] + "@c.us")), 200)
        return [m["text"] for m in self.waha.sent if m["chatId"] == self.nomor[u] + "@c.us"][-1]

    def kode(self, u):
        return "".join(KODE.search(self.minta(u)).groups())

    def masuk(self, kode, u=db.PEMILIK, ip="10.9.0.1", origin=ORIGIN, nomor=Ellipsis, **headers):
        """Isi form kode: nomor orang u (bentuk 08…, seperti yang diketik orang) kecuali nomor diberikan."""
        if origin is not None:
            headers["Origin"] = origin
        headers["X-Forwarded-For"] = ip
        nomor = "0" + self.nomor[u][2:] if nomor is Ellipsis else nomor
        return self.http("POST", "/api/web/wa-kode", body={"nomor": nomor, "kode": kode}, headers=headers)

    def salah(self, kode):
        return f"{(int(kode) + 1) % 10 ** 8:08d}"

    def nama(self, headers):
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        return self.http("GET", "/api/me", headers={"Cookie": cookie})[1]["nama"]

    def baris(self):
        return [dict(r) for r in db.connect().execute("SELECT * FROM wa_login_kode ORDER BY id")]

    # ---------- alur ----------

    def test_balasan_memuat_tautan_dan_kode_dan_keduanya_jalan(self):
        teks = self.minta(db.PEMILIK)
        self.assertRegex(teks, KODE)
        self.assertIn("Layar Utama", teks)
        self.assertIn("Berlaku 10 menit", teks)
        kode = "".join(KODE.search(teks).groups())
        status, body, headers = self.masuk(kode[:4] + " " + kode[4:])
        self.assertEqual((status, body), (200, {"ok": True}))
        for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/", "__Host-gufinn="):
            self.assertIn(flag, headers["Set-Cookie"])
        self.assertNotIn(kode, headers["Set-Cookie"])
        self.assertEqual(self.nama(headers), "Pemilik")
        # Tautan lama di pesan yang sama tetap bisa dipakai sendiri.
        token = TAUTAN.search(teks).group(1)
        st, _, h = self.http("POST", "/api/web/wa-login", body={"t": token}, headers={"Origin": ORIGIN})
        self.assertEqual(st, 200)
        self.assertEqual(self.nama(h), "Pemilik")

    def test_form_web_juga_mengirim_kode(self):
        st, body, _ = self.http("POST", "/api/web/wa-link", body={"nomor": "0822 2222 2222"}, headers={"Origin": ORIGIN})
        self.assertEqual((st, body["pesan"]), (200, web.WA_LINK_REPLY))
        wa.wait_idle()
        teks = [m["text"] for m in self.waha.sent if m["chatId"] == NB + "@c.us"][-1]
        st, _, headers = self.masuk("".join(KODE.search(teks).groups()), u=self.B)
        self.assertEqual(st, 200)
        self.assertEqual(self.nama(headers), "Budi")

    def test_hanya_hmac_yang_disimpan(self):
        kode = self.kode(self.A)
        (row,) = self.baris()
        self.assertEqual(row["user_id"], self.A)
        self.assertNotIn(kode, repr(row))
        self.assertNotIn(kode[:4] + " " + kode[4:], repr(row))
        # Bukan SHA-256 polos: tanpa kunci dari environment, 10^8 kemungkinan tidak bisa dicoba dari salinan database.
        self.assertNotEqual(row["kode_hash"], hashlib.sha256(kode.encode()).hexdigest())
        self.assertEqual(row["kode_hash"], kode_masuk._hash(kode))
        self.assertAlmostEqual(row["expires_at"], time.time() + 600, delta=5)

    def test_kode_a_hanya_memberi_sesi_a(self):
        ka, kb = self.kode(self.A), self.kode(self.B)
        # Kode B dengan nomor A (atau nomor lain) tidak memberi sesi siapa pun.
        self.assertEqual(self.masuk(kb, u=self.A, ip="10.9.0.5")[:2], (401, {"error": web.KODE_SALAH}))
        self.assertEqual(self.masuk(kb, u=db.PEMILIK, ip="10.9.0.6")[:2], (401, {"error": web.KODE_SALAH}))
        st, _, ha = self.masuk(kb, u=self.B, ip="10.9.0.2")
        st2, _, hb = self.masuk(ka, u=self.A, ip="10.9.0.3")
        self.assertEqual((st, st2), (200, 200))
        self.assertEqual((self.nama(ha), self.nama(hb)), ("Budi", "Ani"))
        # Sudah terpakai: tidak memberi sesi kepada siapa pun lagi.
        for k, u in ((ka, self.A), (kb, self.B)):
            self.assertEqual(self.masuk(k, u=u, ip="10.9.0.4")[:2], (401, {"error": web.KODE_SALAH}))

    def test_kode_aktif_tidak_pernah_kembar_antar_orang(self):
        angka = iter([12345678, 12345678, 87654321])
        with unittest.mock.patch.object(kode_masuk.secrets, "randbelow", side_effect=lambda _n: next(angka)):
            ka = kode_masuk.buat(self.A)
            kb = kode_masuk.buat(self.B)
        self.assertEqual((ka, kb), ("12345678", "87654321"))

    def test_salah_kedaluwarsa_terpakai_pesannya_sama(self):
        kode = self.kode(db.PEMILIK)
        hasil = [self.masuk("0000 0000" if kode != "00000000" else "1111 1111", ip="10.9.1.1")[:2],
                 self.masuk("12ab", ip="10.9.1.2")[:2], self.masuk(None, ip="10.9.1.3")[:2]]
        self.assertEqual(self.masuk(kode, ip="10.9.1.4")[0], 200)
        hasil.append(self.masuk(kode, ip="10.9.1.5")[:2])  # terpakai
        kode2 = self.kode(db.PEMILIK)
        db.connect().execute("UPDATE wa_login_kode SET expires_at=?", (int(time.time()),))
        hasil.append(self.masuk(kode2, ip="10.9.1.6")[:2])  # kedaluwarsa
        self.assertEqual(hasil, [(401, {"error": web.KODE_SALAH})] * 5)

    def test_kode_baru_membatalkan_yang_lama(self):
        lama = self.kode(self.A)
        baru = self.kode(self.A)
        self.assertEqual(self.masuk(lama, u=self.A, ip="10.9.2.1")[0], 401)
        self.assertEqual(self.masuk(baru, u=self.A, ip="10.9.2.2")[0], 200)

    def test_kode_orang_lain_tidak_ikut_batal(self):
        ka = self.kode(self.A)
        self.kode(self.B)
        self.assertEqual(self.masuk(ka, u=self.A)[0], 200)

    def test_batas_minta_kode_per_orang(self):
        for _ in range(kode_masuk.BATAS_MINTA):
            self.assertRegex(self.minta(self.A), KODE)
        sebelum = (len(self.baris()), db.connect().execute("SELECT COUNT(*) FROM wa_login_tokens").fetchone()[0])
        self.assertEqual(self.minta(self.A), tw.MASUK_TERLALU_SERING)
        sesudah = (len(self.baris()), db.connect().execute("SELECT COUNT(*) FROM wa_login_tokens").fetchone()[0])
        self.assertEqual(sebelum, sesudah)  # tidak ada kode maupun tautan baru
        self.assertRegex(self.minta(self.B), KODE)  # orang lain tidak terkena
        # Sesudah 15 menit jatahnya kembali.
        db.connect().execute("UPDATE wa_login_kode SET dibuat_at = dibuat_at - 901")
        self.assertRegex(self.minta(self.A), KODE)

    def test_tebakan_berulang_terkunci_per_ip(self):
        kode = self.kode(db.PEMILIK)
        # Tebakan ke nomor lain supaya kode pemilik tidak hangus: yang diuji di sini hanya batas IP.
        hasil = [self.masuk(self.salah(kode), ip="10.9.3.1", nomor=ASING)[0] for _ in range(web.KODE_BATAS_IP)]
        self.assertEqual(hasil, [401] * web.KODE_BATAS_IP)
        status, body, headers = self.masuk(kode, ip="10.9.3.1")  # kode benar pun ditolak dari IP yang terkunci
        self.assertEqual(status, 429)
        self.assertIsNone(headers["Set-Cookie"])
        self.assertIsNone(self.baris()[0]["used_at"])  # kode tidak dipakai oleh permintaan yang ditolak
        self.assertEqual(self.masuk(kode, ip="10.9.3.2")[0], 200)

    def test_kode_benar_tidak_memakan_jatah_ip(self):
        kode = self.kode(db.PEMILIK)
        for i in range(web.KODE_BATAS_IP - 1):
            self.assertEqual(self.masuk(self.salah(kode), ip="10.9.7.1", nomor=ASING)[0], 401)
        self.assertEqual(self.masuk(kode, ip="10.9.7.1")[0], 200)  # jatah terakhir dipakai lalu dikembalikan
        self.assertEqual(self.masuk("12345678", ip="10.9.7.1", nomor=ASING)[0], 401)  # jatah ke-30
        self.assertEqual(self.masuk("12345678", ip="10.9.7.1", nomor=ASING)[0], 429)

    def test_tebakan_serentak_dari_satu_ip_tidak_melewati_batas(self):
        n = web.KODE_BATAS_IP + 10
        with concurrent.futures.ThreadPoolExecutor(n) as pool:
            hasil = list(pool.map(lambda i: self.masuk(f"{i:08d}", ip="10.9.9.1", nomor=ASING)[0], range(n)))
        self.assertEqual(sorted(hasil), [401] * web.KODE_BATAS_IP + [429] * 10)

    def test_salah_lima_kali_lalu_minta_kode_baru_dari_ip_sama(self):
        """Kode hangus sesudah 5 tebakan salah, tetapi IP yang sama tidak terkunci: minta kode baru lalu masuk."""
        kode = self.kode(self.A)
        ip = "10.9.8.1"
        for _ in range(kode_masuk.GAGAL_MAKS):
            self.assertEqual(self.masuk(self.salah(kode), u=self.A, ip=ip)[0], 401)
        self.assertEqual(self.masuk(kode, u=self.A, ip=ip)[0], 401)  # hangus
        st, _, _ = self.http("POST", "/api/web/wa-link", body={"nomor": "0811 1111 1111"},
                             headers={"Origin": ORIGIN, "X-Forwarded-For": ip})
        self.assertEqual(st, 200)
        wa.wait_idle()
        teks = [m["text"] for m in self.waha.sent if m["chatId"] == NA + "@c.us"][-1]
        st, _, headers = self.masuk("".join(KODE.search(teks).groups()), u=self.A, ip=ip)
        self.assertEqual(st, 200)
        self.assertEqual(self.nama(headers), "Ani")

    def test_tebakan_dari_banyak_ip_tidak_menutup_kode_orang_lain(self):
        """Dulu batas global 30 per 15 menit ikut menghitung kode benar, jadi 30 tebakan mengunci semua orang."""
        kp, ka = self.kode(db.PEMILIK), self.kode(self.A)
        hasil = [self.masuk(self.salah(kp), ip=f"10.8.{i // 250}.{i % 250}")[0] for i in range(30)]
        hasil += [self.masuk(self.salah(ka), ip=f"10.8.1.{i}", nomor=ASING)[0] for i in range(30)]
        self.assertEqual(hasil, [401] * 60)
        st, _, headers = self.masuk(ka, u=self.A, ip="10.7.0.1")
        self.assertEqual(st, 200)
        self.assertEqual(self.nama(headers), "Ani")

    def test_kode_hangus_sesudah_lima_tebakan_salah(self):
        kode = self.kode(db.PEMILIK)
        hasil = [self.masuk(self.salah(kode), ip=f"10.6.0.{i}")[:2] for i in range(kode_masuk.GAGAL_MAKS)]
        self.assertEqual(hasil, [(401, {"error": web.KODE_SALAH})] * kode_masuk.GAGAL_MAKS)
        # Kode yang benar pun ditolak sesudahnya, dengan pesan yang sama.
        self.assertEqual(self.masuk(kode, ip="10.6.1.1")[:2], (401, {"error": web.KODE_SALAH}))
        (row,) = self.baris()
        self.assertEqual((row["gagal"], row["used_at"]), (kode_masuk.GAGAL_MAKS, None))
        # Kode baru untuk orang yang sama berjalan lagi.
        self.assertEqual(self.masuk(self.kode(db.PEMILIK), ip="10.6.1.2")[0], 200)

    def test_kode_benar_dan_salah_format_tidak_memakan_jatah(self):
        kode = self.kode(self.A)
        for i in range(kode_masuk.GAGAL_MAKS - 1):
            self.masuk(self.salah(kode), u=self.A, ip=f"10.6.2.{i}")
        for i, x in enumerate(("12ab", "", "1234567", None)):
            self.assertEqual(self.masuk(x, u=self.A, ip=f"10.6.3.{i}")[0], 401)
        self.assertEqual(self.baris()[0]["gagal"], kode_masuk.GAGAL_MAKS - 1)
        self.assertEqual(self.masuk(kode, u=self.A, ip="10.6.4.1")[0], 200)
        self.assertEqual(self.baris()[0]["gagal"], kode_masuk.GAGAL_MAKS - 1)

    def test_nomor_tak_terdaftar_nonaktif_atau_tanpa_kode_jawabannya_sama(self):
        kode = self.kode(self.A)
        self.kode(self.B)
        orang.set_aktif(self.B, False)
        hasil = [self.masuk(kode, ip="10.5.0.1", nomor=ASING)[:2],
                 self.masuk(kode, ip="10.5.0.2", nomor="0822 2222 2222")[:2],  # nonaktif
                 self.masuk(kode, ip="10.5.0.3")[:2]]  # pemilik, belum minta kode
        self.assertEqual(hasil, [(401, {"error": web.KODE_SALAH})] * 3)
        self.assertEqual(self.masuk(kode, u=self.A, ip="10.5.0.4")[0], 200)
        # Bentuk nomor yang tidak masuk akal ditolak sebelum kode diperiksa (tidak membuka siapa yang terdaftar).
        for nomor in ("", "abc", None, 81234, "1" * 41):
            st, body, _ = self.masuk("12345678", ip="10.5.1.1", nomor=nomor)
            self.assertEqual(st, 400)
            self.assertIn("nomor WhatsApp", body["error"])

    def test_batas_lepas_sesudah_15_menit(self):
        with unittest.mock.patch.object(web, "time") as jam:
            jam.monotonic.return_value = 5000.0
            jam.time.side_effect = time.time
            kode = self.kode(db.PEMILIK)
            for _ in range(web.KODE_BATAS_IP):
                self.masuk("99999999", ip="10.9.4.1", nomor=ASING)
            self.assertEqual(self.masuk(kode, ip="10.9.4.1")[0], 429)
            jam.monotonic.return_value = 5900.0
            self.assertEqual(self.masuk(kode, ip="10.9.4.1")[0], 200)

    def test_kolom_gagal_ditambahkan_ke_database_lama(self):
        path = str(Path(self.tmp.name) / "lama.db")
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE wa_login_kode (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, kode_hash TEXT NOT NULL, "
                    "dibuat_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, used_at INTEGER)")
        con.execute("INSERT INTO wa_login_kode (user_id, kode_hash, dibuat_at, expires_at) VALUES (1, 'x', 1, 2)")
        con.commit()
        con.close()
        db.init(path)
        self.assertEqual(self.baris()[0]["gagal"], 0)

    def test_satu_perbandingan_waktu_konstan_apa_pun_nomornya(self):
        kode = [self.kode(u) for u in (self.A, self.B)]
        asli = kode_masuk.hmac.compare_digest
        for uid, k, harap in ((self.A, kode[0], self.A), (self.A, kode[1], None), (None, kode[0], None),
                              (db.PEMILIK, kode[0], None), (self.B, "salah", None)):
            panggilan = []
            with unittest.mock.patch.object(kode_masuk.hmac, "compare_digest",
                                            side_effect=lambda a, b: panggilan.append(1) or asli(a, b)):
                self.assertEqual(kode_masuk.pakai(uid, k), harap)
            self.assertEqual(len(panggilan), 1, (uid, k))  # nomor terdaftar atau tidak: langkahnya sama
        with unittest.mock.patch.object(kode_masuk.hmac, "compare_digest", return_value=False) as cd:
            self.assertIsNone(kode_masuk.pakai(self.B, kode[1]))
        self.assertEqual(cd.call_count, 1)  # tanpa ==: hasil hanya ditentukan compare_digest

    def test_origin_jenis_isi_dan_get(self):
        kode = self.kode(db.PEMILIK)
        self.assertEqual(self.masuk(kode, origin="https://jahat.example")[0], 403)
        self.assertEqual(self.masuk(kode, origin=None)[0], 403)
        self.assertEqual(self.masuk(kode, **{"Content-Type": "text/plain"})[0], 403)
        self.assertEqual(self.http("GET", f"/api/web/wa-kode?kode={kode}")[0], 404)
        self.assertEqual(self.masuk(kode)[0], 200)  # penolakan di atas tidak memakai kode

    def test_orang_nonaktif_kodenya_ditolak(self):
        kode = self.kode(self.A)
        orang.set_aktif(self.A, False)
        self.assertEqual(self.masuk(kode, u=self.A)[:2], (401, {"error": web.KODE_SALAH}))

    def test_dua_puluh_serentak_hanya_satu_yang_masuk(self):
        kode = self.kode(self.A)
        with concurrent.futures.ThreadPoolExecutor(20) as pool:
            hasil = list(pool.map(lambda i: self.masuk(kode, u=self.A, ip=f"10.9.5.{i}")[0], range(20)))
        self.assertEqual(sorted(hasil), [200] + [401] * 19)

    def test_tanpa_kunci_akses(self):
        web.config.GUFINN_ACCESS_HASH = ""
        teks = self.minta(db.PEMILIK)
        self.assertNotRegex(teks, KODE)
        self.assertEqual(self.baris(), [])
        self.assertEqual(self.masuk("12345678")[0], 503)

    def test_kode_tidak_masuk_log(self):
        tampung = Penampung()
        logging.root.addHandler(tampung)
        level = logging.root.level
        logging.root.setLevel(logging.DEBUG)
        lokasi = Path(self.tmp.name) / "kirim.jsonl"
        self.waha.log_path = lokasi
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(err):
                kode = self.kode(self.A)
                self.masuk("00000001", u=self.A)
                self.masuk(kode, u=self.A)
                self.masuk(kode, u=self.A)
                for _ in range(web.KODE_BATAS_IP + 1):
                    self.masuk(kode, u=self.A, ip="10.9.6.1")
        finally:
            logging.root.removeHandler(tampung)
            logging.root.setLevel(level)
        semua = "\n".join(tampung.baris) + err.getvalue() + lokasi.read_text()
        self.assertIn("masuk web lewat kode WhatsApp", semua)
        for bentuk in (kode, kode[:4] + " " + kode[4:]):
            self.assertNotIn(bentuk, semua)


class BersihkanTest(WaBase):
    def test_bentuk_masukan(self):
        self.assertEqual(kode_masuk.bersihkan(" 1234 5678 "), "12345678")
        self.assertEqual(kode_masuk.bersihkan("1234-5678"), "12345678")
        for salah in ("1234567", "123456789", "1234 567a", "", None, 12345678, "1" * 40, "１２３４５６７８"):
            self.assertIsNone(kode_masuk.bersihkan(salah))
