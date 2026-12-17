"""Teks chat WhatsApp: alias dompet, peringatan nominal, catatan, daftar kategori, laporan."""
import itertools
import os
import unittest
import unittest.mock
from datetime import date, datetime, timedelta

from finnfinn import config, db, ocr, report, stt, teks_wa, wa, wachat

from .test_wachat import ChatBase
from .wa_bantu import event

_ids = itertools.count(1)


class SuaraBase(ChatBase):
    def voice(self, teks):
        self.waha.files["gufinn/suara.oga"] = b"OggS"
        with unittest.mock.patch.object(stt, "run", return_value={"teks": teks, "detik": 6}):
            self.post_event(event(f"S{next(_ids):05d}", "", message={"audioMessage": {"seconds": 6, "PTT": True}},
                                  hasMedia=True, media={"url": "http://localhost:3000/api/files/gufinn/suara.oga",
                                                        "mimetype": "audio/ogg"}))

    def riwayat(self, jumlah, kategori="Makanan & Minuman", sub="Makan di luar", n=4, **lain):
        for i in range(n):
            db.add_tx({"jenis": "keluar", "jumlah": jumlah, "kategori": kategori, "subkategori": sub,
                       "tanggal": (wachat.hari_ini() - timedelta(i + 1)).isoformat(), **lain})


class DompetTest(ChatBase):
    def test_alias_dikenali(self):
        for teks, nama in (("kopi 20rb gope", "GoPay"), ("kopi 20rb go pay", "GoPay"), ("kopi 20rb go-pay", "GoPay"),
                           ("kopi 20rb pakai shopee pay", "ShopeePay"), ("kopi 20rb be ce a", "BCA"),
                           (stt.angka_dari_kata("Kopi dua puluh ribu pakai gopai"), "GoPay"),
                           ("kopi 20rb bayar kontan", "Tunai"), ("kopi 20rb blu", "blu"),
                           ("kopi 20rb bank jago", "Jago"), ("kopi 20rb livin mandiri", "Mandiri")):
            dompet, sisa = wachat.cari_dompet(teks)
            self.assertEqual(dompet, nama, teks)
            self.assertIn(sisa.lower(), ("kopi 20rb", "kopi 20000"), teks)

    def test_kata_biasa_bukan_dompet(self):
        for teks in ("parkir gopek", "dana darurat 500rb", "les mandiri 300rb", "jago masak 50rb",
                     "belanja shopee 120rb", "cashback 5rb"):
            self.assertEqual(wachat.cari_dompet(teks), ("", teks), teks)

    def test_dompet_gope_lewat_webhook(self):
        self.say("kopi 20rb")
        self.say("dompet gope")
        self.assertEqual(db.latest_draft()["dompet"], "GoPay")

    def test_nama_di_database_dipakai_apa_adanya(self):
        db.add_tx({"jenis": "keluar", "jumlah": 1000, "kategori": "Lainnya", "subkategori": "Umum",
                   "tanggal": "2026-12-01", "dompet": "gopay"})
        self.assertEqual(wachat.cari_dompet("kopi 5rb gope")[0], "gopay")


class AngkaGabunganTest(unittest.TestCase):
    def test_pengali_berulang_dipecah(self):
        for ucapan, hasil in (("dua puluh lima ribu dua ribu", "25000 2000"),
                              ("satu juta dua ratus ribu", "1200000"),
                              ("kopi seribu dua ribu", "kopi 1000 2000")):
            self.assertEqual(stt.angka_dari_kata(ucapan), hasil)


