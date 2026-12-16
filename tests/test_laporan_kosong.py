"""Laporan tanpa catatan memberi ajakan dan ringkasan periode lalu, tidak sekadar Rp 0."""
import os
import tempfile
import unittest
from datetime import date

from finnfinn import db, teks_wa as tw

HARI = date(2026, 12, 17)


class LaporanKosongTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db.init(os.path.join(self.tmp.name, "t.db"))

    def tearDown(self):
        db.close()
        self.tmp.cleanup()

    def tx(self, jenis, jumlah, kategori, sub, tanggal):
        db.add_tx({"jenis": jenis, "jumlah": jumlah, "kategori": kategori, "subkategori": sub, "tanggal": tanggal,
                   "catatan": "", "sumber": "teks"})

    def test_belum_pernah_mencatat(self):
        for teks in (tw.bulanan(2026, 12, HARI), tw.mingguan(date(2026, 12, 14), HARI), tw.bulanan(2026, 11)):
            self.assertIn("Belum ada catatan", teks)
            self.assertIn("makan siang 25rb", teks)
            self.assertNotIn("Rp 0", teks)

    def test_bulan_ini_kosong_menampilkan_bulan_lalu(self):
        self.tx("keluar", 45_000, "Makanan & Minuman", "Makan di luar", "2026-11-20")
        self.tx("keluar", 30_000, "Makanan & Minuman", "Makan di luar", "2026-11-21")
        self.tx("masuk", 5_000_000, "Gaji", "Umum", "2026-11-25")
        teks = tw.bulanan(2026, 12, HARI)
        self.assertIn("Belum ada catatan bulan ini.", teks)
        for isi in ("*November 2026*", "Masuk Rp 5.000.000", "Keluar Rp 75.000 · 2 catatan", "Makanan & Minuman Rp 75.000"):
            self.assertIn(isi, teks)

    def test_minggu_ini_kosong_menampilkan_minggu_lalu(self):
        self.tx("keluar", 120_000, "Transportasi", "Bensin", "2026-12-09")
        teks = tw.mingguan(date(2026, 12, 14), HARI)
        self.assertIn("*Minggu lalu, 7-13 Des*", teks)
        self.assertIn("Keluar Rp 120.000 · 1 catatan", teks)

    def test_kosong_milik_orang_lain_tetap_kosong(self):
        b = db.tambah_pengguna("Budi", "6282222222222", "2026-12-01T00:00:00Z")["id"]
        with db.sebagai(b):
            self.tx("keluar", 99_000, "Transportasi", "Bensin", "2026-11-20")
        teks = tw.bulanan(2026, 12, HARI)
        self.assertNotIn("99.000", teks)
        self.assertNotIn("November", teks)
