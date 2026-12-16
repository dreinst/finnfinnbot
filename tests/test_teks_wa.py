"""Teks chat WhatsApp: alias dompet, peringatan nominal, catatan, daftar kategori, laporan."""
from finnfinn import db, stt, wachat

from .test_wachat import ChatBase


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
