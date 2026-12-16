"""Draf dan panel WhatsApp di sesi web pemilik."""
from concurrent.futures import ThreadPoolExecutor

from finnfinn import config, db

from .wa_bantu import ORIGIN, OWNER, WaBase, event


class WebWaTest(WaBase):
    def setUp(self):
        super().setUp()
        status, _, headers = self.http("POST", "/api/web/login", {"key": "kunci-web"}, {"Origin": ORIGIN})
        self.assertEqual(status, 200)
        self.sesi = {"Cookie": headers["Set-Cookie"].split(";", 1)[0], "Origin": ORIGIN}

    def web(self, method, path, body=None):
        return self.http(method, path, body, self.sesi)[:2]

    def draf(self, mid="DRAF"):
        self.assertEqual(self.post_event(event(mid, "kopi tuku 38rb gopay")), 200)
        return self.web("GET", "/api/drafts")[1][0]

    def test_hanya_sesi_web_dan_origin_sendiri(self):
        for path in ("/api/drafts", "/api/wa"):
            self.assertEqual(self.http("GET", path)[0], 401)
        config.DEV_NO_AUTH = True
        self.assertEqual(self.http("GET", "/api/wa")[0], 403)
        self.assertEqual(self.http("POST", "/api/wa/uji", {"nomor": OWNER}, {**self.sesi, "Origin": "https://lain.example"})[0], 403)
        self.assertEqual(self.waha.sent, [])

    def test_simpan_dari_web_memakai_edit_dan_asal_server(self):
        row = self.draf()
        self.assertEqual(row["bukti"], "kopi tuku 38rb gopay")
        self.assertNotIn("balasan_id", row)
        self.assertTrue(row["dikirim_at"].endswith("+07:00"))
        path = f"/api/drafts/{row['id']}/simpan"
        for jumlah in (None, 0, True, "45000"):
            self.assertEqual(self.web("POST", path, {**row, "jumlah": jumlah})[0], 400)
        self.assertEqual(self.web("POST", path, {**row, "kategori": []})[0], 400)
        status, tx = self.web("POST", path, {**row, "jumlah": 45000, "catatan": "Kopi", "dompet": " BCA ",
                                            "sumber": "app", "asal": "web"})
        self.assertEqual(status, 201)
        self.assertEqual((tx["jumlah"], tx["catatan"], tx["dompet"], tx["sumber"], tx["asal"]),
                         (45000, "Kopi", "BCA", "teks", "whatsapp"))
        self.assertEqual(self.web("GET", "/api/drafts"), (200, []))
        self.post_event(event("OKLAMA", "ok"))
        self.assertIn("Tidak ada draf", self.waha.texts()[-1])

    def test_id_draf_lama_tidak_dipakai_ulang_setelah_chat_menyimpan(self):
        row = self.draf()
        self.post_event(event("SIMPAN", "ok"))
        baru = self.draf("BARU")
        self.assertNotEqual(row["id"], baru["id"])
        self.assertEqual(self.web("POST", f"/api/drafts/{row['id']}/simpan", row)[0], 404)
        self.assertEqual(self.web("DELETE", f"/api/drafts/{row['id']}")[0], 404)
        self.assertEqual(self.web("DELETE", f"/api/drafts/{baru['id']}")[0], 200)
        self.assertEqual(db.list_drafts(), [])

    def test_dua_permintaan_simpan_hanya_mencatat_sekali(self):
        row = self.draf()
        with ThreadPoolExecutor(max_workers=2) as pool:
            hasil = list(pool.map(lambda _: self.web("POST", f"/api/drafts/{row['id']}/simpan", row)[0], range(2)))
        self.assertEqual(sorted(hasil), [201, 404])
        self.assertEqual(len(db.list_tx(row["tanggal"], row["tanggal"])), 1)

    def test_migrasi_mempertahankan_draf_dan_kutipan(self):
        row = self.draf()
        salin = db.get_draft(row["id"])
        con = db.connect()
        con.execute("ALTER TABLE drafts RENAME TO drafts_baru")
        con.execute(db.DRAFT_SCHEMA.replace(" AUTOINCREMENT", ""))
        con.execute("INSERT INTO drafts SELECT * FROM drafts_baru")
        con.execute("DROP TABLE drafts_baru")
        db.init(db._path)
        self.assertEqual(db.get_draft(row["id"]), salin)
        self.assertTrue(db.delete_draft(row["id"]))
        self.assertGreater(self.draf("SETELAHMIGRASI")["id"], row["id"])

    def test_panel_masker_sakelar_uji_dan_putus_sambung(self):
        status, panel = self.web("GET", "/api/wa")
        self.assertEqual(status, 200)
        self.assertEqual(panel, {"tersedia": True, "aktif": True, "status": "WORKING", "nomor": "•••• 0001",
                                 "laporan_harian": False, "pengingat_tagihan": False})
        self.assertEqual(self.web("POST", "/api/wa/pengaturan", {"laporan_harian": True})[0], 200)
        self.assertTrue(self.web("GET", "/api/wa")[1]["laporan_harian"])
        self.assertEqual(self.web("POST", "/api/wa/pengaturan", {"pengingat_tagihan": "ya"})[0], 400)
        self.assertEqual(self.web("POST", "/api/wa/uji", {"nomor": "6289999999999"})[0], 200)
        self.assertEqual(self.waha.sent[0]["chatId"], OWNER + "@c.us")
        self.assertEqual(self.web("POST", "/api/wa/pengaturan", {"aktif": False})[0], 200)
        self.assertFalse(self.web("GET", "/api/wa")[1]["aktif"])
        self.assertEqual(self.web("POST", "/api/wa/uji", {})[0], 409)
        self.assertEqual(self.post_event(event("JEDA", "kopi 38rb")), 200)
        self.assertEqual(db.list_drafts(), [])
        self.assertEqual(self.web("POST", "/api/wa/pengaturan", {"aktif": True})[0], 200)
        self.assertTrue(self.draf())
        self.assertEqual({path for _, path, _ in self.waha.requests}, {"/api/sessions/gufinn", "/api/sendText"})

    def test_panel_tanpa_konfigurasi(self):
        config.WAHA_API_KEY = ""
        self.assertFalse(self.web("GET", "/api/wa")[1]["tersedia"])
        self.assertEqual(self.web("POST", "/api/wa/uji", {})[0], 503)
        self.assertEqual(self.waha.requests, [])
