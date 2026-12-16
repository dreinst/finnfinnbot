"""Butir 4: pesan suara WhatsApp jadi teks di server."""
import itertools
import os
import unittest
import unittest.mock
from datetime import timedelta

from finnfinn import config, db, stt, wachat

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
        self.assertIn(f'🎧 _"{teks}"_', self.last())
        self.say("ok")
        tx = db.connect().execute("SELECT sumber, asal FROM transactions").fetchone()
        self.assertEqual(tuple(tx), ("teks", "whatsapp"))  # CHECK sumber tidak diubah; suara disimpan sebagai teks

    def test_tanpa_nominal_dan_hening(self):
        with unittest.mock.patch.object(stt, "run", return_value={"teks": "halo apa kabar", "detik": 2}):
            self.voice()
        self.assertIn("belum menangkap nominalnya", self.last())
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


class KoreksiEjaanTest(unittest.TestCase):
    def test_kata_dan_angka(self):
        cases = {
            "Benzen lima puluh ribu": "bensin 50000",
            "Belanja 1 juta 200 ribu dari BCA": "Belanja 1200 ribu dari BCA",
            "bayar kos satu juta lima ratus ribule via PCA": "bayar kos 1500000 via bca",
            "Rokok 30-88 ribu.": "Rokok 38 ribu.",
            "makan malam 40-lima ribu": "makan malam 45 ribu",
            "makan malam 40 lima ribu": "makan malam 40 5000",  # ambigu: dibiarkan, kartu memperingatkan dua angka
            "nasi 30-2 ribu": "nasi 32 ribu",
            "pulsa 20,5 ribu": "pulsa 20,5 ribu",
            "tiket 30-50 ribu": "tiket 30-50 ribu",
            "gaji 5 juta": "gaji 5 juta",
            "beli 3 100rb": "beli 3 100rb",
            "parkir dua pulut ribu pakai patai": "parkir 20000 pakai pakai",
            "sewa 1 juta 500000": "sewa 1500000",
        }
        for ucapan, hasil in cases.items():
            self.assertEqual(stt.angka(stt.angka_dari_kata(stt.kata(ucapan))), hasil, ucapan)

    def test_dua_angka_tidak_digabung(self):
        for ucapan in ("10 juta 2025", "1 juta 2026", "2 juta 15000 parkir", "2 juta 5000", "1 juta 1500", "2 juta 150500"):
            self.assertEqual(stt.angka(ucapan), ucapan)
        self.assertEqual(stt.angka("1 juta 500000"), "1500000")

    def test_ejaan_tidak_merusak_kata_biasa(self):
        for ucapan in ("bengkel ribo", "toko rebu jaya", "dari CA", "via ca", "pakai oto", "ganti oli di ribuh motor"):
            self.assertEqual(stt.kata(ucapan), ucapan)
        for ucapan, hasil in (("parkir 2 rebu", "parkir 2 ribu"), ("kopi dua puluh ribo", "kopi dua puluh ribu"),
                              ("kopi seratus ribuh", "kopi seratus ribu"), ("20rebu", "20ribu"),
                              ("1,5 ribule", "1,5 ribu")):
            self.assertEqual(stt.kata(ucapan), hasil)

    def test_parameter_transkripsi(self):
        model = unittest.mock.MagicMock()
        model.return_value.transcribe.return_value = ([], None)
        palsu = unittest.mock.MagicMock(WhisperModel=model, decode_audio=lambda *a, **k: [0] * 16000)
        conn = unittest.mock.MagicMock()
        with unittest.mock.patch.dict("sys.modules", {"faster_whisper": palsu}):
            stt._child(conn, b"x", "small", 2, stt.HOTWORDS + " kopitiam")
        kw = model.return_value.transcribe.call_args.kwargs
        self.assertEqual((kw["beam_size"], kw["vad_filter"], kw["condition_on_previous_text"], kw["hotwords"]),
                         (1, True, False, stt.HOTWORDS + " kopitiam"))
        self.assertNotIn("initial_prompt", kw)
        self.assertEqual(conn.send.call_args.args[0]["detik"], 1.0)


class KoreksiDrafTest(ChatBase):
    def voice(self, teks):
        with unittest.mock.patch.object(stt, "run", return_value={"teks": teks, "detik": 3}):
            SuaraTest.voice(self)

    def test_ejaan_dibetulkan_bukti_tetap_asli(self):
        self.voice("Benzen lima puluh ribu pakai deena")
        d = db.latest_draft()
        self.assertEqual((d["catatan"], d["jumlah"], d["dompet"], d["subkategori"], d["bukti"]),
                         ("Bensin", 50000, "DANA", "BBM", "Benzen lima puluh ribu pakai deena"))

    def test_empat_digit_ribu_diperingatkan(self):
        for teks in ("rokok 3088 ribu", "rokok 3088 rebu", "rokok 3.088 ribu"):
            self.voice(teks)
            self.assertIn("Cek lagi sebelum", self.last(), teks)
        for i in range(4):  # ada riwayat: peringatan juga muncul lewat kebiasaan
            db.add_tx({"jenis": "keluar", "jumlah": 3_000_000, "kategori": "Transportasi", "subkategori": "BBM",
                       "tanggal": (wachat.hari_ini() - timedelta(i + 1)).isoformat()})
        self.voice("bensin 3088 ribu")
        self.assertIn("Biasanya sekitar", self.last())
        self.voice("bensin 1 juta 200 ribu")  # angka yang digabung dari juta dan ribu bukan artefak
        self.assertNotIn("⚠️", self.last())

    def test_juta_diikuti_angka_lain_tetap_diperingatkan(self):
        for teks, jumlah in (("parkir 2 juta 5000", 2_000_000), ("parkir 2 juta 15000", 2_000_000),
                             ("parkir 1 juta 1500", 1_000_000)):
            self.voice(teks)
            self.assertEqual(db.latest_draft()["jumlah"], jumlah, teks)
            self.assertIn("Ada 2 angka", self.last(), teks)
        for teks, jumlah in (("sewa 10 juta 2025", 10_000_000), ("sewa 1 juta 2026", 1_000_000)):  # tahun
            self.voice(teks)
            self.assertEqual(db.latest_draft()["jumlah"], jumlah, teks)

    def test_ubah_juta_ribu(self):
        self.say("sewa 1jt")
        self.say("ubah 1 juta 200 ribu")
        self.assertEqual([d["jumlah"] for d in db.list_drafts()], [1200000])


@unittest.skipUnless(os.environ.get("FINNFINN_REAL_STT") == "1", "set FINNFINN_REAL_STT=1 di dalam image Docker")
class RealSttTest(unittest.TestCase):
    def test_suara_indonesia(self):
        with open(os.path.join(HERE, "fixtures", "wa", "suara-10s.ogg"), "rb") as f:
            out = stt.run(f.read())
        self.assertGreater(out["detik"], 5)
        self.assertIn("kopi", out["teks"].lower())
