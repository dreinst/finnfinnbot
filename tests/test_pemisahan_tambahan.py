"""Tambahan dari audit: permintaan serentak dua orang, kiriman notifikasi saat proses mati, penonaktifan di tengah
pesan, dan bentuk nomor undangan."""
import json
import threading
import unittest.mock

from finnfinn import config, db, notif, orang, wa, wachat

from . import test_pemisahan as tp
from .test_pemisahan import HARI, PemisahanBase


class PemisahanTambahanTest(PemisahanBase):
    def test_serentak(self):
        from finnfinn import web
        patcher = unittest.mock.patch.object(web, "_allow", lambda *a: True)
        patcher.start()
        self.addCleanup(patcher.stop)
        salah = []
        penanda = {u: (f"Dompet{d['k']}", f"Penghutang{d['k']}") for u, d in self.data.items()}

        def kerja(u):
            lain = [p for v, pp in penanda.items() if v != u for p in pp]
            for _ in range(15):
                for path in ("/api/tx?from=%s&to=%s" % (HARI, HARI), "/api/wallets", "/api/receivables", "/api/trash",
                             "/api/drafts", "/api/categories", "/api/notifikasi"):
                    st, body = self.web(u, "GET", path)
                    teks = json.dumps(body)
                    if st != 200 or any(p in teks for p in lain):
                        salah.append((u, path, st))
        ts = [threading.Thread(target=kerja, args=(u,)) for u in self.data for _ in range(4)]
        for t in ts:
            t.start()
        for i in range(10):
            for u in self.data:
                self.chat(u, f"Z{u}{i}", "laporan")
        for t in ts:
            t.join()
        self.assertEqual(salah, [])
        for u in self.data:
            lain = [p for v, pp in penanda.items() if v != u for p in pp]
            for t in self.kiriman(u):
                self.assertFalse(any(p in t for p in lain), t)

    def test_notif_mati_saat_kirim_tidak_dobel(self):
        self.web(self.A, "POST", "/api/tx", {"jenis": "masuk", "jumlah": 4_321_000, "kategori": "Gaji",
                                             "subkategori": "Umum", "tanggal": HARI, "dompet": "BCA"})
        asli = wa.send_user

        def mati(u, teks):
            asli(u, teks)
            raise KeyboardInterrupt("proses dimatikan sesudah WAHA menerima")
        with unittest.mock.patch.object(wa, "send_user", mati):
            try:
                notif.proses()
            except KeyboardInterrupt:
                pass
        notif.proses()
        self.assertEqual(len([t for t in self.kiriman(self.A) if "Pemasukan dicatat" in t]), 1)

    def test_nonaktif_di_tengah_pesan_tidak_memberi_tahu_pemilik(self):
        asli = wachat.handle

        def handle(pesan):
            r = asli(pesan)
            orang.set_aktif(self.A, False)
            return r
        with unittest.mock.patch.object(wa, "handler", handle):
            self.chat(self.A, "NONAKTIF1", "kopi 12rb")
        self.assertEqual([t for t in self.kiriman(self.P) if "belum bisa kuproses" in t], [])


class NomorTest(unittest.TestCase):
    def test_bentuk_nomor(self):
        self.assertEqual(config.nomor_wa("+62 0812 3456 7890"), "6281234567890")
        self.assertEqual(config.nomor_wa("0062 812 3456 7890"), "6281234567890")
        self.assertEqual(config.nomor_wa("+81 90 1234 5678"), "819012345678")
        self.assertEqual(config.nomor_wa("0812 3456 7890"), "6281234567890")


class TerjadwalTanpaPenggunaTest(tp.TerjadwalTest):
    """Thread laporan dan push di produksi tidak punya pengguna aktif (tests/__init__ memasang pemilik di thread
    utama). Tes terjadwal diulang tanpa pengguna supaya jalur yang lupa memasang orang langsung gagal."""

    def run(self, result=None):
        with db.sebagai(None):
            return super().run(result)


class WebTanpaPenggunaTest(tp.WebTest):
    def run(self, result=None):
        with db.sebagai(None):
            return super().run(result)


class ChatTanpaPenggunaTest(tp.ChatTest):
    def run(self, result=None):
        with db.sebagai(None):
            return super().run(result)
