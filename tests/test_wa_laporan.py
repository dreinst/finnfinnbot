"""Pengiriman terjadwal dan peringatan melalui WAHA tiruan."""
from datetime import datetime
from urllib.error import HTTPError, URLError
from unittest.mock import patch

from finnfinn import config, db, push, report, tg, wa

from .wa_bantu import OWNER, WaBase


class LaporanWaTest(WaBase):
    def test_timeout_baca_laporan_mempertahankan_klaim(self):
        db.meta_set("wa_laporan_harian", "1")
        now = datetime(2026, 9, 10, 23, 0, tzinfo=config.WIB)
        with patch.object(wa.urllib.request, "urlopen") as buka:
            baca = buka.return_value.__enter__.return_value.read
            baca.side_effect = TimeoutError
            report.tick(now)
            db.init(db._path)
            report.tick(now.replace(minute=1))
        self.assertEqual(baca.call_count, 1)
        self.assertFalse(db.claim("harian", "2026-09-10"))

    def test_koneksi_ditolak_dicoba_lagi_dengan_satu_log(self):
        db.meta_set("wa_laporan_harian", "1")
        now = datetime(2026, 9, 10, 23, 0, tzinfo=config.WIB)
        with self.assertLogs("finnfinn", "ERROR") as logs, patch.object(
                wa.urllib.request, "urlopen", side_effect=URLError(ConnectionRefusedError())) as buka:
            report.tick(now)
            report.tick(now.replace(minute=1))
        self.assertEqual(buka.call_count, 2)
        self.assertEqual(len(logs.output), 1)

    def test_http_503_melepas_klaim_laporan(self):
        db.meta_set("wa_laporan_harian", "1")
        now = datetime(2026, 9, 10, 23, 0, tzinfo=config.WIB)
        with patch.object(wa.urllib.request, "urlopen", side_effect=HTTPError("", 503, "", {}, None)):
            report.tick(now)
        self.assertTrue(db.claim("harian", "2026-09-10"))

    def test_aktivasi_baru_melewati_periode_lalu_dan_tetap_mengirim_jadwal_baru(self):
        awal = datetime(2027, 1, 3, 23, 0, tzinfo=config.WIB)
        report.tick(awal)
        db.init(db._path)
        report.tick(awal.replace(minute=5))
        self.assertEqual(len(self.waha.texts()), 1)
        self.assertIn("*Laporan mingguan", self.waha.texts()[0])

    def test_aktivasi_setelah_jam_laporan_harian_menunggu_esok(self):
        db.meta_set("wa_laporan_harian", "1")
        pertama = datetime(2026, 9, 10, 23, 1, tzinfo=config.WIB)
        report.tick(pertama)
        self.assertEqual(self.waha.sent, [])
        report.tick(pertama.replace(day=11, minute=0))
        self.assertEqual(len(self.waha.sent), 1)

    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, report, "_alert_at", report._alert_at)
        self.addCleanup(setattr, wa, "_send_error_at", wa._send_error_at)
        report._alert_at = None
        wa._send_error_at = None

    def test_harian_mingguan_bulanan_tahunan_dan_restart(self):
        db.claim("harian", "2026-12-30")
        db.meta_set("wa_laporan_harian", "1")
        now = datetime(2027, 1, 3, 23, 5, tzinfo=config.WIB)
        report.tick(now)
        teks = self.waha.texts()
        self.assertEqual(len(teks), 4)
        for judul in ("Laporan Minggu, 3 Jan", "Laporan mingguan, 28 Des-3 Jan", "Laporan bulanan, Desember 2026", "Ringkasan tahun 2026"):
            self.assertTrue(any(f"*{judul}" in t for t in teks))
        for t in teks:
            for potongan in ("<b>", "<pre>", "/budgetbaru", "—", "–"):
                self.assertNotIn(potongan, t)
        db.init(db._path)
        report.tick(now)
        self.assertEqual(self.waha.texts(), teks)
        self.assertEqual({m["chatId"] for m in self.waha.sent}, {OWNER + "@c.us"})

    def test_sakelar_harian_dan_pengingat_tamu_telegram(self):
        db.guest_upsert(42)
        db.guest_set_remind(42, True)
        config.TELEGRAM_ENABLED, config.OWNER_IDS, config.FIRST_OWNER = True, {1}, 1
        now = datetime(2026, 9, 10, 23, 0, tzinfo=config.WIB)
        with patch.object(tg, "tg_send") as send:
            report.tick(now)
            send.assert_called_once_with(42, report.REMINDER, buttons=report.BUKA_APP + [[report.REMIND_OFF]])
            self.assertEqual(self.waha.sent, [])
            db.meta_set("wa_laporan_harian", "1")
            report.tick(now)
            self.assertEqual(send.call_count, 1)
        self.assertIn("*Laporan ", self.waha.texts()[0])

    def test_jeda_setelah_penjadwalan_tidak_menghabiskan_klaim(self):
        db.meta_set("wa_laporan_harian", "1")
        now = datetime(2026, 9, 10, 23, 0, tzinfo=config.WIB)
        jobs = report.due(now)
        db.meta_set("wa_putus", "1")
        with patch.object(report, "due", return_value=jobs):
            report.tick(now)
        self.assertEqual(self.waha.sent, [])
        db.meta_set("wa_putus", "0")
        report.tick(now)
        self.assertEqual(len(self.waha.sent), 1)

    def test_alert_format_laju_dan_galat_pengiriman(self):
        report.alert("<b>Perhatian</b> <i>A &amp; B</i> <code>uji</code>")
        report.alert("Kedua")
        self.assertEqual(self.waha.texts(), ["*Perhatian* _A & B_ uji"])
        report._alert_at = None
        report.alert_error(ValueError("isi privat"))
        self.assertNotIn("isi privat", self.waha.texts()[-1])
        with patch.object(report, "alert") as alert:
            def gagal():
                raise wa.WahaError("WAHA HTTP 503")
            wa.enqueue_job(gagal, "uji")
            wa.wait_idle()
            report.alert_error(wa.WahaError("WAHA HTTP 503"))
            alert.assert_not_called()

    def test_piutang_tanpa_push_web_hanya_yang_jatuh_tempo_dan_bersisa(self):
        jam = datetime(2026, 9, 10, 9, 0, tzinfo=config.WIB)
        con = db.connect()
        con.execute("INSERT INTO receivables (id, request_id, debtor, amount, due_date, note) "
                    "VALUES (1, 'abc', 'Nama', 20000, '2026-09-10', '')")  # kolom ditulis: receivables kini punya user_id
        con.execute("INSERT INTO receivable_payments VALUES ('bayar', 1, 20000, '2026-09-10')")
        with patch.object(push, "enabled", return_value=False):
            push.tick(jam)
            db.meta_set("wa_pengingat_tagihan", "1")
            push.tick(jam)
            self.assertEqual(self.waha.sent, [])
            con.execute("UPDATE receivable_payments SET amount=15000")
            push.tick(jam.replace(hour=8))
            self.assertEqual(self.waha.sent, [])
            with patch.object(wa, "_request", side_effect=wa.WahaBelumTerkirim("WAHA HTTP 503")):
                push.tick(jam)
            push.tick(jam)
            push.tick(jam)
        self.assertEqual(len(self.waha.sent), 1)
        self.assertIn("*Piutang jatuh tempo hari ini*\n• Nama · sisa Rp 5.000\nLihat di web: ", self.waha.texts()[0])
