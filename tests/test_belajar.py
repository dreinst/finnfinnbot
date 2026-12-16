"""Belajar per orang: kategori dan dompet dari draf yang dikoreksi, penggantian kata, lupakan, dan tanpa kebocoran."""
import itertools
import unittest.mock

from finnfinn import belajar, db, ocr, orang, stt, wa, wachat

from .test_wachat import ChatBase
from .wa_bantu import ORIGIN, OWNER, event

_ids = itertools.count(1)
LAIN = "6281111111111"


class BelajarBase(ChatBase):
    def kirim(self, message, text="", nomor=OWNER, **payload):
        self.post_event(event(f"B{next(_ids):05d}", text, frm=nomor + "@c.us", message=message, **payload))

    def chat(self, text, nomor=OWNER):
        self.kirim({"conversation": text}, text, nomor)
        return self.last()

    def suara(self, teks, nomor=OWNER):
        self.waha.files["gufinn/suara.oga"] = b"OggS"
        with unittest.mock.patch.object(stt, "run", return_value={"teks": teks, "detik": 3}) as self.stt_run:
            self.kirim({"audioMessage": {"seconds": 3, "PTT": True}}, "", nomor, hasMedia=True,
                       media={"url": "http://localhost:3000/api/files/gufinn/suara.oga", "mimetype": "audio/ogg"})
        return self.last()

    def foto(self, baris, nomor=OWNER):
        self.waha.files["gufinn/struk.jpg"] = b"\xff\xd8struk"
        with unittest.mock.patch.object(ocr, "run", return_value=baris):
            self.kirim({"imageMessage": {"caption": ""}}, "", nomor, hasMedia=True,
                       media={"url": "http://localhost:3000/api/files/gufinn/struk.jpg", "mimetype": "image/jpeg"})
        return self.last()

    def draf(self):
        d = db.latest_draft()
        return d["catatan"], d["subkategori"], d["dompet"]

    def koreksi(self, sumber="suara"):
        return {r["salah"]: r["benar"] for r in db.daftar_koreksi(sumber)}


class KebiasaanTest(BelajarBase):
    def test_kategori_dan_dompet_diingat_sesudah_disimpan(self):
        self.suara("beli cilok lima ribu")
        self.assertEqual(self.draf(), ("Beli cilok", "", ""))
        self.chat("kategori makan di luar")
        self.chat("dompet gopay")
        self.assertEqual(db.daftar_kebiasaan(), [])  # belum disimpan, belum belajar
        self.chat("ok")
        balasan = self.chat("cilok 7rb")
        self.assertEqual(self.draf(), ("Cilok", "Makan di luar", "GoPay"))
        self.assertIn("ℹ️ Kategori dari kebiasaanmu.\nℹ️ Dompet dari kebiasaanmu.\nJangan diingat? *lupakan cilok*", balasan)
        self.chat("cilok 8rb bca")  # dompet yang disebut tetap menang
        self.assertEqual(self.draf(), ("Cilok", "Makan di luar", "BCA"))
        self.assertNotIn("Dompet dari", self.last())

    def test_tanpa_perubahan_atau_dibuang_tidak_belajar(self):
        self.chat("kopi 20rb gopay")
        self.chat("ok")
        self.chat("seblak 10rb")
        self.chat("dompet ovo")
        self.chat("batal")
        self.assertEqual(db.daftar_kebiasaan(), [])
        self.assertEqual(db.connect().execute("SELECT COUNT(*) FROM draf_ubahan").fetchone()[0], 0)

    def test_balik_jenis_tidak_mengajarkan_kategori_tebakan(self):
        self.chat("seblak 10rb")
        self.chat("kategori makan di luar")
        self.chat("masuk")
        self.chat("ok")
        self.assertEqual(db.daftar_kebiasaan(), [])

    def test_ok_semua_ikut_belajar(self):
        self.chat("seblak 10rb")
        self.chat("kategori makan di luar")
        self.chat("ok semua")
        self.assertEqual([(r["kunci"], r["subkategori"]) for r in db.daftar_kebiasaan()], [("seblak", "Makan di luar")])

    def test_dompet_dikosongkan_tidak_diisi_lagi(self):
        self.chat("seblak 10rb")
        self.chat("kategori makan di luar")
        self.chat("dompet ovo")
        self.chat("ok")
        self.chat("seblak pedas 12rb")
        self.chat("dompet kosong")
        self.chat("ok")
        self.chat("seblak pedas 12rb")
        self.assertEqual(self.draf(), ("Seblak pedas", "Makan di luar", ""))

    def test_editor_web_tidak_menyimpan_aturan_kata(self):
        status, _, headers = self.http("POST", "/api/web/login", {"key": "kunci-web"}, {"Origin": ORIGIN})
        self.assertEqual(status, 200)
        sesi = {"Cookie": headers["Set-Cookie"].split(";", 1)[0], "Origin": ORIGIN}
        for kirim in (lambda: self.suara("cilor lima ribu"), lambda: self.foto(["LNDOMARET", "TOTAL 45.000"])):
            kirim()
            row = self.http("GET", "/api/drafts", headers=sesi)[1][0]
            isi = {**row, "catatan": "Cilok" if row["sumber"] == "suara" else "Indomaret",
                   "kategori": "Makanan & Minuman", "subkategori": "Makan di luar", "dompet": "OVO"}
            self.assertEqual(self.http("POST", f"/api/drafts/{row['id']}/simpan", isi, sesi)[0], 201)
        self.assertEqual((self.koreksi(), self.koreksi("struk")), ({}, {}))
        self.assertEqual([r["kunci"] for r in db.daftar_kebiasaan()], ["cilok", "indomaret"])  # kategori tetap dipelajari
        self.suara("cilok enam ribu")
        self.assertEqual(self.draf(), ("Cilok", "Makan di luar", "OVO"))
        self.stt_run.assert_called_once_with(b"OggS")


