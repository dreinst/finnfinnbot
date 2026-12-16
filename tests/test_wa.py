"""Butir 1: penerima webhook WAHA dan klien kirim."""
import json
import logging
import time
import unittest.mock

from finnfinn import config, db, report, wa

from .wa_bantu import KUNCI, LAIN, OWNER, WaBase, event, sign


class WebhookTest(WaBase):
    def setUp(self):
        super().setUp()
        self.got = []
        self.old_handler = wa.handler
        wa.handler = self.got.append

    def tearDown(self):
        wa.handler = self.old_handler
        super().tearDown()

    def test_hmac_salah_kosong_dan_tidak_aktif(self):
        raw = json.dumps(event("A1", "kopi 20rb")).encode()
        base = {"Content-Type": "application/json"}
        self.assertEqual(self.http("POST", "/api/wa/webhook", raw=raw, headers=base)[0], 401)
        self.assertEqual(self.http("POST", "/api/wa/webhook", raw=raw, headers={**base, "X-Webhook-Hmac": ""})[0], 401)
        self.assertEqual(self.http("POST", "/api/wa/webhook", raw=raw, headers={**base, "X-Webhook-Hmac": sign(raw, "salah")})[0], 401)
        self.assertEqual(self.http("POST", "/api/wa/webhook", raw=raw + b" ", headers={**base, "X-Webhook-Hmac": sign(raw)})[0], 401)
        self.assertEqual(self.http("POST", "/api/wa/webhook", raw=raw, headers={**base, "X-Webhook-Hmac": "ä" * 10})[0], 401)
        config.WA_HMAC = ""
        self.assertEqual(self.http("POST", "/api/wa/webhook", raw=raw, headers={**base, "X-Webhook-Hmac": sign(raw, "")})[0], 404)
        self.assertEqual(self.got, [])

    def test_algoritma_harus_sesuai(self):
        raw = json.dumps(event("A2", "link")).encode()
        headers = {"X-Webhook-Hmac": sign(raw), "X-Webhook-Hmac-Algorithm": "sha256"}
        self.assertEqual(self.http("POST", "/api/wa/webhook", raw=raw, headers=headers)[0], 401)
        self.assertEqual(self.got, [])

    def test_identitas_pengirim_harus_utuh(self):
        self.post_event(event("P1", "link", frm=LAIN + "@c.us", alt=OWNER + "@c.us"))
        self.post_event(event("P2", "link", frm="123@lid", alt=LAIN + "@s.whatsapp.net"))
        self.assertEqual(wa.sender_number("x" + OWNER + "@c.us"), "")
        self.assertEqual(self.got, [])

    def test_bukan_json_terlalu_besar_dan_get(self):
        self.assertEqual(self.http("POST", "/api/wa/webhook", raw=b"bukan json", headers={"X-Webhook-Hmac": sign(b"bukan json")})[0], 400)
        self.assertEqual(self.http("POST", "/api/wa/webhook", raw=b"[1]", headers={"X-Webhook-Hmac": sign(b"[1]")})[0], 400)
        big = {"X-Webhook-Hmac": sign(b"x"), "Content-Length": str(wa.BODY_MAX + 1)}  # ditolak sebelum isinya dibaca
        self.assertEqual(self.http("POST", "/api/wa/webhook", raw=b"x", headers=big)[0], 413)
        self.assertEqual(self.http("GET", "/api/wa/webhook")[0], 404)

    def test_pesan_pemilik_sampai_ke_pengolah(self):
        self.assertEqual(self.post_event(event("A1", "kopi 20rb")), 200)
        self.assertEqual(len(self.got), 1)
        p = self.got[0]
        self.assertEqual((p["id"], p["nomor"], p["jenis"], p["teks"]), ("A1", OWNER, "teks", "kopi 20rb"))
        self.assertEqual(p["waktu"].tzinfo, config.WIB)

    def test_kiriman_ulang_tidak_dobel(self):
        ev = event("DOBEL1", "kopi 20rb")
        self.post_event(ev)
        self.post_event(ev)
        self.assertEqual(len(self.got), 1)

    def test_bukan_pemilik_diam_dan_log_tanpa_isi(self):
        with self.assertLogs("finnfinn.wa", logging.INFO) as logs:
            self.post_event(event("B1", "rahasia 99rb", frm=LAIN + "@c.us"))
        self.assertEqual(self.got, [])
        self.assertEqual(self.waha.sent, [])
        out = "\n".join(logs.output)
        self.assertNotIn("rahasia", out)
        self.assertNotIn(LAIN, out)
        self.assertIn("B1", out)

    def test_grup_status_saluran_dan_fromme_diabaikan(self):
        for n, frm in enumerate(("123@g.us", "status@broadcast", "1@newsletter", "9@broadcast")):
            self.post_event(event(f"G{n}", "kopi 20rb", frm=frm, alt=OWNER + "@s.whatsapp.net"))
        self.post_event(event("ME1", "kopi 20rb", from_me=True))
        self.post_event({"event": "message.ack", "session": "gufinn", "payload": {}})
        self.post_event(event("SES1", "kopi 20rb", session="kantor"))
        self.assertEqual(self.got, [])

    def test_lid_dengan_senderalt_berkode_perangkat(self):
        self.post_event(event("L1", "kopi 20rb", frm="111222333@lid", alt=OWNER + ":12@s.whatsapp.net"))
        self.assertEqual([p["nomor"] for p in self.got], [OWNER])
        self.assertFalse(any("/lids/" in path for _, path, _ in self.waha.requests))

    def test_lid_tanpa_senderalt_ditanya_lalu_dicache(self):
        self.waha.lids["444555@lid"] = OWNER + "@c.us"
        self.post_event(event("L2", "kopi 20rb", frm="444555@lid"))
        self.post_event(event("L3", "teh 5rb", frm="444555@lid"))
        self.assertEqual([p["id"] for p in self.got], ["L2", "L3"])
        self.assertEqual(sum("/lids/" in path for _, path, _ in self.waha.requests), 1)
        self.assertEqual(db.meta_get("wa_lid:444555@lid"), OWNER)

    def test_lid_tak_dikenal_diabaikan_dan_tidak_dihujani(self):
        self.post_event(event("L4", "kopi 20rb", frm="777@lid"))
        self.post_event(event("L5", "kopi 20rb", frm="777@lid"))
        self.assertEqual(self.got, [])
        self.assertEqual(sum("/lids/" in path for _, path, _ in self.waha.requests), 1)

    def test_pesan_basi_dan_milidetik(self):
        self.post_event(event("S1", "kopi 20rb", ts=time.time() - 25 * 3600))
        self.assertEqual(self.got, [])
        self.post_event(event("S2", "kopi 20rb", ts=time.time() * 1000))
        self.assertEqual([p["id"] for p in self.got], ["S2"])

    def test_kegagalan_dilaporkan_dan_antrean_jalan_terus(self):
        def boom(p):
            if p["id"] == "E1":
                raise RuntimeError("isi rahasia")
            self.got.append(p)
        wa.handler = boom
        with unittest.mock.patch.object(report, "alert") as alert, self.assertLogs("finnfinn.wa", logging.INFO) as logs:
            self.post_event(event("E1", "kopi 20rb"))
            self.post_event(event("E2", "teh 5rb"))
        self.assertEqual([p["id"] for p in self.got], ["E2"])
        alert.assert_called_once()
        self.assertNotIn("isi rahasia", alert.call_args[0][0])
        self.assertNotIn("isi rahasia", "\n".join(logs.output))

    def test_putus_dari_web_berhenti_membaca_dan_mengirim(self):
        db.meta_set("wa_putus", "1")
        self.post_event(event("P1", "kopi 20rb"))
        self.assertEqual(self.got, [])
        self.assertEqual(wa.send_text(OWNER, "halo"), "")
        self.assertEqual(self.waha.sent, [])

    def test_isi_media_dan_kutipan(self):
        img = {"imageMessage": {"caption": "gopay", "contextInfo": {"stanzaID": "Q1"}}}
        self.post_event(event("M1", message=img, hasMedia=True, media={"url": "http://localhost:3000/api/files/gufinn/a.jpg", "mimetype": "image/jpeg"}))
        audio = {"audioMessage": {"seconds": 7, "PTT": True}}
        self.post_event(event("M2", message=audio, hasMedia=True, media={"url": "http://x/api/files/gufinn/b.oga", "mimetype": "audio/ogg; codecs=opus"}))
        ext = {"extendedTextMessage": {"text": "ok", "contextInfo": {"stanzaId": "GF00001"}}}
        self.post_event(event("M3", message=ext))
        self.post_event(event("M4", message={"stickerMessage": {}}, hasMedia=True, media={"mimetype": "image/webp"}))
        self.post_event(event("M5", message={"ephemeralMessage": {"message": {"conversation": "teh 5rb"}}}))
        got = {p["id"]: p for p in self.got}
        self.assertEqual((got["M1"]["jenis"], got["M1"]["teks"], got["M1"]["kutip"]), ("gambar", "gopay", "Q1"))
        self.assertEqual((got["M2"]["jenis"], got["M2"]["detik"]), ("suara", 7))
        self.assertEqual((got["M3"]["jenis"], got["M3"]["kutip"]), ("teks", "GF00001"))
        self.assertEqual(got["M4"]["jenis"], "lain")
        self.assertEqual(got["M5"]["teks"], "teh 5rb")


