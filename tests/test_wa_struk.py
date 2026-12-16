"""Butir 3: foto struk lewat WhatsApp."""
import itertools
import os
import unittest.mock

from finnfinn import config, db, ocr, wachat

from .test_wachat import ChatBase
from .wa_bantu import event

HERE = os.path.dirname(__file__)
_ids = itertools.count(1)


def fixture(name):
    with open(os.path.join(HERE, "fixtures", "receipts", name)) as f:
        return [line.rstrip("\n") for line in f]


class StrukTest(ChatBase):
    def photo(self, caption="", url="http://localhost:3000/api/files/gufinn/struk.jpg", data=b"\xff\xd8struk"):
        if data is not None:
            self.waha.files["gufinn/struk.jpg"] = data
        mid = f"F{next(_ids):05d}"
        media = {"url": url, "mimetype": "image/jpeg"} if url else {"url": None, "mimetype": "image/jpeg"}
        self.post_event(event(mid, caption, message={"imageMessage": {"caption": caption}}, hasMedia=True, media=media))
        return mid

    def test_struk_jadi_draf_dengan_keterangan_dompet(self):
        with unittest.mock.patch.object(ocr, "run", return_value=fixture("01.txt")) as run:
            self.photo("pakai gopay")
        run.assert_called_once_with(b"\xff\xd8struk")
        d = db.list_drafts()[0]
        self.assertEqual((d["jumlah"], d["sumber"], d["dompet"], d["catatan"], d["subkategori"], d["tanggal"], d["waktu"]),
                         (87500, "struk", "GoPay", "Indomaret", "Groceries", "2026-09-06", "19:42"))
        self.assertIn("Dari foto struk 🧾", self.last())
        self.say("ok")
        tx = db.connect().execute("SELECT * FROM transactions").fetchone()
        self.assertEqual((tx["sumber"], tx["asal"], tx["jumlah"]), ("struk", "whatsapp", 87500))

    def test_keterangan_jadi_catatan(self):
        with unittest.mock.patch.object(ocr, "run", return_value=fixture("01.txt")):
            self.photo("belanja bulanan bca")
        d = db.list_drafts()[0]
        self.assertEqual((d["catatan"], d["dompet"], d["bukti"]), ("Belanja bulanan", "BCA", "belanja bulanan bca"))

    def test_total_tidak_terbaca_jadi_draf_tanpa_nominal(self):
        with unittest.mock.patch.object(ocr, "run", return_value=["TOKO MAJU", "TERIMA KASIH"]):
            self.photo()
        d = db.list_drafts()[0]
        self.assertIsNone(d["jumlah"])
        self.assertIn("Total belum terbaca dari struk.", self.last())
        self.assertIn("Balas *ubah 38rb*", self.last())
        self.say("ok")
        self.assertIn("Nominalnya belum ada", self.last())
        self.say("ubah 45rb")
        self.say("kategori belanja")
        self.say("1")
        self.say("ok")
        self.assertEqual(db.connect().execute("SELECT jumlah FROM transactions").fetchone()[0], 45000)

    def test_nominal_dari_keterangan_kalau_struk_gagal(self):
        with unittest.mock.patch.object(ocr, "run", return_value=[]):
            self.photo("parkir 5rb")
        d = db.list_drafts()[0]
        self.assertEqual((d["jumlah"], d["subkategori"]), (5000, "Parkir"))

    def test_galat_dibalas_tanpa_draf(self):
        cases = [(TimeoutError(), "kelamaan"), (ValueError("bukan gambar"), "bukan gambar"), (RuntimeError("x"), "kurang jelas")]
        for err, kata in cases:
            with unittest.mock.patch.object(ocr, "run", side_effect=err):
                self.photo()
            self.assertIn(kata, self.last())
        self.assertEqual(db.list_drafts(), [])

    def test_sibuk_lalu_berhasil(self):
        with unittest.mock.patch.object(ocr, "run", side_effect=[ocr.Busy(), fixture("01.txt")]), \
                unittest.mock.patch.object(wachat.time, "sleep") as sleep:
            self.photo()
        sleep.assert_called_once()
        self.assertEqual(db.list_drafts()[0]["jumlah"], 87500)

    def test_media_hilang_terlalu_besar_dan_ocr_mati(self):
        with unittest.mock.patch.object(ocr, "run") as run:
            self.photo(url=None)
            self.assertIn("belum sampai", self.last())
            with unittest.mock.patch.object(wachat.wa, "MEDIA_MAX", 4):
                self.photo()
            self.assertIn("terlalu besar", self.last())
            self.photo(url="http://localhost:3000/api/files/gufinn/tidak-ada.jpg", data=None)
            self.assertIn("tidak bisa kuambil", self.last())
            config.OCR_ENABLED = False
            self.photo()
            self.assertIn("nonaktif", self.last())
        run.assert_not_called()
        self.assertEqual(db.list_drafts(), [])
