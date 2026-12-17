"""Stiker WhatsApp: pemicu, batas waktu dan harian, sakelar per orang, grup, folder kosong, dan galat WAHA."""
import base64
import itertools
import os
import unittest.mock
from datetime import date, datetime

from finnfinn import config, db, orang, stiker, wa, wachat

from .wa_bantu import OWNER, WaBase, event

_ids = itertools.count(1)
ANI = "6281111111111"


def webp(n):
    """Berkas WebP palsu yang lolos cek kepala RIFF/WEBP; isinya beda per nomor supaya bisa dicocokkan."""
    isi = b"VP8L" + bytes([n]) * 12
    return b"RIFF" + (len(isi) + 4).to_bytes(4, "little") + b"WEBP" + isi


class StikerBase(WaBase):
    def setUp(self):
        super().setUp()
        patcher = unittest.mock.patch.object(wa, "SEND_PER_MIN", 10_000)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.folder = os.path.join(self.tmp.name, "stiker")
        os.makedirs(self.folder)
        for n in stiker.POSE:
            with open(os.path.join(self.folder, stiker.nama_berkas(n)), "wb") as f:
                f.write(webp(n))
        config.GUFINN_STIKER_DIR = self.folder
        self.jam = datetime(2026, 12, 18, 8, 0, tzinfo=config.WIB).timestamp()
        patcher = unittest.mock.patch.object(stiker, "_sekarang", lambda: self.jam)
        patcher.start()
        self.addCleanup(patcher.stop)

    def say(self, text, frm=OWNER + "@c.us"):
        self.post_event(event(f"S{next(_ids):05d}", text, frm=frm))

    def simpan(self, text, frm=OWNER + "@c.us"):
        self.say(text, frm)
        self.say("ok", frm)

    def nomor_stiker(self):
        return [int(s["file"]["filename"][:2]) for s in self.waha.stickers]

    def maju(self, menit):
        self.jam += menit * 60


