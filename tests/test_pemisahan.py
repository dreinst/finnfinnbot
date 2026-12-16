"""Kebocoran antar orang adalah kegagalan terberat. Untuk tiap jalur (web, chat, laporan, pengingat, push, foto, suara,
plugin) tes ini membuktikan orang A tidak bisa membaca, mengubah, atau menghapus data orang B, termasuk lewat id
tebakan dan balasan kutipan."""
import hashlib
import json
import secrets
import time
import unittest.mock
from datetime import date, datetime

from finnfinn import config, db, notif, ocr, orang, push, report, stt, wa

from .test_hermes_plugin import muat
from .wa_bantu import ORIGIN, OWNER, WaBase, event

NA, NB = "6281111111111", "6282222222222"
HARI = datetime.now(config.WIB).date().isoformat()
BULAN = HARI[:8] + "01"
UUID = "{:08d}-1111-4111-8111-111111111111"


class PemisahanBase(WaBase):
    def setUp(self):
        super().setUp()
        patcher = unittest.mock.patch.object(wa, "SEND_PER_MIN", 10_000)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.A = orang.undang("0811 1111 1111", "Ani")["id"]
        self.B = orang.undang("0822 2222 2222", "Budi")["id"]
        self.P = db.PEMILIK
        self.nomor = {self.P: OWNER, self.A: NA, self.B: NB}
        self.sesi = {self.P: self._masuk_kunci(), self.A: self._masuk_tautan(self.A), self.B: self._masuk_tautan(self.B)}
        self.data = {u: self._isi(u, k) for k, u in enumerate((self.P, self.A, self.B), 1)}
        self.n_kirim = len(self.waha.sent)

    # ---------- bantuan ----------

    def _masuk_kunci(self):
        status, _, headers = self.http("POST", "/api/web/login", {"key": "kunci-web"}, {"Origin": ORIGIN})
        self.assertEqual(status, 200)
        return headers["Set-Cookie"].split(";", 1)[0]

    def _masuk_tautan(self, u):
        token = secrets.token_urlsafe(32)
        db.save_wa_login(hashlib.sha256(token.encode()).hexdigest(), int(time.time()) + 600, u)
        status, _, headers = self.http("POST", "/api/web/wa-login", {"t": token}, {"Origin": ORIGIN})
        self.assertEqual(status, 200)
        return headers["Set-Cookie"].split(";", 1)[0]

    def web(self, u, method, path, body=None):
        return self.http(method, path, body, {"Cookie": self.sesi[u], "Origin": ORIGIN})[:2]

    def chat(self, u, mid, text, kutip=None):
        msg = {"extendedTextMessage": {"text": text, "contextInfo": {"stanzaID": kutip}}} if kutip else None
        self.assertEqual(self.post_event(event(mid, text, frm=self.nomor[u] + "@c.us", message=msg)), 200)

    def kiriman(self, u):
        return [m["text"] for m in self.waha.sent[self.n_kirim:] if m["chatId"] == self.nomor[u] + "@c.us"]

    def _isi(self, u, k):
        """Data khas per orang: nominal mengandung k supaya kebocoran terlihat di teks laporan."""
        keluar = {"jenis": "keluar", "jumlah": k * 111_111, "kategori": "Transportasi", "subkategori": "Parkir",
                  "catatan": f"parkir-{k}", "tanggal": HARI, "dompet": f"Dompet{k}"}
        st, tx = self.web(u, "POST", "/api/tx", keluar)
        self.assertEqual(st, 201)
        st, sampah = self.web(u, "POST", "/api/tx", {**keluar, "jumlah": k * 1_000 + 7, "catatan": f"sampah-{k}"})
        self.assertEqual(self.web(u, "DELETE", f"/api/tx/{sampah['id']}")[0], 200)
        st, piutang = self.web(u, "POST", "/api/receivables", {"request_id": UUID.format(k), "debtor": f"Penghutang{k}",
                                                               "amount": k * 50_000, "due_date": HARI})
        self.assertEqual(st, 201)
        self.chat(u, f"D{k}A", f"kopi {k * 10 + 3}rb")
        self.chat(u, f"S{k}A", f"parkir {k * 10 + 4}rb")
        self.chat(u, f"S{k}B", "ok")  # tersimpan dari WhatsApp (bisa dihapus lewat chat)
        drafts = self.web(u, "GET", "/api/drafts")[1]
        with db.sebagai(u):
            wa_tx = [t for t in db.list_tx(HARI, HARI) if t["asal"] == "whatsapp"][0]
        return {"tx": tx["id"], "sampah": sampah["id"], "piutang": piutang["id"], "draf": drafts[0]["id"],
                "wa_tx": wa_tx["id"], "k": k}

    def potret(self, u):
        """Seluruh isi milik satu orang langsung dari database (bukan dari API yang sedang diuji)."""
        con = db.connect()
        out = {}
        for t in ("transactions", "drafts", "receivables", "push_devices", "koreksi"):
            out[t] = [dict(r) for r in con.execute(f"SELECT * FROM {t} WHERE user_id=? ORDER BY 1", (u,))]
        out["bayar"] = [dict(r) for r in con.execute(
            "SELECT p.* FROM receivable_payments p JOIN receivables r ON r.id=p.receivable_id WHERE r.user_id=?", (u,))]
        out["kategori"] = [dict(r) for r in con.execute("SELECT * FROM categories WHERE user_id=?", (u,))]
        out["meta"] = [dict(r) for r in con.execute("SELECT * FROM user_meta WHERE user_id=? AND k<>'wa_pilih'", (u,))]
        return out