class PeringatanTest(SuaraBase):
    def setUp(self):
        super().setUp()
        self.riwayat(47000)

    def kartu(self, ucapan):
        self.voice(ucapan)
        return self.last()

    def test_lima_bentuk_transkrip(self):
        self.assertNotIn("⚠️", self.kartu("kopi tiga puluh delapan ribu"))
        for ucapan in ("kopi 30 delapan ribu", "kopi tiga puluh 8 ribu"):
            # median hanya jadi saran kalau nominalnya janggal; di sini yang benar kemungkinan 38rb, bukan 47rb
            self.assertIn("⚠️ Ada 2 angka: 30 dan 8.000. Kupakai *Rp 8.000*.\nKalau salah, balas *ubah* dan nominalnya.",
                          self.kartu(ucapan))
        self.assertIn("⚠️ *Rp 3.088.000* untuk Makan di luar? Biasanya sekitar Rp 47.000.\nKalau salah, balas *ubah 47rb*.",
                      self.kartu("kopi 3088 ribu"))
        self.assertIn("⚠️ *Rp 3.088* untuk Makan di luar?", self.kartu("kopi tiga ribu delapan puluh delapan"))
        self.assertIn("⚠️ Ada 2 angka: 25.000 dan 2.000. Kupakai *Rp 25.000*.",
                      self.kartu("kopi dua puluh lima ribu dua ribu"))

    def test_tanpa_riwayat_nominal_besar_dari_suara(self):
        kartu = self.kartu("bensin dua juta")
        self.assertIn("⚠️ Nominal dari suara cukup besar. Cek lagi sebelum *ok*.\nKalau salah, balas *ubah* dan nominalnya.", kartu)

    def test_teks_janggal_dan_biasa(self):
        self.riwayat(150000, "Transportasi", "BBM")
        self.say("bensin 9jt")
        self.assertIn("⚠️ *Rp 9.000.000* untuk BBM? Biasanya sekitar Rp 150.000.\nKalau salah, balas *ubah 150rb*.", self.last())
        self.say("ok")  # peringatan tidak menghalangi
        self.assertIn("*Tersimpan*", self.last())
        self.say("kopi 38rb")
        self.assertNotIn("⚠️", self.last())

    def test_ubah_nominal_menghapus_peringatan(self):
        self.voice("kopi 3088 ribu")
        self.say("ubah 47rb")
        self.assertNotIn("⚠️", self.last())


class AngkaWajarTest(SuaraBase):
    """Jumlah barang, jam, tahun, dan nomor HP di samping nominal bersatuan bukan alasan untuk memperingatkan."""

    def test_kalimat_wajar_tanpa_peringatan_dua_angka(self):
        self.riwayat(47000)
        for teks, jumlah in (("beli 2 kopi 50rb", 50000), ("3 porsi 45rb", 45000), ("parkir 2 jam 10rb", 10000),
                             ("iuran 2026 150rb", 150000), ("pulsa 081 50rb", 50000),
                             ("pulsa 081234567890 50rb", 50000), ("kopi 25000 2 gelas", 25000),
                             ("beli 3 100rb", 100000), ("iuran 2026 150000", 150000)):
            self.say(teks)
            self.assertEqual(db.latest_draft()["jumlah"], jumlah, teks)
            self.assertNotIn("angka:", self.last(), teks)
            self.assertNotIn("ubah 46rb", self.last(), teks)

    def test_dua_nominal_bersatuan_tetap_diperingatkan(self):
        self.say("kopi 20rb roti 15rb")
        self.assertIn("⚠️ Ada 2 angka: 20.000 dan 15.000. Kupakai *Rp 20.000*.", self.last())
        self.say("parkir 2000 kopi 15rb")
        self.assertIn("⚠️ Ada 2 angka: 2.000 dan 15.000.", self.last())
        self.say("gaji 7500000 bonus 500rb")
        self.assertIn("⚠️ Ada 2 angka", self.last())

class KategoriAngkaTest(SuaraBase):
    def test_kategori_ikut_nominal_yang_dipakai(self):
        self.say("parkir 5rb sama bensin 50rb")
        self.assertEqual(db.latest_draft()["subkategori"], "Parkir")
        self.voice("Parkir lima ribu sama bensin lima puluh ribu")
        d = db.latest_draft()
        self.assertEqual((d["jumlah"], d["subkategori"], d["catatan"]), (5000, "Parkir", "Parkir"))
        self.assertIn("⚠️ Ada 2 angka: 5.000 dan 50.000. Kupakai *Rp 5.000*.\n"
                      "Kalau salah, balas *ubah 50rb*. Yang satu lagi kirim sebagai catatan baru.", self.last())

    def test_tanpa_kata_kunci_di_potongan_cari_di_seluruh_teks(self):
        for teks, sub in (("25rb makan siang", "Makan di luar"), ("beli 2 kopi 50rb", "Makan di luar"),
                          ("30 8 ribu kopi", "Makan di luar")):
            self.say(teks)
            self.assertEqual(db.latest_draft()["subkategori"], sub, teks)


PANJANG = ("Oke jadi tadi siang aku beli kopi di Tuku yang dekat kantor itu harganya tiga puluh delapan ribu terus "
           "bayarnya pakai GoPay ya, sekalian tadi juga ketemu teman lama terus ngobrol lumayan lama sampai sore "
           "jadi lupa nyatet, padahal tadi sudah niat mau langsung catat begitu selesai bayar di kasir karena takut "
           "lupa seperti kemarin waktu beli bensin di jalan pulang dari rumah teman")