class PemicuTest(StikerBase):
    def test_gaji_tersimpan_dapat_stiker_gajian_sesudah_teks(self):
        self.say("gaji 5jt")
        self.assertEqual(self.waha.stickers, [], "draf yang belum disimpan tidak dapat stiker")
        self.say("ok")
        self.assertEqual(self.waha.urutan[-2:], ["/api/sendText", "/api/sendSticker"])
        self.assertIn("Tersimpan", self.waha.texts()[-1])
        s = self.waha.stickers[0]
        self.assertEqual((s["session"], s["chatId"]), ("gufinn", OWNER + "@c.us"))
        self.assertEqual((s["file"]["mimetype"], s["file"]["filename"]), ("image/webp", "07.webp"))
        self.assertEqual(base64.b64decode(s["file"]["data"]), webp(7))

    def test_pemasukan_lain_stiker_pemasukan(self):
        self.simpan("bonus 1jt")
        self.assertEqual(self.nomor_stiker(), [1])

    def test_pengeluaran_biasa_hanya_tiap_sepuluh(self):
        for i in range(9):
            self.simpan(f"kopi {20 + i}rb")
        self.assertEqual(self.waha.stickers, [])
        self.simpan("kopi 30rb")
        self.assertEqual(self.nomor_stiker(), [13])
        self.maju(31)
        for i in range(9):
            self.simpan(f"makan siang {10 + i}rb")
        self.assertEqual(self.nomor_stiker(), [13])
        self.simpan("makan siang 20rb")
        self.assertEqual(self.nomor_stiker(), [13, 2], "pengeluaran biasa bergantian 13 dan 2")

    def test_anggaran_menipis_lalu_lewat(self):
        db.setelan_set("anggaran_bulanan", "100000", db.PEMILIK)
        self.simpan("kopi 50rb")
        self.assertEqual(self.waha.stickers, [])
        self.simpan("belanja bulanan 35rb")
        self.assertEqual(self.nomor_stiker(), [9], "sisa 15rb dari 100rb = menipis")
        self.maju(31)
        self.simpan("kopi 20rb")
        self.assertEqual(self.nomor_stiker(), [9, 3])
        self.maju(31)
        self.simpan("kopi 5rb")
        self.assertEqual(self.nomor_stiker(), [9, 3], "sudah lewat sejak sebelumnya: tidak diulang")

    def test_kata_tabungan_dan_lunas(self):
        hari = date(2026, 12, 18)
        with db.sebagai(db.PEMILIK):
            def tx(catatan, jenis="keluar", kategori="Lainnya"):
                return db.add_tx({"jenis": jenis, "jumlah": 1000, "kategori": kategori, "subkategori": "Umum",
                                  "catatan": catatan, "tanggal": hari.isoformat()})
            self.assertEqual(stiker.pilih([tx("setor tabungan")], hari), 20)
            self.assertEqual(stiker.pilih([tx("cicilan motor lunas")], hari), 30)
            self.assertEqual(stiker.pilih([tx("dana darurat bulan ini")], hari), 34)
            self.assertEqual(stiker.pilih([tx("beli reksadana")], hari), 16)
            self.assertEqual(stiker.pilih([tx("target liburan tercapai")], hari), 17)
            self.assertIsNone(stiker.pilih([tx("isi tabung gas")], hari), "tabung gas bukan tabungan")
            self.assertEqual(stiker.pilih([tx("thr", "masuk", "Bonus")], hari), 7)

    def test_simpan_semua_memilih_satu_stiker(self):
        self.say("gaji 5jt")
        self.say("kopi 20rb")
        self.say("ok semua")
        self.assertEqual(self.nomor_stiker(), [7])

    def test_menu_pertama_dapat_sapaan_sekali(self):
        self.say("menu")
        self.maju(31)
        self.say("menu")
        self.assertEqual(self.nomor_stiker(), [35])

    def test_sambutan_anggota_baru_dapat_sapaan(self):
        with db.sebagai(db.PEMILIK):
            ani = orang.undang("0811 1111 1111", "Ani")["id"]
        self.assertTrue(wachat.kirim_sambutan(ani))
        self.assertEqual([s["chatId"] for s in self.waha.stickers], [ANI + "@c.us"])
        self.assertEqual(self.nomor_stiker(), [35])
        self.simpan("gaji 5jt", ANI + "@c.us")
        self.assertEqual(self.nomor_stiker(), [35], "jeda 30 menit berlaku untuk Ani")
        self.simpan("gaji 5jt")
        self.assertEqual(self.nomor_stiker(), [35, 7], "batas Ani tidak menahan stiker pemilik")