class WebTest(PemisahanBase):
    def test_baca_hanya_milik_sendiri(self):
        for u, lain in ((self.A, self.B), (self.B, self.A), (self.P, self.A), (self.A, self.P)):
            k, kl = self.data[u]["k"], self.data[lain]["k"]
            tx = self.web(u, "GET", f"/api/tx?from={BULAN}&to={HARI}")[1]
            self.assertTrue(tx)
            self.assertEqual({t["user_id"] for t in tx}, {u})
            self.assertNotIn(self.data[lain]["tx"], [t["id"] for t in tx])
            self.assertEqual({w["dompet"] for w in self.web(u, "GET", "/api/wallets")[1]} - {""}, {f"Dompet{k}"})
            self.assertEqual([t["id"] for t in self.web(u, "GET", "/api/trash")[1]], [self.data[u]["sampah"]])
            self.assertEqual([r["debtor"] for r in self.web(u, "GET", "/api/receivables")[1]], [f"Penghutang{k}"])
            self.assertEqual([d["id"] for d in self.web(u, "GET", "/api/drafts")[1]], [self.data[u]["draf"]])
            semua = json.dumps([self.web(u, "GET", p)[1] for p in (
                f"/api/tx?from={BULAN}&to={HARI}", "/api/wallets", "/api/trash", "/api/receivables", "/api/drafts",
                "/api/categories", "/api/notifikasi", "/api/wa", "/api/me")])
            for jejak in (f"Dompet{kl}", f"Penghutang{kl}", f"parkir-{kl}", f"sampah-{kl}"):
                self.assertNotIn(jejak, semua)

    def test_id_tebakan_tidak_bisa_mengubah_atau_menghapus(self):
        sebelum = {u: self.potret(u) for u in (self.P, self.B)}
        maks = db.connect().execute("SELECT MAX(id) FROM transactions").fetchone()[0] + 2
        milik_a = {r[0] for r in db.connect().execute("SELECT id FROM transactions WHERE user_id=?", (self.A,))}
        ubah = {"jenis": "keluar", "jumlah": 1, "kategori": "Transportasi", "subkategori": "Parkir", "tanggal": HARI}
        for i in range(1, maks):
            if i in milik_a:
                continue
            self.assertEqual(self.web(self.A, "PUT", f"/api/tx/{i}", ubah)[0], 404, i)
            self.assertEqual(self.web(self.A, "POST", f"/api/trash/{i}/restore", {})[0], 404, i)
            self.assertEqual(self.web(self.A, "DELETE", f"/api/tx/{i}")[0], 404, i)
        draf_a = self.data[self.A]["draf"]
        for i in range(1, draf_a + 5):
            if i == draf_a:
                continue
            self.assertEqual(self.web(self.A, "POST", f"/api/drafts/{i}/simpan", {**ubah, "jumlah": 5})[0], 404, i)
            self.assertEqual(self.web(self.A, "DELETE", f"/api/drafts/{i}")[0], 404, i)
        bayar = {"request_id": UUID.format(99), "amount": 1, "paid_on": HARI}
        for u in (self.P, self.B):
            self.assertEqual(self.web(self.A, "POST", f"/api/receivables/{self.data[u]['piutang']}/payments", bayar)[0], 404)
            # request_id milik orang lain: ditolak tanpa isi piutang orang itu
            st, body = self.web(self.A, "POST", "/api/receivables", {
                "request_id": UUID.format(self.data[u]["k"]), "debtor": f"Penghutang{self.data[u]['k']}",
                "amount": self.data[u]["k"] * 50_000, "due_date": HARI})
            self.assertEqual(st, 409)
            self.assertNotIn("Penghutang", json.dumps(body))
        self.assertEqual({u: self.potret(u) for u in (self.P, self.B)}, sebelum)

    def test_kategori_tambahan_terpisah(self):
        cats = self.web(self.A, "GET", "/api/categories")[1]
        st, cats_a = self.web(self.A, "PUT", "/api/categories", cats + [
            {"jenis": "keluar", "kategori": "Hewan", "subkategori": "Kucing", "ikon": "pets"}])
        self.assertEqual(st, 200)
        kucing = next(c for c in cats_a if c["subkategori"] == "Kucing")
        self.assertEqual(kucing["milik"], "sendiri")
        for u in (self.P, self.B):
            self.assertNotIn("Kucing", json.dumps(self.web(u, "GET", "/api/categories")[1]))
        tx = {"jenis": "keluar", "jumlah": 5000, "kategori": "Hewan", "subkategori": "Kucing", "tanggal": HARI}
        self.assertEqual(self.web(self.B, "POST", "/api/tx", tx)[0], 400)
        self.assertEqual(self.web(self.A, "POST", "/api/tx", tx)[0], 201)
        # B mencoba mengganti nama kategori A dengan id tebakan: yang lahir kategori milik B sendiri
        cats_b = self.web(self.B, "GET", "/api/categories")[1]
        st, hasil_b = self.web(self.B, "PUT", "/api/categories", cats_b + [{**kucing, "subkategori": "Anjing"}])
        self.assertEqual(st, 200)
        self.assertIn("Kucing", json.dumps(self.web(self.A, "GET", "/api/categories")[1]))
        self.assertNotIn(kucing["id"], [c["id"] for c in hasil_b])
        # anggota tidak bisa mengubah atau menghapus kategori bawaan
        bawaan = [c for c in cats if c["milik"] == "bawaan"]
        cats_a = self.web(self.A, "GET", "/api/categories")[1]
        ubah = [{**c, "subkategori": c["subkategori"] + "X"} if c["milik"] == "bawaan" else c for c in cats_a]
        self.assertEqual(self.web(self.A, "PUT", "/api/categories", ubah[3:])[0], 200)  # bawaan dibuang dari daftar
        self.assertEqual([c for c in self.web(self.P, "GET", "/api/categories")[1]], cats)
        # ganti nama kategori sendiri hanya mengubah transaksi sendiri
        cats_a = self.web(self.A, "GET", "/api/categories")[1]
        self.web(self.A, "PUT", "/api/categories", [{**c, "subkategori": "Kucing Oren"} if c["id"] == kucing["id"] else c
                                                    for c in cats_a])
        with db.sebagai(self.A):
            self.assertIn("Kucing Oren", [t["subkategori"] for t in db.list_tx(HARI, HARI)])

    def test_push_perangkat_per_orang(self):
        config.GUFINN_PUSH_PUBLIC_KEY, config.GUFINN_PUSH_PRIVATE_KEY = "pub", "priv"
        self.addCleanup(setattr, config, "GUFINN_PUSH_PUBLIC_KEY", "")
        self.addCleanup(setattr, config, "GUFINN_PUSH_PRIVATE_KEY", "")
        alamat = {u: f"https://fcm.googleapis.com/fcm/send/{u}" for u in (self.P, self.A, self.B)}
        for u, e in alamat.items():
            body = {"endpoint": e, "keys": {"p256dh": "A" * 87, "auth": "B" * 22}}
            self.assertEqual(self.web(u, "POST", "/api/push/device", body)[0], 200)
        terkirim = []
        with unittest.mock.patch.object(push, "send", side_effect=lambda d, kind: terkirim.append((d["endpoint"], kind)) or True):
            self.assertEqual(self.web(self.A, "POST", "/api/push/test", {"endpoint": alamat[self.B]})[0], 404)
            self.assertEqual(self.web(self.A, "DELETE", "/api/push/device", {"endpoint": alamat[self.B]})[0], 200)
            self.assertEqual(len(self.potret(self.B)["push_devices"]), 1)
            self.assertEqual(self.web(self.A, "POST", "/api/tx", {"jenis": "masuk", "jumlah": 1_234_567, "kategori": "Gaji",
                                                                  "subkategori": "Umum", "tanggal": HARI})[0], 201)
            notif.proses()
            self.assertEqual(terkirim, [(alamat[self.A], "income")])
            # piutang jatuh tempo: tiap orang hanya ke perangkatnya sendiri
            terkirim.clear()
            push.tick(datetime.now(config.WIB).replace(hour=10))
            self.assertEqual(sorted(terkirim), sorted((alamat[u], "due") for u in (self.P, self.A, self.B)))

    def test_panel_wa_notifikasi_dan_orang(self):
        self.assertEqual(self.web(self.A, "POST", "/api/wa/pengaturan", {"aktif": False})[0], 403)
        self.assertTrue(wa.active())
        self.assertEqual(self.web(self.A, "POST", "/api/wa/pengaturan", {"laporan_harian": True})[0], 200)
        self.assertTrue(self.web(self.A, "GET", "/api/wa")[1]["laporan_harian"])
        for u in (self.P, self.B):
            self.assertFalse(self.web(u, "GET", "/api/wa")[1]["laporan_harian"])
        self.assertEqual(self.web(self.A, "POST", "/api/notifikasi", {"jenis": "pemasukan", "saluran": "whatsapp",
                                                                      "nyala": False})[0], 200)
        self.assertFalse(self.web(self.A, "GET", "/api/notifikasi")[1]["pemasukan"]["whatsapp"])
        self.assertTrue(self.web(self.B, "GET", "/api/notifikasi")[1]["pemasukan"]["whatsapp"])
        self.assertEqual(self.web(self.A, "POST", "/api/wa/uji", {})[0], 200)
        self.assertEqual(self.waha.sent[-1]["chatId"], NA + "@c.us")
        for path, body in (("/api/orang", None), ("/api/orang", {"nomor": "0833", "nama": "X"}),
                           (f"/api/orang/{self.B}", {"aktif": False})):
            self.assertEqual(self.web(self.A, "POST" if body else "GET", path, body)[0], 403)
        st, daftar = self.web(self.P, "GET", "/api/orang")
        self.assertEqual(st, 200)
        self.assertEqual([o["nomor"] for o in daftar], ["•••• " + OWNER[-4:], "•••• 1111", "•••• 2222"])
        self.assertEqual(set(daftar[1]), {"id", "nama", "peran", "nomor", "aktif", "diundang_at"})
        self.assertEqual(self.web(self.A, "GET", "/api/me")[1]["peran"], "anggota")
        self.assertEqual(self.web(self.P, "GET", "/api/me")[1]["peran"], "pemilik")

    def test_nonaktif_mencabut_akses_tanpa_menghapus(self):
        sebelum = self.potret(self.A)
        st, row = self.web(self.P, "POST", f"/api/orang/{self.A}", {"aktif": False})
        self.assertEqual((st, row["aktif"]), (200, False))
        self.assertEqual(self.web(self.A, "GET", "/api/drafts")[0], 401)
        self.chat(self.A, "NONAKTIF1", "bakso 20rb")
        self.assertEqual(self.kiriman(self.A), [])
        self.assertEqual(self.http("POST", "/api/web/wa-link", {"nomor": NA}, {"Origin": ORIGIN})[0], 200)
        wa.wait_idle()
        self.assertEqual(self.kiriman(self.A), [])
        with self.assertRaises(ValueError):
            wa.send_text(NA, "uji")
        self.assertEqual(self.potret(self.A), sebelum)
        self.assertEqual(self.web(self.P, "POST", f"/api/orang/{self.A}", {"aktif": True})[1]["aktif"], True)
        self.sesi[self.A] = self._masuk_tautan(self.A)
        self.assertEqual([d["id"] for d in self.web(self.A, "GET", "/api/drafts")[1]], [self.data[self.A]["draf"]])

    def test_tautan_masuk_milik_peminta(self):
        self.assertEqual(self.http("POST", "/api/web/wa-link", {"nomor": "0822 2222 2222"}, {"Origin": ORIGIN})[0], 200)
        wa.wait_idle()
        teks = self.kiriman(self.B)[-1]
        token = teks.split("?t=")[1].split()[0]
        st, _, headers = self.http("POST", "/api/web/wa-login", {"t": token}, {"Origin": ORIGIN})
        self.assertEqual(st, 200)
        sesi = {"Cookie": headers["Set-Cookie"].split(";", 1)[0], "Origin": ORIGIN}
        self.assertEqual(self.http("GET", "/api/me", headers=sesi)[1]["nama"], "Budi")
        self.assertEqual([d["id"] for d in self.http("GET", "/api/drafts", headers=sesi)[1]], [self.data[self.B]["draf"]])
        self.chat(self.A, "LINKA", "masuk web")
        token = self.kiriman(self.A)[-1].split("?t=")[1].split()[0]
        st, _, headers = self.http("POST", "/api/web/wa-login", {"t": token}, {"Origin": ORIGIN})
        self.assertEqual(self.http("GET", "/api/me", headers={"Cookie": headers["Set-Cookie"].split(";", 1)[0]})[1]["nama"],
                         "Ani")


