"""Alur undangan (WhatsApp dan web) dan pusat notifikasi: sekali kirim, ulang saat gagal sementara, sakelar, batas."""
import unittest.mock
from datetime import datetime

from finnfinn import config, db, notif, orang, wa

from .wa_bantu import ORIGIN, OWNER, WaBase, event

NA = "6281111111111"
HARI = datetime.now(config.WIB).date().isoformat()


class UndanganTest(WaBase):
    def setUp(self):
        super().setUp()
        patcher = unittest.mock.patch.object(wa, "SEND_PER_MIN", 10_000)
        patcher.start()
        self.addCleanup(patcher.stop)

    def chat(self, mid, text, frm=OWNER):
        self.assertEqual(self.post_event(event(mid, text, frm=frm + "@c.us")), 200)
        return self.waha.texts()[-1]

    def test_undang_lewat_wa_lalu_anggota_bisa_mencatat(self):
        balas = self.chat("U1", "undang 0811-1111-1111 Ani")
        self.assertIn("Ani diundang", balas)
        sambutan = [m["text"] for m in self.waha.sent if m["chatId"] == NA + "@c.us"]
        self.assertEqual(len(sambutan), 1)
        for isi in ("Halo Ani", "kopi 25rb", "masuk web"):
            self.assertIn(isi, sambutan[0])
        self.assertIn("Draf baru", self.chat("U2", "kopi 25rb", frm=NA))
        self.assertIn("Ani", self.chat("U3", "orang"))
        self.assertIn("•••• 1111", self.waha.texts()[-1])
        self.assertNotIn(NA, self.waha.texts()[-1])

    def test_penolakan_undangan(self):
        self.assertIn("Nomornya belum benar", self.chat("T1", "undang 0812 Budi"))
        self.assertIn("Tulis juga namanya", self.chat("T2", "undang 0811 1111 1111"))
        self.assertIn("nomor pemilik", self.chat("T3", f"undang 0{OWNER[2:]} Aku"))
        self.chat("T4", "undang 0811 1111 1111 Ani")
        self.assertIn("sudah terdaftar", self.chat("T5", "undang 0811 1111 1111 Ani"))
        for i in range(4):
            self.chat(f"T6{i}", f"undang 0811 2222 33{i:02d} Orang{i}")
        self.assertIn("5 undangan per hari", self.chat("T7", "undang 0811 2222 3399 Lebih"))
        self.assertIsNone(db.pengguna_nomor("6281122223399"))

    def test_batas_jumlah_orang(self):
        for i in range(orang.MAKS_ORANG - 1):
            orang.undang(f"0811 3333 {i:04d}", f"Orang{i}", sekarang=datetime(2026, 1, i + 1, tzinfo=config.WIB))
        with self.assertRaisesRegex(orang.Ditolak, "Sudah 20 orang"):
            orang.undang("0811 4444 0000", "Kelebihan")
        orang.set_aktif(orang.cari_anggota("6281133330000")["id"], False)
        with self.assertRaisesRegex(orang.Ditolak, "Sudah 20 orang"):
            orang.undang("0811 4444 0000", "Kelebihan")

    def test_nonaktifkan_dan_aktifkan_lewat_wa(self):
        self.chat("N1", "undang 0811 1111 1111 Ani")
        self.chat("N2", "kopi 25rb", frm=NA)
        self.assertIn("dinonaktifkan", self.chat("N3", "nonaktifkan 0811 1111 1111").lower())
        jumlah = len(self.waha.sent)
        self.post_event(event("N4", "soto 20rb", frm=NA + "@c.us"))
        self.assertEqual(len(self.waha.sent), jumlah)
        with db.sebagai(orang.cari_anggota(NA)["id"]):
            self.assertEqual(len(db.list_drafts()), 1)
        self.assertIn("aktif lagi", self.chat("N5", "aktifkan 0811 1111 1111").lower())
        self.assertIn("Draf baru", self.chat("N6", "soto 20rb", frm=NA))

    def test_panel_web_undang(self):
        st, _, h = self.http("POST", "/api/web/login", {"key": "kunci-web"}, {"Origin": ORIGIN})
        sesi = {"Cookie": h["Set-Cookie"].split(";", 1)[0], "Origin": ORIGIN}
        st, row = self.http("POST", "/api/orang", {"nomor": "0811 1111 1111", "nama": "Ani"}, sesi)[:2]
        self.assertEqual((st, row["nama"], row["nomor"]), (201, "Ani", "•••• 1111"))
        wa.wait_idle()
        self.assertEqual(len([m for m in self.waha.sent if m["chatId"] == NA + "@c.us"]), 1)
        st, body = self.http("POST", "/api/orang", {"nomor": "0811 1111 1111", "nama": "Ani"}, sesi)[:2]
        self.assertEqual(st, 409)
        self.assertNotIn("*", body["error"])
        st, body = self.http("POST", "/api/orang", {"nomor": "12", "nama": "X"}, sesi)[:2]
        self.assertEqual((st, body["error"]), (409, "Nomornya belum benar."))


