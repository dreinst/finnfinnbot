"""Butir 2: draf di server dan perintah chat WhatsApp."""
import itertools
import time
import unittest.mock
from datetime import datetime, timedelta

from finnfinn import config, db, wa, wachat

from .wa_bantu import OWNER, WaBase, event

_ids = itertools.count(1)


class ChatBase(WaBase):
    def say(self, text, quote=None, ts=None):
        mid = f"U{next(_ids):05d}"
        msg = {"extendedTextMessage": {"text": text, "contextInfo": {"stanzaId": quote}}} if quote else {"conversation": text}
        self.post_event(event(mid, text, message=msg, ts=ts))
        return mid

    def last(self):
        return self.waha.sent[-1]["text"]

    def txs(self):
        return [dict(r) for r in db.connect().execute("SELECT * FROM transactions WHERE deleted_at IS NULL ORDER BY id")]


class DrafTest(ChatBase):
    def test_awalan_perintah_dengan_catatan_dan_nominal_jadi_draf_baru(self):
        for teks in ("kopi tuku 38rb", "ganti oli 150rb", "edit video 500rb",
                     "dompet bca baru 200rb", "kategori transportasi 25rb"):
            self.say(teks)
        self.assertEqual([d["jumlah"] for d in reversed(db.list_drafts())],
                         [38000, 150000, 500000, 200000, 25000])
        self.say("edit Rp 40.000")
        self.assertEqual(db.latest_draft()["jumlah"], 40000)

    def test_perintah_mirip_kata_biasa_tidak_mengubah_data(self):
        self.say("kopi 20rb")
        self.say("ok")
        self.say("teh 15rb")
        self.say("siapa")
        self.assertEqual([d["jumlah"] for d in db.list_drafts()], [15000])
        for teks in ("haus", "harus"):
            self.say(teks)
            self.assertEqual([t["jumlah"] for t in self.txs()], [20000])
        self.say("hapus terakhir")
        self.say("kembali")
        self.assertEqual(self.txs(), [])
        self.say("urungkan")
        self.assertEqual([t["jumlah"] for t in self.txs()], [20000])

    def test_dompet_harus_cocok_dengan_nama_yang_dikenal(self):
        self.say("kopi 20rb bca")
        self.say("dompet lipat")
        self.assertEqual(db.latest_draft()["dompet"], "BCA")

    def test_teks_jadi_draf_lalu_ok_disimpan(self):
        sekarang = datetime(2026, 12, 16, 10, 23, tzinfo=config.WIB)
        ts = sekarang.timestamp()
        hari = unittest.mock.patch.object(wachat, "wib", return_value=sekarang)
        hari.start()
        self.addCleanup(hari.stop)
        with unittest.mock.patch.object(wa, "STALE", 10 ** 9):
            mid = self.say("kopi tuku 38rb gopay", ts=ts)
        d = db.list_drafts()[0]
        self.assertEqual((d["jumlah"], d["kategori"], d["subkategori"], d["dompet"], d["catatan"], d["tanggal"], d["waktu"]),
                         (38000, "Makanan & Minuman", "Makan di luar", "GoPay", "Kopi tuku", "2026-12-16", "10:23"))
        self.assertEqual((d["sumber"], d["asal"], d["pesan_id"], d["balasan_id"]), ("teks", "whatsapp", mid, "GF00001"))
        card = self.last()
        baris = card.split("\n")
        self.assertEqual(baris[:4], ["📝 *Draf baru*", "*Rp 38.000* keluar", "🍽 Makanan & Minuman › Makan di luar", "🗒 Kopi tuku"])
        self.assertIn("💳 GoPay · 🕙 hari ini 10.23", baris)
        self.assertIn("*ok* simpan · *batal* buang\n✏️ *ubah 40rb* · *kategori* · *dompet bca*", card)
        self.assertEqual(self.waha.sent[-1]["reply_to"], f"false_{OWNER}@c.us_{mid}")
        self.say("ok")
        self.assertEqual(db.list_drafts(), [])
        tx = self.txs()[0]
        self.assertEqual((tx["jumlah"], tx["asal"], tx["sumber"], tx["dompet"], tx["catatan"]), (38000, "whatsapp", "teks", "GoPay", "Kopi tuku"))
        self.assertTrue(self.last().startswith("✅ *Tersimpan*"))
        self.assertIn("Rp 38.000 keluar · 🍽 Makan di luar\n💳 GoPay · 🕙 hari ini 10.23\n", self.last())
        self.assertTrue(self.last().endswith("Salah? Balas *hapus*."))

    def test_angka_ambigu_dibaca_ribuan(self):
        self.say("makan siang 25")
        self.assertEqual(db.list_drafts()[0]["jumlah"], 25000)
        self.assertIn('"25" kubaca Rp 25.000', self.last())

    def test_kemarin_tanpa_jam(self):
        self.say("kemarin bensin 50rb")
        d = db.list_drafts()[0]
        self.assertEqual(d["tanggal"], (wachat.wib().date() - timedelta(1)).isoformat())
        self.assertEqual((d["waktu"], d["subkategori"]), ("", "BBM"))

    def test_nominal_salah_ketik(self):
        self.say("kopi 999999999999rb")
        self.assertEqual(db.list_drafts(), [])
        self.assertIn("salah ketik", self.last())

    def test_kutip_kartu_atau_pesan_asli(self):
        a = self.say("kopi 20rb")
        card_a = db.list_drafts()[0]["balasan_id"]
        self.say("parkir 5rb")
        self.say("ok", quote=card_a)
        self.assertEqual([t["jumlah"] for t in self.txs()], [20000])
        self.assertEqual([d["jumlah"] for d in db.list_drafts()], [5000])
        self.say("teh 7rb")
        self.say("ok", quote=db.list_drafts()[1]["pesan_id"])  # kutip pesan asli "parkir 5rb"
        self.assertEqual(sorted(t["jumlah"] for t in self.txs()), [5000, 20000])
        self.say("ok", quote=a)  # draf A sudah disimpan
        self.assertIn("sudah disimpan atau dibuang", self.last())
        self.assertEqual(len(self.txs()), 2)

    def test_kartu_lama_tetap_menunjuk_draf_yang_sama(self):
        self.say("kopi 20rb")
        first = db.list_drafts()[0]["balasan_id"]
        self.say("ubah 25rb")
        self.say("teh 5rb")
        self.say("batal", quote=first)
        self.assertEqual([d["jumlah"] for d in db.list_drafts()], [5000])

    def test_kategori_belum_ketemu_ok_ditolak_lalu_pilih_nomor(self):
        self.say("sesuatu 50rb")
        self.assertIn("Kategori belum ketemu", self.last())
        self.say("ok")
        self.assertEqual(self.txs(), [])
        self.assertTrue(self.last().startswith("🏷 *Pilih kategori dulu*, balas nomornya\n🍽 1 Makan di luar · 2 Groceries\n"))
        self.say("5")  # 5. Transportasi › Parkir
        self.assertEqual(db.list_drafts()[0]["subkategori"], "Parkir")
        self.say("oke")
        self.assertEqual(self.txs()[0]["kategori"], "Transportasi")

    def test_kategori_dengan_nama_dan_daftar_sempit(self):
        self.say("sesuatu 50rb")
        self.say("kategori transportasi")
        self.assertEqual(self.last().split("\n")[1:-1], ["🚗 1 BBM · 2 Ojek-Taxi · 3 Parkir"])
        self.say("ojek-taxi")
        self.assertEqual(db.list_drafts()[0]["subkategori"], "Ojek-Taxi")
        self.say("kategori listrk")  # salah ketik ringan
        self.assertEqual(db.list_drafts()[0]["subkategori"], "Listrik")
        self.say("kategori")
        self.say("99")
        self.assertIn("Pilih nomor 1 sampai", self.last())

    def test_masuk_keluar_ubah_dompet(self):
        self.say("kopi 20rb")
        self.say("masuk")
        d = db.list_drafts()[0]
        self.assertEqual((d["jenis"], d["kategori"]), ("masuk", "Lainnya"))
        self.say("keluar")
        self.assertEqual(db.list_drafts()[0]["subkategori"], "Makan di luar")
        self.say("ubah 40")
        self.assertEqual(db.list_drafts()[0]["jumlah"], 40000)
        self.assertIn('"40" kubaca Rp 40.000', self.last())
        self.say("ubah 1,5jt")
        self.assertEqual(db.list_drafts()[0]["jumlah"], 1_500_000)
        self.say("dompet bca")
        self.assertEqual(db.list_drafts()[0]["dompet"], "BCA")
        db.add_tx({"jenis": "keluar", "jumlah": 1000, "kategori": "Lainnya", "subkategori": "Umum",
                   "tanggal": "2026-12-01", "dompet": "BCA Pribadi"})
        self.say("dompet BCA Pribadi")
        self.assertEqual(db.list_drafts()[0]["dompet"], "BCA Pribadi")
        self.say("dompet kosong")
        self.assertEqual(db.list_drafts()[0]["dompet"], "")

    def test_batal_dan_salah_ketik(self):
        self.say("kopi 20rb")
        self.say("btal")
        self.assertEqual(len(db.list_drafts()), 1)
        self.say("batal")
        self.assertEqual(db.list_drafts(), [])
        self.assertIn("Draf dibuang", self.last())
        self.say("kopi 5rb")
        self.say("Simpn!")
        self.assertEqual(self.txs(), [])
        self.say("Simpan!")
        self.assertEqual(len(self.txs()), 1)
        self.say("ok")
        self.assertIn("Tidak ada draf", self.last())

    def test_ok_semua_lewati_yang_belum_lengkap(self):
        self.say("kopi 20rb")
        self.say("sesuatu 10rb")
        self.say("gaji 5jt")
        self.say("ok semua")
        self.assertEqual(sorted(t["jumlah"] for t in self.txs()), [20000, 5_000_000])
        self.assertEqual(len(db.list_drafts()), 1)
        self.assertIn("2 draf tersimpan", self.last())
        self.assertIn("1 draf belum lengkap", self.last())

    def test_daftar_draf(self):
        self.say("kopi 20rb")
        self.say("sesuatu 10rb")
        self.say("draf")
        self.assertIn("2 draf menunggu", self.last())
        self.assertIn("belum ada kategori", self.last())

    def test_hapus_dan_urungkan(self):
        db.add_tx({"jenis": "keluar", "jumlah": 1000, "kategori": "Lainnya", "subkategori": "Umum", "tanggal": "2026-12-01"})
        self.say("hapus")
        self.assertIn("Belum ada catatan dari WhatsApp", self.last())
        self.say("kopi 20rb")
        self.say("ok")
        self.say("hapus")
        self.assertEqual([t["jumlah"] for t in self.txs()], [1000])
        self.assertIn("Dipindah ke Sampah", self.last())
        self.say("urungkan")
        self.assertEqual(sorted(t["jumlah"] for t in self.txs()), [1000, 20000])

    def test_laporan_format_whatsapp_tanpa_tanda_pisah(self):
        self.say("kopi 20rb")
        self.say("ok")
        for cmd in ("laporan", "minggu ini", "bulan ini", "menu"):
            self.say(cmd)
        texts = self.waha.texts()
        self.assertIn("*Laporan ", texts[-4])
        self.assertIn("```", texts[-3])
        self.assertIn("```", texts[-2])
        self.assertNotIn("/budgetbaru", texts[-2])
        self.assertTrue(texts[-1].startswith("📒 *Cara pakai Gufinn*"))
        for text in texts:
            self.assertNotIn("—", text)
            self.assertNotIn("–", text)
            self.assertNotIn("<b>", text)

    def test_petunjuk_paling_sering_sekali_per_10_menit(self):
        self.say("halo")
        self.say("apa kabar")
        self.assertEqual(len(self.waha.sent), 1)
        self.assertIn("belum menemukan nominalnya", self.last())
        db.meta_set("wa_petunjuk_at", str(time.time() - 601))
        self.say("halo lagi")
        self.assertEqual(len(self.waha.sent), 2)

    def test_dompet_dana_hanya_di_akhir_atau_sesudah_kata_sambung(self):
        self.say("dana darurat 500rb")
        self.say("pulsa 50rb pakai dana")
        self.say("token listrik 100rb dana")
        self.assertEqual([d["dompet"] for d in reversed(db.list_drafts())], ["", "DANA", "DANA"])
        self.assertEqual(db.list_drafts()[1]["catatan"], "Pulsa")

    def test_dompet_yang_sudah_ada_dikenali(self):
        db.add_tx({"jenis": "keluar", "jumlah": 1000, "kategori": "Lainnya", "subkategori": "Umum", "tanggal": "2026-12-01",
                   "dompet": "Kartu Kredit"})
        self.say("sepatu 300rb kartu kredit")
        d = db.list_drafts()[0]
        self.assertEqual((d["dompet"], d["catatan"]), ("Kartu Kredit", "Sepatu"))

    def test_draf_bertahan_di_database(self):
        self.say("kopi 20rb")
        db.close()
        self.assertEqual(len(db.list_drafts()), 1)
        self.say("ok")
        self.assertEqual(len(self.txs()), 1)