class BatasTest(StikerBase):
    def test_jeda_tiga_puluh_menit(self):
        self.simpan("gaji 5jt")
        self.maju(29)
        self.simpan("bonus 1jt")
        self.assertEqual(self.nomor_stiker(), [7])
        self.maju(2)
        self.simpan("bonus 1jt")
        self.assertEqual(self.nomor_stiker(), [7, 1])

    def test_paling_banyak_lima_sehari(self):
        with db.sebagai(db.PEMILIK):
            for _ in range(7):
                stiker.kirim(OWNER, 1)
                self.maju(31)
            self.assertEqual(len(self.waha.stickers), 5)
            self.jam = datetime(2026, 12, 19, 0, 5, tzinfo=config.WIB).timestamp()
            stiker.kirim(OWNER, 1)
        self.assertEqual(len(self.waha.stickers), 6, "hari baru (WIB), jatah kembali")

    def test_stiker_off_dan_on_per_orang(self):
        self.say("stiker off")
        self.assertIn("Stiker dimatikan", self.waha.texts()[-1])
        self.simpan("gaji 5jt")
        self.assertEqual(self.waha.stickers, [])
        with db.sebagai(db.PEMILIK):
            self.assertFalse(stiker.aktif())
        self.say("stiker on")
        self.assertIn("Stiker dinyalakan", self.waha.texts()[-1])
        self.simpan("gaji 5jt")
        self.assertEqual(self.nomor_stiker(), [7])

    def test_perintah_stiker_tidak_ditebak_dari_salah_ketik(self):
        self.say("stiker of")
        with db.sebagai(db.PEMILIK):
            self.assertTrue(stiker.aktif())

    def test_grup_tidak_pernah_dapat_stiker(self):
        self.say("gaji 5jt", frm="120363000000000001@g.us")
        self.say("ok", frm="120363000000000001@g.us")
        with db.sebagai(db.PEMILIK):
            stiker.kirim("120363000000000001@g.us", 1)
        self.assertEqual(self.waha.stickers, [])
        self.assertNotIn("/api/sendSticker", self.waha.urutan)

    def test_nomor_tak_dikenal_tidak_dikirimi(self):
        with db.sebagai(db.PEMILIK):
            stiker.kirim("6289999999999", 1)
        self.assertEqual(self.waha.stickers, [])

    def test_jawaban_ai_tanpa_stiker(self):
        config.GUFINN_AI_BASE_URL, config.GUFINN_AI_API_KEY, config.GUFINN_AI_MODEL = "http://ai.test", "k", "m"
        with unittest.mock.patch.object(wachat.ai, "ask", return_value="Pengeluaranmu wajar."):
            self.say("apa yang paling boros bulan ini?")
        self.assertEqual(self.waha.texts()[-1], "Pengeluaranmu wajar.")
        self.assertEqual(self.waha.stickers, [])


class DiamTest(StikerBase):
    def test_folder_tidak_ada_atau_kosong_diam(self):
        for folder in (os.path.join(self.tmp.name, "tidak-ada"), self.tmp.name, ""):
            config.GUFINN_STIKER_DIR = folder
            with self.assertNoLogs("finnfinn.stiker", "WARNING"):
                self.simpan("gaji 5jt")
            self.assertIn("Tersimpan", self.waha.texts()[-1])
        self.assertEqual(self.waha.stickers, [])
        self.assertNotIn("/api/sendSticker", self.waha.urutan)

    def test_berkas_bukan_webp_dilewati(self):
        with open(os.path.join(self.folder, "07.webp"), "wb") as f:
            f.write(b"\x89PNG bukan webp")
        self.simpan("gaji 5jt")
        self.assertEqual(self.waha.stickers, [])

    def test_waha_menolak_stiker_balasan_tetap_utuh(self):
        self.waha.sticker_status = 500
        with self.assertLogs("finnfinn.stiker", "WARNING") as logs:
            self.simpan("gaji 5jt")
        self.assertIn("Tersimpan", self.waha.texts()[-1])
        self.assertEqual(len(db.connect().execute("SELECT id FROM transactions").fetchall()), 1)
        self.assertEqual(logs.output, ["WARNING:finnfinn.stiker:stiker tidak terkirim (WahaBelumTerkirim)"])
        self.assertFalse(any("gagal diproses" in t for t in self.waha.texts()), "tidak ada peringatan galat ke pemilik")
        self.say("kopi 20rb")
        self.assertIn("Draf", self.waha.texts()[-1], "pesan berikutnya tetap dilayani")

    def test_galat_saat_memilih_tidak_membatalkan_simpan(self):
        with unittest.mock.patch.object(stiker, "pilih", side_effect=RuntimeError("rusak")), \
                self.assertLogs("finnfinn.wachat", "WARNING") as logs:
            self.simpan("gaji 5jt")
        self.assertIn("WARNING:finnfinn.wachat:stiker tidak dipilih (RuntimeError)", logs.output)
        self.assertIn("Tersimpan", self.waha.texts()[-1])
        self.assertEqual(len(db.connect().execute("SELECT id FROM transactions").fetchall()), 1)
        self.assertEqual(self.waha.stickers, [])
