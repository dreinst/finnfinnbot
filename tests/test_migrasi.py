"""Migrasi ke banyak orang diuji dengan database yang dibuat salinan beku db.py HEAD (tests/fixtures/db_head.py):
data utuh dan menjadi milik pemilik, idempoten, satu transaksi, dan kode HEAD tetap bisa membuka hasilnya."""
import importlib.util
import os
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from finnfinn import db

HEAD = os.path.join(os.path.dirname(__file__), "fixtures", "db_head.py")
TABEL = ("transactions", "drafts", "receivables", "receivable_payments", "push_devices", "wa_login_tokens",
         "web_sessions", "meta", "sent_reports", "guests", "push_pending", "wa_inbox")


def muat_head():
    spec = importlib.util.spec_from_file_location("finnfinn_db_head", HEAD)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def isi(path, tabel, tanpa=("user_id",)):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        rows = [{k: r[k] for k in r.keys() if k not in tanpa} for r in con.execute(f"SELECT * FROM {tabel} ORDER BY 1")]
    finally:
        con.close()
    return rows


def kolom(path, tabel):
    con = sqlite3.connect(path)
    try:
        return [r[1] for r in con.execute(f"PRAGMA table_info({tabel})")]
    finally:
        con.close()


class MigrasiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "head.db")
        self.head = muat_head()
        h = self.head
        h.init(self.path)
        con = h.connect()
        cats = h.categories()
        # pemilik sudah mengubah kategori: ganti nama, tambah, matikan
        cats[4]["subkategori"] = "Jajan"
        self.ganti = (cats[4]["jenis"], cats[4]["kategori"], "Jajan")
        cats[6]["aktif"] = 0
        cats.append({"jenis": "keluar", "kategori": "Hewan", "subkategori": "Kucing", "ikon": "pets", "aktif": 1})
        h.save_categories(cats)
        dasar = {"jenis": "keluar", "kategori": "Makanan & Minuman", "subkategori": "Jajan", "tanggal": "2026-12-10"}
        self.tx = [h.add_tx({**dasar, "jumlah": 38000, "dompet": "GoPay", "asal": "whatsapp"})["id"],
                   h.add_tx({**dasar, "jumlah": 5_000_000, "jenis": "masuk", "kategori": "Gaji", "subkategori": "Umum"})["id"]]
        hapus = h.add_tx({**dasar, "jumlah": 12000})["id"]
        h.delete_tx(hapus)
        d = h.add_draft({"jenis": "keluar", "jumlah": 25000, "tanggal": "2026-12-11", "dikirim_at": "2026-12-11T10:00:00+07:00",
                         "pesan_id": "ABC", "bukti": "kopi 25rb"})
        h.add_draft_card(d["id"], "KARTU1")
        con.execute("INSERT INTO receivables(debtor,amount,due_date,note,request_id) VALUES ('Rudi',100000,'2026-12-20','','"
                    "11111111-1111-4111-8111-111111111111')")
        con.execute("INSERT INTO receivable_payments VALUES ('22222222-2222-4222-8222-222222222222', 1, 40000, '2026-12-12')")
        con.execute("INSERT INTO push_devices(endpoint,p256dh,auth) VALUES ('https://fcm.googleapis.com/fcm/send/A','p','a')")
        self.sesi = "a" * 64
        h.save_web_session(self.sesi, int(time.time()) + 3600)
        h.save_wa_login("b" * 64, int(time.time()) + 600)
        for k, v in (("budget_bulanan", "3000000"), ("wa_laporan_harian", "1"), ("wa_pengingat_tagihan", "1"),
                     ("wa_pilih", ""), ("nama", "Donny")):
            h.meta_set(k, v)
        h.claim("harian", "2026-12-16")
        h.close()
        self.sebelum = {t: isi(self.path, t) for t in TABEL}
        self.kategori_sebelum = isi(self.path, "categories")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(db.close)
        self.addCleanup(self.head.close)

    def test_data_utuh_milik_pemilik_dan_idempoten(self):
        db.init(self.path)
        for t in TABEL:
            if t == "meta":  # migrasi hanya menambah tanda salinan sesi
                self.assertEqual([r for r in isi(self.path, t) if r["k"] != "sesi_web_disalin"], self.sebelum[t])
            else:
                self.assertEqual(isi(self.path, t), self.sebelum[t], t)
        self.assertEqual(isi(self.path, "categories"), self.kategori_sebelum)
        con = sqlite3.connect(self.path)
        for t in db.DIMILIKI:
            self.assertEqual(con.execute(f"SELECT DISTINCT user_id FROM {t}").fetchall() or [(1,)], [(1,)], t)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM categories WHERE user_id IS NOT NULL").fetchone()[0], 0)
        self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(), [])
        skema = con.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
        con.close()
        self.assertEqual(db.pengguna(db.PEMILIK)["peran"], "pemilik")
        # pemilik melihat semua data lamanya lewat fungsi baru
        with db.sebagai(db.PEMILIK):
            self.assertEqual({t["id"] for t in db.list_tx("2026-12-01", "2026-12-31")}, set(self.tx))
            self.assertEqual(len(db.list_trash()), 1)
            self.assertEqual(db.draft_by_message("KARTU1")["bukti"], "kopi 25rb")
            self.assertEqual(db.setelan("anggaran_bulanan"), "3000000")
            self.assertEqual(db.setelan("laporan_harian"), "1")
            daun = {(c["jenis"], c["kategori"], c["subkategori"]): c for c in db.categories()}
            self.assertEqual(daun[self.ganti]["milik"], "bawaan")
            self.assertEqual(daun[("keluar", "Hewan", "Kucing")]["milik"], "bawaan")
        self.assertEqual(db.web_session_user(self.sesi), db.PEMILIK)
        self.assertEqual(db.use_wa_login("b" * 64), db.PEMILIK)
        # idempoten: init kedua tidak mengubah isi maupun bentuk
        sesudah = {t: isi(self.path, t, tanpa=()) for t in TABEL + ("categories", "users", "sesi_web")}
        db.init(self.path)
        self.assertEqual({t: isi(self.path, t, tanpa=()) for t in sesudah}, sesudah)
        con = sqlite3.connect(self.path)
        self.assertEqual(con.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall(), skema)
        con.close()

    def test_gagal_di_tengah_tidak_mengubah_apa_pun(self):
        bentuk = {t: kolom(self.path, t) for t in TABEL + ("categories",)}
        with patch.object(db, "CATEGORIES_SCHEMA", "CREATE TABLE categories (rusak"):
            with self.assertRaises(sqlite3.OperationalError):
                db.init(self.path)
        db.close()
        self.assertEqual({t: kolom(self.path, t) for t in bentuk}, bentuk)
        self.assertEqual(kolom(self.path, "users"), [])
        self.assertEqual({t: isi(self.path, t) for t in TABEL}, self.sebelum)
        db.init(self.path)  # sesudah galat, migrasi berikutnya tetap jalan
        self.assertIn("user_id", kolom(self.path, "transactions"))

    def test_kode_head_masih_bisa_membuka_dan_menulis(self):
        db.init(self.path)
        with db.sebagai(db.PEMILIK):
            db.add_tx({"jenis": "keluar", "jumlah": 1000, "kategori": "Transportasi", "subkategori": "Parkir",
                       "tanggal": "2026-12-12"})
        db.close()
        h = self.head
        h.init(self.path)
        self.assertEqual(len(h.list_tx("2026-12-01", "2026-12-31")), 3)
        baru = h.add_tx({"jenis": "keluar", "jumlah": 2000, "kategori": "Transportasi", "subkategori": "Parkir",
                         "tanggal": "2026-12-13"})
        self.assertEqual(h.get_tx(baru["id"])["jumlah"], 2000)
        d = h.add_draft({"jenis": "keluar", "tanggal": "2026-12-13", "dikirim_at": "2026-12-13T08:00:00+07:00"})
        self.assertTrue(h.commit_draft(d["id"], {"jenis": "keluar", "jumlah": 3000, "kategori": "Transportasi",
                                                 "subkategori": "Parkir", "tanggal": "2026-12-13"}))
        h.save_web_session("c" * 64, int(time.time()) + 60)
        self.assertTrue(h.web_session_valid("c" * 64))
        cats = h.categories()
        cats.append({"jenis": "keluar", "kategori": "Hewan", "subkategori": "Anjing"})
        h.save_categories(cats)
        with self.assertRaises(sqlite3.IntegrityError):
            h.save_categories(cats + [{"jenis": "keluar", "kategori": "Hewan", "subkategori": "Anjing"}])
        con = h.connect()
        con.execute("INSERT INTO receivables(debtor,amount,due_date,note,request_id) VALUES ('Sari',5000,NULL,'',"
                    "'33333333-3333-4333-8333-333333333333') ON CONFLICT(request_id) DO NOTHING")
        con.execute("INSERT INTO receivable_payments VALUES ('44444444-4444-4444-8444-444444444444', 2, 5000, '2026-12-13')")
        con.execute("INSERT INTO push_devices(endpoint,p256dh,auth) VALUES ('https://fcm.googleapis.com/fcm/send/B','p','a')")
        h.close()
        # rilis ulang sesudah mundur: yang ditulis HEAD menjadi milik pemilik
        db.init(self.path)
        con = sqlite3.connect(self.path)
        for t in db.DIMILIKI:
            self.assertEqual(con.execute(f"SELECT DISTINCT user_id FROM {t}").fetchall() or [(1,)], [(1,)], t)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM categories WHERE user_id IS NOT NULL").fetchone()[0], 0)
        con.close()
        with db.sebagai(db.PEMILIK):
            self.assertEqual(len(db.list_tx("2026-12-01", "2026-12-31")), 5)

    def test_database_kosong_buatan_head(self):
        path = os.path.join(self.tmp.name, "kosong.db")
        h = muat_head()
        h.init(path)
        h.close()
        db.init(path)
        with db.sebagai(db.PEMILIK):
            self.assertEqual(len(db.categories()), len(db.SEED))
            self.assertEqual(db.list_tx("2000-01-01", "2100-01-01"), [])
        db.close()
        h.init(path)
        self.assertEqual(len(h.categories()), len(db.SEED))
        h.close()


class TanpaPenggunaTest(unittest.TestCase):
    def test_fungsi_data_menolak_tanpa_pengguna(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db.init(os.path.join(tmp.name, "t.db"))
        self.addCleanup(db.close)
        with db.sebagai(None):
            for fn, args in ((db.list_tx, ("2026-01-01", "2026-12-31")), (db.list_drafts, ()), (db.categories, ()),
                             (db.wallet_totals, ()), (db.add_tx, ({"jenis": "keluar", "jumlah": 1, "kategori": "x",
                                                                   "subkategori": "y", "tanggal": "2026-01-01"},))):
                with self.assertRaises(db.TanpaPengguna):
                    fn(*args)