class CatatanSuaraTest(SuaraBase):
    def test_transkrip_panjang(self):
        self.voice(PANJANG)
        d, kartu = db.latest_draft(), self.last()
        self.assertEqual(d["bukti"], PANJANG)
        self.assertLessEqual(len(d["catatan"]), 60)
        self.assertTrue(d["catatan"].startswith("Siang aku beli kopi"), d["catatan"])
        self.assertTrue(d["catatan"].endswith("…"))
        self.assertIn(d["catatan"][:-1].split()[-1], PANJANG.split())  # tidak terpotong di tengah kata
        self.assertIn('🎧 _"…dekat kantor itu harganya tiga puluh delapan ribu terus bayarnya pakai…"_', kartu)
        self.assertLessEqual(len(kartu), 400)
        self.assertEqual(kartu.count("harganya tiga puluh"), 1)

    def test_catatan_teks_dipotong_di_batas_kata_dan_tanpa_sambungan(self):
        self.say("makan " + "enak " * 30 + "50rb")
        catatan = db.latest_draft()["catatan"]
        self.assertLessEqual(len(catatan), 80)
        self.assertTrue(catatan.endswith("enak…"), catatan)
        self.say("kopi 20rb bayar")
        self.assertEqual(db.latest_draft()["catatan"], "Kopi")


class DaftarKategoriTest(ChatBase):
    def test_daftar_bawaan_ringkas(self):
        self.say("sesuatu 50rb")
        self.say("kategori")
        self.assertEqual(self.last(), "\n".join([
            "🏷 *Pilih kategori*, balas nomornya",
            "🍽 1 Makan di luar · 2 Groceries",
            "🚗 3 BBM · 4 Ojek-Taxi · 5 Parkir",
            "🧾 6 Listrik · 7 Internet · 8 Pulsa",
            "🛍 9 Pakaian · 10 Elektronik",
            "💊 11 Kesehatan · 🎬 12 Hiburan",
            "📚 13 Pendidikan · 🏠 14 Rumah Tangga",
            "🏷 15 Lainnya",
            "Atau ketik namanya, misalnya *parkir*."]))
        self.say("masuk")
        self.say("kategori")
        self.assertIn("\n💼 1 Gaji · 🎁 2 Bonus\n📈 3 Investasi · 🏷 4 Lainnya\n", self.last())

    def test_subkategori_kembar_disebut_kategorinya(self):
        leaves = [{"jenis": "keluar", "kategori": k, "subkategori": s} for k, s in
                  (("Belanja", "Online"), ("Tagihan", "Online"))]
        self.assertEqual(teks_wa.daftar_kategori(leaves, "x").split("\n")[1:3],
                         ["🛍 1 Online (Belanja)", "🧾 2 Online (Tagihan)"])


class HapusTest(ChatBase):
    def test_draf_lebih_baru_tidak_menghapus_catatan(self):
        self.say("parkir 5rb")
        self.say("ok")
        self.say("roti 12rb")
        self.say("hapus")
        self.assertEqual([t["jumlah"] for t in self.txs()], [5000])
        self.assertEqual(self.last(), "Mau hapus yang mana?\n• Draf Rp 12.000 · Roti, balas *batal*\n"
                                      "• Catatan tersimpan Rp 5.000 · Parkir, balas *hapus terakhir*")
        self.say("hapus terakhir")
        self.assertEqual(self.txs(), [])
        self.assertEqual(len(db.list_drafts()), 1)

    def test_hapus_membalas_kartu_membuang_draf_itu(self):
        self.say("parkir 5rb")
        self.say("ok")
        self.say("roti 12rb")
        self.say("hapus", quote=db.latest_draft()["balasan_id"])
        self.assertEqual(db.list_drafts(), [])
        self.assertEqual([t["jumlah"] for t in self.txs()], [5000])
        self.assertIn("Draf dibuang", self.last())