class KataTest(BelajarBase):
    def setuju(self, ucapan, benar):
        self.suara(ucapan)
        self.chat("catatan " + benar)
        return self.chat("ingat")

    def test_catatan_menawarkan_lalu_ingat_menyimpan(self):
        self.suara("cilor lima ribu")
        balasan = self.chat("catatan cilok")
        self.assertIn("🗒 Cilok (baru)", balasan)
        self.assertIn('ℹ️ Balas *ingat* supaya "cilor"\ndi pesan suara dibaca "cilok".', balasan)
        self.assertEqual((self.koreksi(), belajar.hotwords()), ({}, ()))  # belum disetujui
        balasan = self.chat("Ingat.")
        self.assertEqual(balasan, "ℹ️ Kuingat: cilor → cilok\nDipakai untuk pesan suara.\nJangan diingat? *lupakan cilok*")
        self.assertEqual((self.koreksi(), self.koreksi("struk")), ({"cilor": "cilok"}, {}))
        balasan = self.suara("Cilor pedas enam ribu")
        self.stt_run.assert_called_once_with(b"OggS", ("cilok",))
        self.assertEqual(self.draf()[0], "Cilok pedas")
        self.assertIn("ℹ️ Kata dari kebiasaanmu:", balasan)
        self.assertIn('🎧 _"Cilor pedas enam ribu"_', balasan)  # transkrip asli tetap terlihat
        self.assertEqual(db.latest_draft()["jumlah"], 6000)

    def test_tanpa_ingat_tidak_ada_aturan(self):
        self.suara("cilor lima ribu")
        self.chat("catatan cilok")
        self.chat("ok")
        self.suara("cilor enam ribu")
        self.stt_run.assert_called_once_with(b"OggS")
        self.assertEqual(self.draf()[0], "Cilor")
        self.assertIn("Belum ada yang perlu diingat", self.chat("ingat"))  # ada draf baru: tawaran lama hangus
        self.assertEqual(self.koreksi(), {})

    def test_tawaran_kedaluwarsa_dibuang_atau_sekali_pakai(self):
        self.assertIn("Belum ada yang perlu diingat", self.chat("ingat"))
        self.suara("cilor lima ribu")
        self.chat("catatan cilok")
        with unittest.mock.patch.object(wachat.time, "time", return_value=wachat.time.time() + wachat.PICK_TTL + 5):
            with db.sebagai(db.PEMILIK):
                self.assertIsNone(wachat._tawaran_get())
        self.chat("batal")
        self.assertIn("Belum ada yang perlu diingat", self.chat("ingat"))
        self.suara("cilor lima ribu")
        self.chat("catatan cilok")
        self.chat("ok")  # sesudah disimpan, tawarannya masih berlaku
        self.assertIn("Kuingat", self.chat("ingat"))
        self.assertIn("Belum ada yang perlu diingat", self.chat("ingat"))

    def test_contoh_keluhan_benzen(self):
        self.assertEqual(belajar.tawaran_kata("Benzen motor", "Bensin motor"), ("tawar", "benzen", "bensin"))
        self.assertEqual(self.koreksi(), {})
        for lama, baru in (("kopi susu", "kopi sushi"), ("tunai", "tunas"), ("sate", "soto")):
            self.assertIsNone(belajar.tawaran_kata(lama, baru), lama)

    def test_cara_melupakan_disebut_sekali(self):
        self.setuju("bensun dua puluh ribu", "bensin")
        self.chat("dompet gopay")
        self.chat("ok")
        balasan = self.suara("bensun tiga puluh ribu")
        self.assertIn("bensun → bensin\nℹ️ Dompet dari kebiasaanmu.\nJangan diingat? *lupakan bensin*", balasan)
        self.assertEqual(balasan.count("lupakan bensin"), 1)

    def test_catatan_mengisi_kategori_yang_kosong(self):
        self.suara("bensun dua puluh ribu")
        self.chat("catatan bensin")
        self.assertEqual(self.draf()[:2], ("Bensin", "BBM"))

    def test_struk_hanya_catatan_utuh(self):
        baris = ["LNDOMARET", "TOTAL 45.000"]
        self.foto(baris)
        balasan = self.chat("catatan Indomaret")
        self.assertIn("ℹ️ Kuingat untuk struk:\nlndomaret → Indomaret\nJangan diingat? *lupakan indomaret*", balasan)
        self.assertNotIn("*ingat*", balasan)
        balasan = self.foto(baris)
        self.assertEqual(self.draf()[:2], ("Indomaret", "Groceries"))
        self.assertIn("ℹ️ Catatan dari kebiasaanmu.\nDi struk: lndomaret", balasan)
        self.assertEqual(db.latest_draft()["jumlah"], 45000)
        self.foto(["LNDOMARET POINT", "TOTAL 45.000"])  # tidak sama persis: dibiarkan
        self.assertEqual(self.draf()[0], "Lndomaret Point")
        self.assertIn("Sudah kulupakan", self.chat("lupakan indomaret"))
        self.foto(baris)
        self.assertEqual(self.draf()[0], "Lndomaret")

    def test_struk_tidak_merusak_kata_di_tempat_lain(self):
        self.foto(["SPBU JAYA", "TOTAL 45.000"])
        self.chat("catatan spbu jaya raya")
        self.chat("catatan spbu jaja raya")
        self.assertEqual(self.koreksi("suara"), {})
        self.foto(["SPBU JAYA MERDEKA", "TOTAL 45.000"])
        self.assertEqual(self.draf()[0], "Spbu Jaya Merdeka")
        self.suara("bayar tol jalan lima ribu")
        self.assertEqual(self.draf()[0], "Bayar tol jalan")

    def test_struk_tanpa_nama_toko_tidak_diingat(self):
        for baris in (["SPBU JALAN", "TOTAL 45.000"], ["TOTAL", "45.000"], ["12", "TOTAL 45.000"]):
            self.foto(baris)
            self.assertNotIn("Kuingat", self.chat("catatan bensin motor"), baris)
        self.assertEqual(self.koreksi("struk"), {})

    def test_struk_catatan_banyak_kata_dan_dikembalikan(self):
        baris = ["WRG BU TIN1", "TOTAL 45.000"]
        self.foto(baris)
        lama = self.draf()[0]
        self.chat("catatan Warung Bu Tini")
        self.foto(baris)
        self.assertEqual(self.draf()[0], "Warung Bu Tini")
        self.assertIn("Kulupakan", self.chat("catatan " + lama))
        self.foto(baris)
        self.assertEqual(self.draf()[0], lama)
        self.chat("catatan Warung Bu Tini")
        self.assertIn("Sudah kulupakan", self.chat("lupakan warung bu tini"))
        self.assertEqual(self.koreksi("struk"), {})

    def test_yang_tidak_ditawarkan(self):
        for ucapan, catatan in (("kopi susu lima ribu", "roti susu"),  # terlalu jauh: ganti pikiran
                                ("kopi lima ribu", "kopo"),  # kata keuangan yang sudah benar
                                ("cilor pedes lima ribu", "cilok pedas"),  # dua kata berubah
                                ("cilor lima ribu", "cilok goreng"),  # jumlah kata berubah
                                ("jajan di situ lima ribu", "jajan ke situ"),  # kata sambung
                                ("sewa lami lima ribu", "sewa lima")):  # kata bilangan
            self.suara(ucapan)
            self.assertNotIn("*ingat*", self.chat("catatan " + catatan), ucapan)
        self.chat("cilor 5rb")  # ketikan sendiri bukan salah dengar
        self.assertNotIn("*ingat*", self.chat("catatan cilok"))
        self.assertEqual(db.latest_draft()["catatan"], "Cilok")

    def test_membalik_koreksi_berarti_melupakan(self):
        self.setuju("cilor lima ribu", "cilok")
        self.suara("cilor lima ribu")
        self.assertIn("Kulupakan: cilor → cilok", self.chat("catatan cilor"))
        self.assertEqual(self.koreksi(), {})

    def test_rantai_koreksi(self):
        db.tambah_koreksi("suara", "cilos", "cilor")
        self.suara("cilos lima ribu")
        self.assertEqual(self.draf()[0], "Cilor")
        self.chat("catatan cilok")
        self.chat("ingat")
        self.assertEqual(self.koreksi(), {"cilos": "cilok", "cilor": "cilok"})

    def test_perintah_catatan_dan_nominal(self):
        self.assertIn("Tidak ada draf", self.chat("catatan bensin"))
        self.chat("catatan rapat 50rb")  # ada nominal: transaksi baru seperti biasa
        self.assertEqual(db.latest_draft()["jumlah"], 50000)
        self.assertIn("Tulis catatannya", self.chat("catatan"))
        self.chat("catatan kopi 2 gelas")
        self.assertEqual((db.latest_draft()["catatan"], db.latest_draft()["jumlah"]), ("Kopi 2 gelas", 50000))
        self.assertEqual(len(db.list_drafts()), 1)

    def test_catatan_diikuti_angka_bukan_perintah(self):
        self.chat("kopi 20rb")
        self.assertNotIn("Catatan diganti", self.chat("Catatan 2 gelas"))  # seperti dulu: dibaca sebagai nominal 2
        self.assertEqual([d["catatan"] for d in db.list_drafts()], ["Kopi"])
        self.chat("Catatan 20 gelas")
        self.assertEqual([d["jumlah"] for d in db.list_drafts()], [20000, 20000])

    def test_lupakan(self):
        self.setuju("cilor lima ribu", "cilok")
        self.chat("kategori makan di luar")
        self.chat("ok")
        balasan = self.chat("lupakan cilok")
        self.assertEqual(balasan, '🧹 *Sudah kulupakan*\ncilor → cilok\nKebiasaan "cilok"')
        self.assertEqual((self.koreksi(), db.daftar_kebiasaan()), ({}, []))
        self.suara("cilor lima ribu")
        self.assertEqual(self.draf()[:2], ("Cilor", ""))
        self.assertIn("Tidak ada yang kuingat", self.chat("lupakan cilok"))
        self.assertIn("Tulis katanya", self.chat("lupakan"))

    def test_menu_menyebut_perintah(self):
        menu = self.chat("menu")
        for perintah in ("*catatan bensin motor*", "*ingat*", "*lupakan bensin*"):
            self.assertIn(perintah, menu)
        for baris in (b for b in menu.split("\n") if "catatan bensin" in b or "ingat" in b or "lupakan" in b):
            self.assertLessEqual(len(baris.replace("*", "")), 38, baris)

    def test_batas_per_orang(self):
        with unittest.mock.patch.object(belajar, "MAKS_KATA", 2), unittest.mock.patch.object(belajar, "MAKS_HOTWORDS", 1), \
                unittest.mock.patch.object(belajar, "MAKS_KEBIASAAN", 2):
            for salah, benar in (("cilor", "cilok"), ("seblek", "seblak"), ("batagot", "batagor")):
                self.setuju(f"{salah} lima ribu", benar)
                self.chat("kategori makan di luar")
                self.chat("ok")
            self.assertEqual(self.koreksi(), {"seblek": "seblak", "batagot": "batagor"})
            self.assertEqual(len(belajar.hotwords()), 1)
            self.assertEqual([r["kunci"] for r in db.daftar_kebiasaan()], ["seblak", "batagor"])