class ChatTest(PemisahanBase):
    def test_kutipan_kartu_orang_lain_tidak_menyentuh_drafnya(self):
        kartu_b = next(m for m in self.waha.sent if m["chatId"] == NB + "@c.us" and "Draf baru" in m["text"])
        kartu_id = "GF%05d" % (self.waha.sent.index(kartu_b) + 1)
        with db.sebagai(self.B):
            self.assertEqual(db.draft_by_message(kartu_id)["id"], self.data[self.B]["draf"])
        sebelum = {u: self.potret(u) for u in (self.P, self.B)}
        for n, teks in enumerate(("ok", "batal", "ubah 40rb", "kategori", "dompet bca", "masuk", "keluar", "kategori parkir")):
            self.chat(self.A, f"KUT{n}", teks, kutip=kartu_id)
        self.assertEqual({u: self.potret(u) for u in (self.P, self.B)}, sebelum)
        self.assertEqual(self.kiriman(self.B), [])

    def test_perintah_chat_hanya_data_sendiri(self):
        sebelum = {u: self.potret(u) for u in (self.P, self.B)}
        b = self.data[self.B]
        for n, teks in enumerate(("draf", "ok semua", "hapus terakhir", "urungkan", "laporan", "minggu ini",
                                  "bulan ini", "kategori", "1", "dompet bca", "hapus", "menu", "orang")):
            self.chat(self.A, f"CMD{n}", teks)
        self.assertEqual({u: self.potret(u) for u in (self.P, self.B)}, sebelum)
        semua = "\n".join(self.kiriman(self.A))
        for jejak in ("111.111", "333.333", "Dompet1", "Dompet3", "Penghutang1", "Penghutang3", "Budi"):  # A = k 2
            self.assertNotIn(jejak, semua)
        self.assertEqual(self.kiriman(self.B) + self.kiriman(self.P), [])
        # daftar kategori bernomor milik B tidak bisa dipakai A
        self.chat(self.B, "PILIHB", "kategori")
        with db.sebagai(self.B):
            draf_b = db.get_draft(b["draf"])
        self.chat(self.A, "PILIHA", "2")
        self.assertIn("Angka saja belum cukup", self.kiriman(self.A)[-1])
        with db.sebagai(self.B):
            self.assertEqual(db.get_draft(b["draf"]), draf_b)

    def test_perintah_orang_khusus_pemilik(self):
        self.chat(self.A, "UNDANGA", "undang 0833 3333 3333 Cici")
        self.assertIn("khusus pemilik", self.kiriman(self.A)[-1])
        self.assertIsNone(db.pengguna_nomor("6283333333333"))
        self.chat(self.P, "UNDANGP", "undang 0833 3333 3333 Cici")
        self.assertIsNotNone(db.pengguna_nomor("6283333333333"))
        sambutan = [m["text"] for m in self.waha.sent if m["chatId"] == "6283333333333@c.us"]
        self.assertEqual(len(sambutan), 1)
        self.assertIn("Halo Cici", sambutan[0])
        self.assertIn("Cici diundang", self.kiriman(self.P)[-1])
        for jejak in ("Rp", "Ani", "Budi"):
            self.assertNotIn(jejak, sambutan[0])

    def test_nomor_tak_dikenal_diam(self):
        self.post_event(event("ASING", "kopi 20rb", frm="6289999999999@c.us"))
        self.assertEqual(self.waha.sent[self.n_kirim:], [])
        self.assertEqual(db.connect().execute("SELECT COUNT(*) FROM drafts").fetchone()[0], 3)

    def test_foto_dan_suara_milik_pengirim(self):
        self.waha.files["gufinn/struk.jpg"] = b"\xff\xd8struk"
        self.waha.files["gufinn/suara.oga"] = b"OggS"
        sebelum = {u: self.potret(u) for u in (self.P, self.B)}
        with unittest.mock.patch.object(ocr, "run", return_value=["INDOMARET", "TOTAL 87.500"]):
            self.post_event(event("FOTOA", "", frm=NA + "@c.us", message={"imageMessage": {"caption": ""}}, hasMedia=True,
                                  media={"url": "http://x/api/files/gufinn/struk.jpg", "mimetype": "image/jpeg"}))
        with unittest.mock.patch.object(stt, "run", return_value={"teks": "bensin lima puluh ribu", "detik": 3}):
            self.post_event(event("SUARAA", "", frm=NA + "@c.us", message={"audioMessage": {"seconds": 3}}, hasMedia=True,
                                  media={"url": "http://x/api/files/gufinn/suara.oga", "mimetype": "audio/ogg"}))
        self.assertEqual({u: self.potret(u) for u in (self.P, self.B)}, sebelum)
        with db.sebagai(self.A):
            self.assertEqual({d["sumber"] for d in db.list_drafts()}, {"teks", "struk", "suara"})
        self.assertEqual(self.kiriman(self.B) + self.kiriman(self.P), [])