class AngkaSajaTest(SuaraBase):
    def test_angka_sesudah_daftar_draf_tidak_memilih_kategori(self):
        self.say("sesuatu 50rb")
        self.say("kategori")
        self.say("draf")
        self.say("2")
        self.assertTrue(self.last().startswith("Angka saja belum cukup."), self.last())
        self.assertEqual(db.latest_draft()["kategori"], "")

    def test_balasan_lain_dan_suara_menutup_daftar(self):
        for tutup in (lambda: self.say("kopi 5rb"), lambda: self.voice("halo apa kabar")):
            self.say("sesuatu 50rb")
            self.say("kategori")
            tutup()
            self.say("2")
            self.assertIn("Angka saja", self.last())

    def test_nomor_di_luar_daftar_masih_bisa_diulang(self):
        self.say("sesuatu 50rb")
        self.say("kategori")
        self.say("99")
        self.say("5")
        self.assertEqual(db.latest_draft()["subkategori"], "Parkir")

    def test_daftar_kedaluwarsa(self):
        self.say("sesuatu 50rb")
        self.say("kategori")
        with unittest.mock.patch.object(wachat, "PICK_TTL", -1):
            self.say("2")
        self.assertIn("kedaluwarsa", self.last())


class DompetTakDikenalTest(ChatBase):
    def test_dijawab_bukan_diam(self):
        for jumlah, dompet in ((1000, "GoPay"), (2000, "BCA"), (3000, "Tunai")):
            db.add_tx({"jenis": "keluar", "jumlah": jumlah, "kategori": "Lainnya", "subkategori": "Umum",
                       "tanggal": "2026-12-01", "dompet": dompet})
        self.say("halo")  # petunjuk baru saja terkirim, tidak boleh membuat perintah dompet diam
        self.say("kopi 20rb")
        self.say("dompet lipat")
        self.assertEqual(self.last(), "💳 Dompet \"lipat\" belum kukenal.\nYang pernah dipakai: BCA, GoPay, Tunai.\n"
                                      "Lainnya: OVO, DANA, ShopeePay, BRI, BNI, Mandiri.\n"
                                      "Contoh: *dompet gopay*. Kosongkan: *dompet kosong*.")
        self.assertEqual(db.latest_draft()["dompet"], "")


class TanggalLainTest(ChatBase):
    def setUp(self):
        super().setUp()
        sekarang = datetime(2026, 12, 16, 20, 0, tzinfo=config.WIB)
        patch = unittest.mock.patch.object(wachat, "wib", return_value=sekarang)
        patch.start()
        self.addCleanup(patch.stop)

    def struk(self):
        with open(os.path.join(os.path.dirname(__file__), "fixtures", "receipts", "01.txt")) as f:
            baris = [x.rstrip("\n") for x in f]
        self.waha.files["gufinn/struk.jpg"] = b"\xff\xd8struk"
        with unittest.mock.patch.object(ocr, "run", return_value=baris):
            self.post_event(event(f"T{next(_ids):05d}", "", message={"imageMessage": {"caption": ""}}, hasMedia=True,
                                  media={"url": "http://localhost:3000/api/files/gufinn/struk.jpg",
                                         "mimetype": "image/jpeg"}))

    def test_struk_lama_terlihat_di_kartu_dan_sesudah_disimpan(self):
        self.struk()
        self.assertIn("📅 Min, 6 Sep", self.last())
        self.assertIn("⚠️ Tanggal struk 6 Sep, 101 hari lalu.\nDicatat di tanggal itu, bukan hari ini. "
                      "Kalau salah, ubah tanggalnya di web.", self.last())
        self.say("ok")
        teks = self.last()
        self.assertTrue(teks.startswith("✅ *Tersimpan di Min, 6 Sep*\n"), teks)
        self.assertIn("September keluar jadi *Rp 87.500*\nBukan hari ini, jadi total hari ini tidak berubah.", teks)
        self.assertNotIn("Hari ini keluar", teks)
        self.say("hapus")
        self.assertIn("⚠️ Ini catatan Min, 6 Sep.\nSeptember keluar jadi Rp 0", self.last())

    def test_peringatan_menurut_jarak(self):
        hari = date(2026, 12, 16)
        self.assertEqual(teks_wa.peringatan_tanggal("2026-12-16", hari), [])
        for tanggal, sebut in (("2026-12-15", "kemarin"), ("2026-12-06", "Min, 6 Des"),
                               ("2025-12-06", "6 Des 2025, 375 hari lalu")):
            self.assertEqual(teks_wa.peringatan_tanggal(tanggal, hari)[0], f"⚠️ Tanggal struk {sebut}.")