class TidakBocorTest(BelajarBase):
    def setUp(self):
        super().setUp()
        patcher = unittest.mock.patch.object(wa, "SEND_PER_MIN", 10_000)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.B = orang.undang("0811 1111 1111", "Ani")["id"]

    def test_koreksi_satu_orang_tidak_dipakai_orang_lain(self):
        self.suara("cilor lima ribu")
        self.chat("catatan cilok")
        self.assertIn("Belum ada yang perlu diingat", self.chat("ingat", LAIN))  # tawaran orang lain
        self.chat("ingat")
        self.chat("kategori makan di luar")
        self.chat("dompet ovo")
        self.chat("ok")
        punya_a = (self.koreksi(), db.daftar_kebiasaan())

        self.suara("cilor lima ribu", LAIN)
        self.stt_run.assert_called_once_with(b"OggS")  # tanpa hotwords milik orang lain
        self.assertNotIn("kebiasaanmu", self.last())
        self.chat("cilok 6rb", LAIN)
        self.assertNotIn("kebiasaanmu", self.last())
        with db.sebagai(self.B):
            self.assertEqual([(d["catatan"], d["dompet"]) for d in db.list_drafts()], [("Cilok", ""), ("Cilor", "")])
            self.assertEqual((self.koreksi(), self.koreksi("struk"), db.daftar_kebiasaan(), belajar.hotwords()),
                             ({}, {}, [], ()))
        self.foto(["CILOR", "TOTAL 45.000"], LAIN)
        with db.sebagai(self.B):
            self.assertEqual(db.latest_draft()["catatan"], "Cilor")
        self.assertIn("Tidak ada yang kuingat", self.chat("lupakan cilok", LAIN))
        self.assertEqual((self.koreksi(), db.daftar_kebiasaan()), punya_a)

        # arah sebaliknya: koreksi anggota tidak menyentuh pemilik
        self.suara("seblek lima ribu", LAIN)
        self.chat("catatan seblak", LAIN)
        self.chat("ingat", LAIN)
        with db.sebagai(self.B):
            self.assertEqual(self.koreksi(), {"seblek": "seblak"})
        self.foto(["LNDOMARET", "TOTAL 45.000"])
        self.chat("catatan Indomaret")
        self.foto(["LNDOMARET", "TOTAL 45.000"], LAIN)
        with db.sebagai(self.B):
            self.assertEqual(db.latest_draft()["catatan"], "Lndomaret")
        self.assertEqual(self.koreksi(), {"cilor": "cilok"})

    def test_penanda_ubahan_tidak_terlihat_orang_lain(self):
        self.chat("seblak 10rb")
        self.chat("dompet ovo")
        draft_id = db.latest_draft()["id"]
        with db.sebagai(self.B):
            self.assertEqual(db.ubahan(draft_id), set())
            db.hapus_ubahan(draft_id)
        self.assertEqual(db.ubahan(draft_id), {"dompet"})
