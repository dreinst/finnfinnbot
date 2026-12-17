"""Aturan sisa dan proyeksi bulan berjalan (finnfinn/proyeksi.py), plus kasus bersama untuk tes paritas JavaScript.

Tulis ulang berkas kasus sesudah aturan berubah: python -m tests.test_proyeksi --tulis
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta

from finnfinn import db, proyeksi

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "proyeksi.json")


def tx(tanggal, jumlah, jenis="keluar", kategori="Makanan & Minuman", sub="Makan di luar", catatan=""):
    return {"tanggal": tanggal if isinstance(tanggal, str) else tanggal.isoformat(), "jumlah": jumlah, "jenis": jenis,
            "kategori": kategori, "subkategori": sub, "catatan": catatan}


def luaskan(resep):
    """Resep data ringkas → transaksi. Langkah yang sama ada di tests/forecast.mjs supaya berkas kasus tetap kecil.
    ["harian", mulai, sampai, jumlah, opsi], ["bulanan", mulai, sampai, tanggal, jumlah, opsi], ["tx", tanggal, jumlah, opsi]"""
    out = []
    for r in resep:
        if r[0] == "tx":
            out.append(tx(r[1], r[2], **r[3]))
            continue
        d, sampai = date.fromisoformat(r[1]), date.fromisoformat(r[2])
        while d <= sampai:
            if r[0] == "harian" or d.day == r[3]:
                out.append(tx(d, r[3] if r[0] == "harian" else r[4], **r[-1]))
            d += timedelta(1)
    return out


def harian(mulai, sampai, jumlah, **kw):
    return luaskan([["harian", mulai, sampai, jumlah, kw]])


GAJI = {"jenis": "masuk", "kategori": "Gaji", "sub": "Umum"}
LISTRIK = {"kategori": "Tagihan", "sub": "Listrik"}

# data fiktif: nama hanya penanda kasus
R_RINA = [["harian", "2026-08-01", "2026-12-17", 50_000, {}], ["bulanan", "2026-08-01", "2026-12-31", 25, 8_000_000, GAJI],
          ["bulanan", "2026-08-01", "2026-12-31", 20, 400_000, LISTRIK],
          ["tx", "2026-09-14", 12_500_000, {"kategori": "Belanja", "sub": "Elektronik", "catatan": "Laptop baru"}],
          ["tx", "2026-12-24", 600_000, {"catatan": "Makan malam Natal"}]]
R_BIMA = [["harian", "2026-11-14", "2026-12-17", 100_000, {}],
          ["tx", "2026-12-01", 1_200_000, {"kategori": "Rumah Tangga", "sub": "Umum", "catatan": "Bayar kos"}],
          ["tx", "2026-12-01", 5_000_000, GAJI]]
R_CITRA = [["tx", "2026-11-28", 320_000, {"sub": "Groceries"}], ["tx", "2026-11-29", 45_000, {}],
           ["tx", "2026-11-30", 25_000, {}]]
R_DEDI = [["harian", "2026-09-01", "2026-12-17", 100_000, {}], ["tx", "2026-09-01", 3_000_000, GAJI],
          ["tx", "2026-10-01", 3_000_000, GAJI],
          ["tx", "2026-10-10", 85_000_000, {"kategori": "Rumah Tangga", "sub": "Umum", "catatan": "Renovasi rumah"}],
          ["tx", "2026-11-05", 1_250_000_000, {"kategori": "Belanja", "sub": "Elektronik", "catatan": "Beli mobil"}]]
R_KABISAT = [["harian", "2027-11-01", "2028-02-29", 50_000, {}],
             ["tx", "2028-02-29", 290_000, {"kategori": "Lainnya", "sub": "Umum"}]]
R_TAHUN = [["harian", "2026-09-15", "2027-01-01", 70_000, {}],
           ["bulanan", "2026-09-15", "2027-01-31", 31, 31_000, {"kategori": "Lainnya", "sub": "Umum"}]]
RINA, BIMA, CITRA, DEDI, KABISAT, TAHUN = map(luaskan, (R_RINA, R_BIMA, R_CITRA, R_DEDI, R_KABISAT, R_TAHUN))

KASUS = [
    ("rina_rencana_dan_belanja_besar", R_RINA, "2026-12-17", None),
    ("bima_mulai_tengah_bulan", R_BIMA, "2026-12-17", None),
    ("citra_tiga_hari", R_CITRA, "2026-12-17", None),
    ("baru_sepuluh_hari", [["harian", "2026-12-08", "2026-12-17", 40_000, {}]], "2026-12-17", None),
    ("kasar_dua_puluh_hari", [["harian", "2026-11-28", "2026-12-17", 40_000, {}]], "2026-12-17", None),
    ("tepat_empat_belas_hari", [["harian", "2026-12-04", "2026-12-17", 40_000, {}]], "2026-12-17", None),
    ("dedi_mobil_dan_renovasi", R_DEDI, "2026-12-17", None),
    ("kabisat_28_feb", R_KABISAT, "2028-02-28", None),
    ("kabisat_29_feb", R_KABISAT, "2028-02-29", None),
    ("kabisat_1_mar", R_KABISAT, "2028-03-01", None),
    ("tanggal_30_des", R_TAHUN, "2026-12-30", None),
    ("tanggal_31_des", R_TAHUN, "2026-12-31", None),
    ("tahun_baru", R_TAHUN, "2027-01-01", None),
    ("catatan_pertama_lebih_tua", [["harian", "2026-09-01", "2026-12-17", 40_000, {}]], "2026-12-17", "2025-01-01"),
    ("kosong", [], "2026-12-17", None),
]


def hasil_kasus():
    return [{"nama": n, "hari": h, "pertama": p, "resep": r, "hasil": proyeksi.hitung(luaskan(r), h, p)}
            for n, r, h, p in KASUS]


class ProyeksiTest(unittest.TestCase):
    def hitung(self, t, hari, pertama=None):
        return proyeksi.hitung(t, hari, pertama)

    def test_bulat_ke_ribuan(self):
        self.assertEqual([proyeksi.bulat(n) for n in (1499, 1500, -1500, -1499, 0, 886_400)],
                         [1000, 2000, -2000, -1000, 0, 886_000])

    def test_sisa_satu_definisi_dengan_rencana(self):
        r = self.hitung(RINA, "2026-12-17")
        self.assertEqual(r["status"], "normal")
        self.assertEqual(r["masuk"], 8_000_000)  # gaji 25 Des yang sudah dicatat ikut
        self.assertEqual(r["masuk_rencana"], 8_000_000)
        self.assertEqual(r["keluar_rencana"], 1_000_000)  # listrik 20 Des + makan malam 24 Des
        self.assertEqual(r["keluar"], 17 * 50_000 + 1_000_000)
        # listrik punya rencana dan hanya sebulan sekali: tidak dirata-rata; makan tetap dirata-rata walau ada rencana
        self.assertEqual(r["tanpa_rata"], ["Listrik"])
        self.assertEqual(r["rata_harian"], 50_000)
        self.assertEqual(r["estimasi"], 14 * 50_000)
        self.assertEqual(r["perkiraan_keluar"], r["keluar"] + r["estimasi"])
        self.assertEqual(r["sisa"], r["masuk"] - r["perkiraan_keluar"])

    def test_belanja_besar_tidak_dirata_tapi_tetap_realisasi(self):
        r = self.hitung(RINA, "2026-12-17")
        self.assertEqual([b["catatan"] for b in r["belanja_besar"]], ["Laptop baru"])
        sept = self.hitung(RINA, "2026-09-30")
        self.assertEqual(sept["status"], "selesai")
        self.assertEqual(sept["keluar"], 30 * 50_000 + 400_000 + 12_500_000)
        d = self.hitung(DEDI, "2026-12-17")
        self.assertEqual([b["catatan"] for b in d["belanja_besar"]], ["Renovasi rumah", "Beli mobil"])
        self.assertEqual(d["rata_harian"], 100_000)
        self.assertEqual(d["sisa"], -(17 * 100_000 + 14 * 100_000))

    def test_hari_sampel_sejak_catatan_pertama(self):
        r = self.hitung(BIMA, "2026-12-17")
        self.assertEqual(r["hari_data"], 34)
        # 33 hari sampai kemarin, kos 1,2 jt terdeteksi belanja besar: rata-rata tetap 100 rb, bukan dibagi 30 hari
        self.assertEqual(r["rata_harian"], 100_000)
        self.assertEqual(r["sisa"], 5_000_000 - (17 * 100_000 + 1_200_000 + 14 * 100_000))

    def test_ambang_data(self):
        self.assertEqual(self.hitung(CITRA, "2026-12-17")["status"], "kurang")
        self.assertEqual(self.hitung(CITRA, "2026-12-17")["hari_tercatat"], 3)
        baru = self.hitung(harian("2026-12-08", "2026-12-17", 40_000), "2026-12-17")
        self.assertEqual((baru["status"], baru["hari_data"], baru["estimasi"], baru["sisa"]), ("kurang", 10, None, -400_000))
        self.assertEqual(self.hitung(harian("2026-12-04", "2026-12-17", 40_000), "2026-12-17")["status"], "kasar")
        self.assertEqual(self.hitung(harian("2026-11-17", "2026-12-17", 40_000), "2026-12-17")["status"], "normal")
        self.assertEqual(self.hitung(harian("2026-11-18", "2026-12-17", 40_000), "2026-12-17")["status"], "kasar")
        lama = self.hitung(harian("2026-12-08", "2026-12-17", 40_000), "2026-12-17", "2025-01-01")
        self.assertEqual(lama["status"], "normal")

    def test_29_februari_tanggal_31_dan_pergantian_tahun(self):
        self.assertEqual(self.hitung(KABISAT, "2028-02-28")["sisa_hari"], 1)
        feb29 = self.hitung(KABISAT, "2028-02-29")
        self.assertEqual((feb29["status"], feb29["sisa_hari"], feb29["keluar"]), ("selesai", 0, 29 * 50_000 + 290_000))
        mar = self.hitung(KABISAT, "2028-03-01")
        self.assertEqual(mar["sisa_hari"], 30)
        # 290 rb di 29 Feb: kategori Lainnya belum pernah ada dan di atas 5x median harian (250 rb)
        self.assertEqual([b["tanggal"] for b in mar["belanja_besar"]], ["2028-02-29"])
        self.assertEqual(self.hitung(TAHUN, "2026-12-30")["sisa_hari"], 1)
        des31 = self.hitung(TAHUN, "2026-12-31")
        self.assertEqual((des31["status"], des31["sisa"]), ("selesai", -(31 * 70_000 + 31_000)))
        jan1 = self.hitung(TAHUN, "2027-01-01")
        self.assertEqual((jan1["akhir"], jan1["sisa_hari"], jan1["keluar"]), ("2027-01-31", 30, 70_000 + 31_000))
        self.assertEqual(jan1["keluar_rencana"], 31_000)  # tanggal 31 Jan sudah tercatat

    def test_kasus_bersama_sama_dengan_berkas(self):
        with open(FIXTURE) as f:
            simpan = json.load(f)
        self.assertEqual(simpan, hasil_kasus(), "jalankan python -m tests.test_proyeksi --tulis lalu tes JavaScript")


class RingkasanDbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db.init(os.path.join(self.tmp.name, "t.db"))

    def tearDown(self):
        db.close()
        self.tmp.cleanup()

    def test_per_pengguna_dan_catatan_pertama_dari_database(self):
        lain = db.tambah_pengguna("Anggota", "6281200000099", "2026-11-01T09:00:00+07:00")["id"]
        with db.sebagai(db.PEMILIK):
            for t in harian("2026-06-01", "2026-12-17", 30_000):
                db.add_tx(t)
        with db.sebagai(lain):
            for t in CITRA:
                db.add_tx(t)
            self.assertEqual(proyeksi.ringkasan("2026-12-17")["status"], "kurang")
        with db.sebagai(db.PEMILIK):
            r = proyeksi.ringkasan(date(2026, 12, 17))
        self.assertEqual((r["status"], r["hari_data"], r["rata_harian"]), ("normal", 200, 30_000))


if __name__ == "__main__":
    if "--tulis" in sys.argv:
        with open(FIXTURE, "w") as f:
            json.dump(hasil_kasus(), f, ensure_ascii=False, indent=1)
            f.write("\n")
        print("ditulis", FIXTURE)
    else:
        unittest.main()