class NotifikasiTest(WaBase):
    def setUp(self):
        super().setUp()
        patcher = unittest.mock.patch.object(wa, "SEND_PER_MIN", 10_000)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.A = orang.undang("0811 1111 1111", "Ani")["id"]
        with db.sebagai(self.A):
            self.tx = db.add_tx({"jenis": "masuk", "jumlah": 2_500_000, "kategori": "Gaji", "subkategori": "Umum",
                                 "tanggal": HARI, "catatan": "", "sumber": "teks"})

    def kirim(self):
        return [m["text"] for m in self.waha.sent if m["chatId"] == NA + "@c.us"]

    def status(self):
        return [tuple(r) for r in db.connect().execute(
            "SELECT saluran, status, percobaan FROM notifikasi_kirim ORDER BY notifikasi_id, saluran")]

    def catat(self, kunci="tx:1"):
        with db.sebagai(self.A):
            return notif.catat("pemasukan", kunci, {"tx": self.tx["id"], "asal": "web"}, sekali=True)

    def test_sekali_saja(self):
        nid = self.catat()
        self.assertEqual(self.catat(), nid)
        notif.proses()
        notif.proses()
        self.assertEqual(len(self.kirim()), 1)
        self.assertEqual(self.status(), [("whatsapp", "terkirim", 1)])  # push mati di tes ini

    def test_gagal_sementara_diulang_lalu_berhenti(self):
        self.catat()
        with unittest.mock.patch.object(wa, "send_user", side_effect=wa.WahaBelumTerkirim("sibuk")):
            notif.proses()
            self.assertEqual(self.status(), [("whatsapp", "antre", 1)])
            notif.proses()
            notif.proses()
        self.assertEqual(self.status(), [("whatsapp", "gagal", 3)])
        notif.proses()
        self.assertEqual(self.kirim(), [])

    def test_galat_tak_pasti_tidak_diulang(self):
        self.catat()
        with unittest.mock.patch.object(wa, "send_user", side_effect=wa.WahaError("timeout sesudah kirim")):
            notif.proses()
        notif.proses()
        self.assertEqual(self.status(), [("whatsapp", "gagal", 1)])
        self.assertEqual(self.kirim(), [])

    def test_wa_dijeda_menunggu_tanpa_menghabiskan_percobaan(self):
        self.catat()
        db.meta_set("wa_putus", "1")
        notif.proses()
        self.assertEqual(self.status(), [("whatsapp", "antre", 0)])
        db.meta_set("wa_putus", "0")
        notif.proses()
        self.assertEqual(len(self.kirim()), 1)

    def test_sakelar_mati_tidak_mencatat(self):
        with db.sebagai(self.A):
            notif.set_nyala("pemasukan", "whatsapp", False)
        self.assertIsNone(self.catat())
        notif.proses()
        self.assertEqual(self.kirim(), [])

    def test_orang_nonaktif_dilewati(self):
        self.catat()
        orang.set_aktif(self.A, False)
        notif.proses()
        self.assertEqual(self.status(), [("whatsapp", "lewati", 1)])

    def test_batas_kirim_harian(self):
        for i in range(notif.WA_PER_HARI + 2):
            self.catat(f"tx:{i}")
        for _ in range(4):
            notif.proses(batas=20)
        self.assertEqual(len(self.kirim()), notif.WA_PER_HARI)
        self.assertEqual([s for _, s, _ in self.status()].count("lewati"), 2)

    def test_kejadian_basi_tidak_dikirim(self):
        self.catat()
        db.connect().execute("UPDATE notifikasi SET dibuat_at='2000-01-01T00:00:00Z'")
        notif.proses()
        self.assertEqual(self.kirim(), [])
        self.assertEqual(self.status(), [("whatsapp", "lewati", 0)])
        notif.bersihkan()
        self.assertEqual(db.connect().execute("SELECT COUNT(*) FROM notifikasi").fetchone()[0], 0)