class KlienTest(WaBase):
    def test_send_text_hanya_ke_pemilik_tanpa_pratinjau(self):
        with self.assertLogs("finnfinn.wa", logging.INFO) as logs:
            logging.getLogger("finnfinn.wa").info("mulai")
            mid = wa.send_text(OWNER, "halo", reply_to="false_x@c.us_AAA")
        self.assertEqual(mid, "GF00001")
        body = self.waha.sent[0]
        self.assertEqual((body["chatId"], body["linkPreview"], body["reply_to"], body["session"]),
                         (OWNER + "@c.us", False, "false_x@c.us_AAA", "gufinn"))
        self.assertTrue(all(key == KUNCI for _, _, key in self.waha.requests))
        self.assertNotIn(KUNCI, "\n".join(logs.output))
        with self.assertRaises(ValueError):
            wa.send_text(LAIN, "halo")
        self.assertEqual(len(self.waha.sent), 1)

    def test_kutipan_ditolak_tetap_terkirim(self):
        self.waha.reject_reply_to = True
        self.assertEqual(wa.send_text(OWNER, "halo", reply_to="false_x@c.us_AAA"), "GF00001")
        self.assertNotIn("reply_to", self.waha.sent[0])

    def test_kunci_salah_jadi_galat_tanpa_kunci(self):
        config.WAHA_API_KEY = "kunci-lain-yang-rahasia"
        with self.assertRaises(wa.WahaError) as cm:
            wa.send_text(OWNER, "halo")
        self.assertNotIn("kunci-lain", str(cm.exception))

    def test_batas_kirim_per_menit(self):
        sleeps = []
        with unittest.mock.patch.object(wa, "SEND_PER_MIN", 3), unittest.mock.patch.object(wa.time, "sleep", sleeps.append):
            for _ in range(4):
                wa.send_text(OWNER, "x")
        self.assertEqual(len(sleeps), 1)
        self.assertGreater(sleeps[0], 50)

    def test_unduh_media_host_diganti_dan_dibatasi(self):
        self.waha.files["gufinn/a.jpg"] = b"\xff\xd8gambar"
        self.assertEqual(wa.download_media("http://localhost:3000/api/files/gufinn/a.jpg"), b"\xff\xd8gambar")
        self.waha.files["gufinn/besar.jpg"] = b"x" * 101
        with self.assertRaises(ValueError):
            wa.download_media("http://localhost:3000/api/files/gufinn/besar.jpg", max_bytes=100)
        with self.assertRaises(ValueError):
            wa.download_media("http://localhost:3000/api/sessions/gufinn")
        with self.assertRaises(ValueError):
            wa.download_media("http://localhost:3000/api/files/../sessions")

    def test_status_sesi(self):
        self.assertEqual(wa.session_status(), {"status": "WORKING", "nomor": "6281200000001"})
        config.WAHA_URL = "http://127.0.0.1:9"
        self.assertEqual(wa.session_status()["status"], "TIDAK_TERJANGKAU")

    def test_short_id(self):
        self.assertEqual(wa.short_id("true_628@c.us_3EB0ABC"), "3EB0ABC")
        self.assertEqual(wa.short_id("false_1@g.us_3EB0ABC_628@lid"), "3EB0ABC")
        self.assertEqual(wa.short_id("3EB0ABC"), "3EB0ABC")
        self.assertEqual(wa.short_id({"_serialized": "true_1@c.us_XYZ"}), "XYZ")
        self.assertEqual(config.nomor_wa("0812-3456-7890"), OWNER)
        self.assertEqual(config.nomor_wa("+62 812 3456 7890"), OWNER)
        self.assertEqual(config.nomor_wa("812 3456 7890"), OWNER)
        self.assertEqual(config.nomor_wa("123"), "")