class LaporanTest(ChatBase):
    def tx(self, tanggal, jumlah, jenis="keluar", kategori="Makanan & Minuman", sub="Makan di luar", dompet=""):
        db.add_tx({"jenis": jenis, "jumlah": jumlah, "kategori": kategori, "subkategori": sub, "tanggal": tanggal,
                   "dompet": dompet})

    def test_minggu_ini_dibanding_rentang_yang_sama(self):
        self.tx("2026-12-07", 100000)
        # pengguna baru (data pembanding baru 3 hari): tanpa perbandingan
        self.assertNotIn("minggu lalu", teks_wa.mingguan(date(2026, 12, 14), date(2026, 12, 16)))
        self.tx("2026-11-20", 50000)
        for tanggal, jumlah in ( ("2026-12-09", 179000), ("2026-12-12", 900000),
                                ("2026-12-14", 37000), ("2026-12-16", 239000)):
            self.tx(tanggal, jumlah)
        teks = teks_wa.mingguan(date(2026, 12, 14), date(2026, 12, 16))
        self.assertIn("📆 *Minggu ini, 14-16 Des*\nKeluar *Rp 276.000*\n"
                      "Hampir sama dengan Sen-Rab minggu lalu (Rp 279.000)", teks)
        self.assertNotIn("Kam", teks)
        self.assertNotIn("🎯", teks)
        self.assertNotIn("Masuk", teks)
        penuh = teks_wa.mingguan(date(2026, 12, 7), date(2026, 12, 13), terjadwal=True)
        self.assertIn("📆 *Laporan mingguan, 7-13 Des*", penuh)
        self.assertIn("\nMin ", penuh)

    def test_bulan_berjalan(self):
        self.tx("2026-11-10", 1_000_000)
        self.tx("2026-11-25", 5_000_000)
        self.tx("2026-12-06", 495000, dompet="GoPay")
        self.tx("2026-12-15", 1_505_000)
        self.tx("2026-12-01", 9_500_000, "masuk", "Gaji", "Umum", "BCA")
        teks = teks_wa.bulanan(2026, 12, date(2026, 12, 16))
        # bulan berjalan: tanpa "Sisa" mentah; perbandingan disembunyikan karena data pembanding (1-16 Nov) baru 7 hari
        self.assertIn("🗓 *Desember 2026, sampai tgl 16*\nMasuk Rp 9.500.000\nKeluar *Rp 2.000.000*\n"
                      "Rata-rata keluar Rp 125.000 per hari\n", teks)
        self.assertNotIn("lebih boros", teks)
        self.assertIn("*Perkiraan akhir bulan*\nBelum cukup data (baru 5 hari)\nSisa tercatat Rp 7.500.000", teks)
        self.assertIn("15-16", teks)
        self.assertNotIn("22-28", teks)
        self.assertIn("*Keluar per dompet*\n💳 tanpa dompet Rp 1.505.000\nGoPay Rp 495.000", teks)
        self.assertNotIn("🎯", teks)
        self.assertNotIn("saldo", teks.lower())
        penuh = teks_wa.bulanan(2026, 11)
        self.assertIn("🗓 *Laporan bulanan, November 2026*", penuh)
        self.assertIn("29-30", penuh)

    def test_rentang_pembanding_akhir_bulan(self):
        self.assertEqual(teks_wa.rentang_lalu(date(2027, 3, 1), date(2027, 3, 31)), (date(2027, 2, 1), date(2027, 2, 28)))
        self.assertEqual(teks_wa.rentang_lalu(date(2026, 11, 1), date(2026, 11, 30), penuh=True),
                         (date(2026, 10, 1), date(2026, 10, 31)))

    def test_harian_dan_anggaran(self):
        self.tx("2026-12-16", 203000)
        self.assertNotIn("🎯", teks_wa.harian(date(2026, 12, 16)))
        db.meta_set("budget_bulanan", "6000000")
        teks = teks_wa.harian(date(2026, 12, 16))
        self.assertIn("🌙 *Laporan Rabu, 16 Des*\nKeluar *Rp 203.000* · 1 catatan", teks)
        # laporan terjadwal (23.00): hari ini sudah lewat, sisa 15 hari mulai besok
        self.assertIn("🎯 Anggaran sisa Rp 5.797.000\nKira-kira Rp 386.000 per hari, 15 hari lagi", teks)
        pagi = teks_wa.harian(date(2026, 12, 16), 8)
        self.assertIn("Kira-kira Rp 362.000 per hari, 16 hari lagi termasuk hari ini", pagi)
        self.assertIn("15 hari lagi\n", teks_wa.harian(date(2026, 12, 16), 20))
        db.meta_set("budget_bulanan", "100000")
        self.assertIn("🎯 Anggaran lewat Rp 103.000", teks_wa.harian(date(2026, 12, 16)))
        self.assertIn("Hari ini belum ada catatan.", teks_wa.harian(date(2026, 12, 19)))


