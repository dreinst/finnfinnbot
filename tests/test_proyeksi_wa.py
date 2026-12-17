"""Aturan proyeksi di WhatsApp: baris perkiraan sama dengan web, "N hari lagi", perbandingan yang wajar, label angka."""
import re
import unittest.mock
from datetime import date, datetime, timedelta

from finnfinn import config, db, proyeksi, report, teks_wa, wachat

from .test_proyeksi import luaskan, R_BIMA, R_DEDI, R_RINA
from .test_wachat import ChatBase


def isi(resep):
    for t in luaskan(resep):
        db.add_tx(t)


class ProyeksiWaTest(ChatBase):
    def test_bulan_ini_memuat_angka_yang_sama_dengan_web(self):
        isi(R_RINA)
        hari = date(2026, 12, 17)
        r = proyeksi.ringkasan(hari)
        teks = teks_wa.bulanan(2026, 12, hari)
        self.assertEqual(r["status"], "normal")
        self.assertIn(f"*Perkiraan akhir bulan*\nRencana masuk +{teks_wa.rp(r['masuk_rencana'])}", teks)
        self.assertIn(f"Perkiraan sisa *{teks_wa.rp(r['sisa'])}*\nDasar {teks_wa.rp(r['rata_harian'])}/hari x 14 hari\n"
                      f"dari {r['hari_sampel']} hari, tanpa belanja besar", teks)
        self.assertNotIn("\nSisa Rp", teks)
        for baris in teks.split("\n"):
            if baris.startswith(("Dasar", "dari", "Perkiraan", "Rencana", "Belanja besar", "Belum cukup")):
                self.assertLessEqual(len(baris), 38, baris)

    def test_bulan_ini_belum_cukup_data(self):
        for d in ("2026-12-15", "2026-12-16", "2026-12-17"):
            db.add_tx({"jenis": "keluar", "jumlah": 40_000, "kategori": "Makanan & Minuman", "subkategori": "Makan di luar",
                       "tanggal": d})
        teks = teks_wa.bulanan(2026, 12, date(2026, 12, 17))
        self.assertIn("Belum cukup data (baru 3 hari)\nSisa tercatat −Rp 120.000", teks.replace("Rp -", "−Rp "))
        self.assertNotIn("Perkiraan sisa", teks)

    def test_perintah_bulan_ini_lewat_chat(self):
        isi(R_RINA)
        jam = datetime(2026, 12, 17, 20, 0, tzinfo=config.WIB)
        with unittest.mock.patch.object(wachat, "wib", return_value=jam):
            self.say("bulan ini")
        r = proyeksi.ringkasan(date(2026, 12, 17))
        self.assertIn(f"Perkiraan sisa *{teks_wa.rp(r['sisa'])}*", self.last())

    def test_hari_lagi_jam_22_tanggal_31(self):
        db.meta_set("budget_bulanan", "6000000")
        db.add_tx({"jenis": "keluar", "jumlah": 50_000, "kategori": "Lainnya", "subkategori": "Umum", "tanggal": "2026-12-31"})
        malam = teks_wa.harian(date(2026, 12, 31), 22)
        self.assertIn("🎯 Anggaran sisa Rp 5.950.000", malam)
        self.assertNotIn("hari lagi", malam)
        self.assertNotIn("hari lagi", teks_wa.harian(date(2026, 12, 31)))
        self.assertIn("1 hari lagi termasuk hari ini", teks_wa.harian(date(2026, 12, 31), 9))
        self.assertIn("1 hari lagi\n", teks_wa.harian(date(2026, 12, 30), 22) + "\n")
        with unittest.mock.patch.object(wachat, "wib", return_value=datetime(2026, 12, 31, 22, 0, tzinfo=config.WIB)):
            self.say("laporan")
        self.assertNotIn("hari lagi", self.last())

    def test_banding_bima_pengguna_baru_disembunyikan(self):
        isi(R_BIMA)  # mulai 14 Nov: rentang 1-17 Nov belum tercatat penuh
        self.assertEqual(teks_wa.banding_bulan(date(2026, 12, 17), 3_000_000), "")
        self.assertNotIn("lebih", teks_wa.bulanan(2026, 12, date(2026, 12, 17)).split("*Perkiraan")[0])

    def test_banding_dedi_belanja_besar_tidak_wajar(self):
        isi(R_DEDI)  # mobil 5 Nov membuat 1-17 Nov puluhan kali lipat Desember
        keluar = report.sums("2026-12-01", "2026-12-17")[1]
        self.assertEqual(teks_wa.banding_bulan(date(2026, 12, 17), keluar), "")
        teks = teks_wa.bulanan(2026, 11)
        self.assertNotRegex(teks, r"\d{4},\djt")
        self.assertNotIn("(0%)", teks)

    def test_banding_sesuai_tanda_dan_besarnya(self):
        for i in range(60):
            d = date(2026, 10, 18) + timedelta(i)
            db.add_tx({"jenis": "keluar", "jumlah": 100_000 if d.month == 11 else 80_000, "kategori": "Lainnya",
                       "subkategori": "Umum", "tanggal": d.isoformat()})
        self.assertEqual(teks_wa.banding_bulan(date(2026, 12, 10), 800_000), "20% lebih hemat dari 1-10 Nov")
        self.assertEqual(teks_wa.banding_bulan(date(2026, 12, 10), 1_250_000), "25% lebih boros dari 1-10 Nov")
        self.assertEqual(teks_wa.banding_bulan(date(2026, 12, 10), 1_020_000), "hampir sama dengan 1-10 Nov")
        self.assertEqual(teks_wa.banding_bulan(date(2026, 12, 10), 3_100_000), "")

    def test_label_batang_dan_persen_kecil(self):
        self.assertEqual([teks_wa._pendek(n) for n in (0, 320_000, 1_200_000, 125_400_000, 1_250_800_000)],
                         ["0", "320rb", "1,2jt", "125jt", "1,3M"])
        self.assertEqual(teks_wa._persen(3_000, 1_000_000), "<1%")
        self.assertEqual(teks_wa._persen(0, 1_000_000), "0%")


if __name__ == "__main__":
    unittest.main()