class TerjadwalTest(PemisahanBase):
    def test_laporan_per_orang(self):
        for u in (self.P, self.A, self.B):
            db.setelan_set("laporan_harian", "1", u)
        now = datetime.combine(date.fromisoformat(HARI), datetime.min.time(), config.WIB).replace(hour=23, minute=1)
        report.tick(now.replace(hour=22))  # aktivasi pertama sebelum jam laporan
        report.tick(now)
        for u in (self.P, self.A, self.B):
            teks = [t for t in self.kiriman(u) if "*Laporan " in t]
            self.assertEqual(len(teks), 1, u)
            k = self.data[u]["k"]
            self.assertIn(f"Rp {k * 111_111 + (k * 10 + 4) * 1000:,}".replace(",", "."), teks[0])
            for lain in (self.P, self.A, self.B):
                if lain != u:
                    self.assertNotIn(f"{self.data[lain]['k'] * 111_111:,}".replace(",", "."), teks[0])
        report.tick(now)  # klaim per orang: tidak dikirim ulang
        self.assertEqual(sum(len([t for t in self.kiriman(u) if "*Laporan " in t]) for u in (self.P, self.A, self.B)), 3)

    def test_pengingat_piutang_dan_draf_per_orang(self):
        db.setelan_set("pengingat_tagihan", "1", self.B)
        db.setelan_set("notif_draf_whatsapp", "1", self.A)
        db.connect().execute("UPDATE drafts SET created_at='2000-01-01T00:00:00Z'")
        push.tick(datetime.now(config.WIB).replace(hour=20))
        piutang_b = [t for t in self.kiriman(self.B) if "Piutang jatuh tempo" in t]
        self.assertEqual(len(piutang_b), 1)
        self.assertIn("Penghutang3", piutang_b[0])  # B = k 3
        self.assertNotIn("Penghutang2", piutang_b[0])
        self.assertEqual([t for t in self.kiriman(self.A) if "Piutang" in t], [])
        self.assertEqual([t for t in self.kiriman(self.P) if "Piutang" in t], [])
        self.assertEqual(len([t for t in self.kiriman(self.A) if "draf belum disimpan" in t]), 1)
        push.tick(datetime.now(config.WIB).replace(hour=21))
        self.assertEqual(len([t for t in self.kiriman(self.B) if "Piutang jatuh tempo" in t]), 1)

    def test_pemasukan_web_ke_wa_pemiliknya_sekali(self):
        st, tx = self.web(self.A, "POST", "/api/tx", {"jenis": "masuk", "jumlah": 4_321_000, "kategori": "Gaji",
                                                      "subkategori": "Umum", "tanggal": HARI, "dompet": "BCA"})
        notif.proses()
        notif.proses()
        masuk = [t for t in self.kiriman(self.A) if "Pemasukan dicatat" in t]
        self.assertEqual(len(masuk), 1)
        self.assertIn("Rp 4.321.000", masuk[0])
        self.assertEqual([t for u in (self.P, self.B) for t in self.kiriman(u) if "Pemasukan" in t], [])
        # pemasukan dari chat sudah dibalas "Tersimpan", tidak ada pesan kedua
        self.chat(self.B, "GAJIB", "gaji 7jt")
        self.chat(self.B, "GAJIBOK", "ok")
        notif.proses()
        self.assertEqual([t for t in self.kiriman(self.B) if "Pemasukan dicatat" in t], [])


