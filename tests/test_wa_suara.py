"""Butir 4: pesan suara WhatsApp jadi teks di server."""
import itertools
import os
import unittest
import unittest.mock

from finnfinn import config, db, stt

from .test_wachat import ChatBase
from .wa_bantu import event

HERE = os.path.dirname(__file__)
_ids = itertools.count(1)


class SuaraTest(ChatBase):
    def voice(self, seconds=6, url="http://localhost:3000/api/files/gufinn/suara.oga"):
        self.waha.files["gufinn/suara.oga"] = b"OggS-suara"
        mid = f"V{next(_ids):05d}"
        self.post_event(event(mid, "", message={"audioMessage": {"seconds": seconds, "PTT": True}}, hasMedia=True,
                              media={"url": url, "mimetype": "audio/ogg; codecs=opus"}))
        return mid

    def test_suara_jadi_draf_dengan_transkrip(self):
        teks = "Kopi Tuku tiga puluh delapan ribu, bayar pakai GoPay."
        with unittest.mock.patch.object(stt, "run", return_value={"teks": teks, "detik": 4.2}) as run:
            self.voice()
        run.assert_called_once_with(b"OggS-suara")
        d = db.list_drafts()[0]
        self.assertEqual((d["jumlah"], d["sumber"], d["dompet"], d["catatan"], d["bukti"]), (38000, "suara", "GoPay", "Kopi Tuku", teks))
        self.assertIn(f'🎙 Aku dengar: "{teks}"', self.last())
        self.say("ok")
        tx = db.connect().execute("SELECT sumber, asal FROM transactions").fetchone()
        self.assertEqual(tuple(tx), ("teks", "whatsapp"))  # CHECK sumber tidak diubah; suara disimpan sebagai teks

    def test_tanpa_nominal_dan_hening(self):
        with unittest.mock.patch.object(stt, "run", return_value={"teks": "halo apa kabar", "detik": 2}):
            self.voice()
        self.assertIn("belum ada nominalnya", self.last())
        with unittest.mock.patch.object(stt, "run", return_value={"teks": " ", "detik": 2}):
            self.voice()
        self.assertIn("tidak terdengar jelas", self.last())
        self.assertEqual(db.list_drafts(), [])

    def test_batas_dua_menit_dan_sakelar(self):
        with unittest.mock.patch.object(stt, "run") as run:
            self.voice(seconds=130)
            self.assertIn("lebih dari 2 menit", self.last())
            config.WA_STT = False
            self.voice()
            self.assertIn("sedang tidak dibaca", self.last())
        run.assert_not_called()
        config.WA_STT = True
        with unittest.mock.patch.object(stt, "run", side_effect=ValueError("pesan suara lebih dari 2 menit")):
            self.voice(seconds=0)
        self.assertIn("lebih dari 2 menit", self.last())
        with unittest.mock.patch.object(stt, "run", side_effect=TimeoutError()):
            self.voice()
        self.assertIn("kelamaan", self.last())
        self.assertEqual(db.list_drafts(), [])


class AngkaTest(unittest.TestCase):
    def test_angka_dari_kata(self):
        cases = {
            "kopi dua puluh lima ribu pakai gopay": "kopi 25000 pakai gopay",
            "Bensin lima puluh ribu.": "Bensin 50000.",
            "gaji satu koma lima juta": "gaji 1500000",
            "parkir 20 ribu": "parkir 20 ribu",
            "seribu lima ratus": "1500",
            "dua ratus lima puluh ribu dana": "250000 dana",
            "satu juta dua ratus ribu": "1200000",
            "sate sebelas ribu": "sate 11000",
        }
        for spoken, want in cases.items():
            self.assertEqual(stt.angka_dari_kata(spoken), want)


@unittest.skipUnless(os.environ.get("FINNFINN_REAL_STT") == "1", "set FINNFINN_REAL_STT=1 di dalam image Docker")
class RealSttTest(unittest.TestCase):
    def test_suara_indonesia(self):
        with open(os.path.join(HERE, "fixtures", "wa", "suara-10s.ogg"), "rb") as f:
            out = stt.run(f.read())
        self.assertGreater(out["detik"], 5)
        self.assertIn("kopi", out["teks"].lower())