class PeringatanSistemTest(ChatBase):
    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, report, "_alert_at", report._alert_at)
        report._alert_at = None

    def test_pesan_gagal_menyebut_jam_dan_tanpa_isi_galat(self):
        with unittest.mock.patch.object(wachat, "draf_dari_teks", side_effect=KeyError("isi privat")):
            self.say("kopi 20rb")
        self.assertRegex(self.last(), r"^⚠️ Pesanmu jam \d\d\.\d\d belum bisa kuproses\. Kirim ulang ya\.\n_Kode: KeyError_$")

    def test_tautan_masuk_gagal(self):
        def gagal():
            raise KeyError("x")
        wa.enqueue_job(gagal, "tautan masuk web")
        wa.wait_idle()
        self.assertEqual(self.last(), teks_wa.TAUTAN_GAGAL)

    def test_laporan_gagal(self):
        report.alert_error(ValueError("isi privat"))
        self.assertEqual(self.last(), "⚠️ Laporan otomatis gagal disiapkan (ValueError). Aku coba lagi nanti.")

    def test_pengingat_piutang_memuat_catatan_dan_yang_lewat(self):
        teks = teks_wa.piutang_jatuh_tempo([{"debtor": "Budi", "amount": 700000, "paid": 200000,
                                             "note": "pinjam buat servis motor"}], 2, "https://contoh.test/gufinn#piutang")
        self.assertEqual(teks, "🔔 *Piutang jatuh tempo hari ini*\n• Budi · sisa Rp 500.000\n  _pinjam buat servis motor_\n"
                               "Masih ada 2 piutang yang sudah lewat jatuh tempo.\n"
                               "Lihat di web: https://contoh.test/gufinn#piutang")


# Kalimat yang dipakai persis dari rancangan teks dan memang lebih panjang dari 38 karakter.
KALIMAT_PANJANG = ("Kirim teks, foto struk", "Balas kartu draf tertentu", "*hapus terakhir* catatan", "📈 Naik paling banyak",
                   "Ada yang terlewat?", "Kira-kira ", "🔥 Hari paling boros", "Bisa dikembalikan 30 hari",
                   "🍽 Makanan & Minuman Rp", "Selamat tahun baru!")


class BentukPesanTest(ChatBase):
    def semua_pesan(self):
        hari = wachat.hari_ini()
        db.meta_set("budget_bulanan", "6000000")
        for i in range(1, 25):
            db.add_tx({"jenis": "keluar", "jumlah": 35000 + i * 1000, "kategori": "Makanan & Minuman",
                       "subkategori": "Makan di luar", "catatan": "Makan siang",
                       "tanggal": (hari - timedelta(i)).isoformat(), "dompet": "GoPay"})
        for teks in ("kopi 38rb gopay", "ok", "kopi 20rb", "kategori", "draf", "gaji 7,5jt bca", "ok", "menu", "laporan",
                     "minggu ini", "bulan ini", "hapus terakhir", "urungkan", "batal", "halo"):
            self.say(teks)
        return self.waha.texts()

    def test_lebar_baris_dan_tanpa_tanda_pisah_panjang(self):
        pesan = self.semua_pesan()
        pesan.append(teks_wa.tahunan(wachat.hari_ini().year))
        for teks in pesan:
            self.assertNotIn("—", teks)
            self.assertNotIn("–", teks)
            for baris in teks.split("\n"):
                if baris.startswith(KALIMAT_PANJANG) or "://" in baris or "minggu lalu (" in baris:
                    continue
                self.assertLessEqual(len(baris.replace("*", "").replace("_", "").replace("```", "")), 38, baris)

    def test_tersimpan_pemasukan_menyebut_masuk_bulan_ini(self):
        self.say("gaji 7,5jt bca")
        self.say("ok")
        bulan = teks_wa.BULAN_FULL[wachat.hari_ini().month - 1]
        self.assertIn(f"Rp 7.500.000 masuk · 💼 Gaji\n💳 BCA · ", self.last())
        self.assertIn(f"{bulan} masuk *Rp 7.500.000*\n{bulan} keluar Rp 0\nSisa tercatat Rp 7.500.000", self.last())