class LainTest(PemisahanBase):
    def test_plugin_hermes_hanya_pemilik(self):
        p = muat(db._path)
        out = json.loads(p.finnfinn_daftar_transaksi({"limit": 200}))
        self.assertEqual({t["id"] for t in out["transaksi"]}, {r[0] for r in db.connect().execute(
            "SELECT id FROM transactions WHERE user_id=? AND deleted_at IS NULL", (self.P,))})
        ringkas = json.loads(p.finnfinn_ringkasan({"periode": "hari_ini", "detail": True}))
        self.assertEqual(ringkas["keluar"], 111_111 + 14_000)
        for u in (self.A, self.B):
            tx = self.data[u]["tx"]
            self.assertFalse(json.loads(p.finnfinn_ubah_kategori({"transaksi_id": tx, "kategori": "Tagihan",
                                                                  "subkategori": "Listrik"}))["ok"])
            self.assertFalse(json.loads(p.finnfinn_hapus_transaksi({"transaksi_id": tx}))["ok"])
        cats = self.web(self.A, "GET", "/api/categories")[1]
        self.web(self.A, "PUT", "/api/categories", cats + [{"jenis": "keluar", "kategori": "Hewan", "subkategori": "Kucing"}])
        self.assertNotIn("Kucing", p.finnfinn_kategori({}))
        self.assertFalse(json.loads(p.finnfinn_catat_transaksi({"jenis": "keluar", "jumlah": 1000, "kategori": "Hewan",
                                                                "subkategori": "Kucing"}))["ok"])
        baru = json.loads(p.finnfinn_catat_transaksi({"jenis": "masuk", "jumlah": 9_000_000, "kategori": "Gaji",
                                                      "subkategori": "Umum"}))["transaksi"]
        self.assertEqual(db.connect().execute("SELECT user_id FROM transactions WHERE id=?", (baru["id"],)).fetchone()[0], self.P)
        notif.proses()
        self.assertEqual(len([t for t in self.kiriman(self.P) if "*Pemasukan dicatat* lewat Hermes" in t]), 1)
        self.assertEqual([t for u in (self.A, self.B) for t in self.kiriman(u)], [])

    def test_koreksi_dan_setelan_per_orang(self):
        with db.sebagai(self.A):
            db.tambah_koreksi("suara", "benzen", "bensin")
            db.setelan_set("anggaran_bulanan", "1000000")
        with db.sebagai(self.B):
            self.assertEqual(db.daftar_koreksi("suara"), [])
            self.assertIsNone(db.setelan("anggaran_bulanan"))
            db.tambah_koreksi("suara", "benzen", "benzena")
        with db.sebagai(self.A):
            self.assertEqual(db.daftar_koreksi("suara"), [{"salah": "benzen", "benar": "bensin", "jumlah": 1}])
        self.assertIsNone(db.meta_get("budget_bulanan"))
