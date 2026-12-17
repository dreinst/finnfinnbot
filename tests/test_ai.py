import calendar
import json
import time
import unittest.mock
from datetime import timedelta

from finnfinn import ai, db, orang, proyeksi, report, wa, wachat
from finnfinn import teks_wa as tw

from .test_wachat import ChatBase


def content(text):
    return {"role": "assistant", "content": text}


def tool(name, args, call_id="panggil-1"):
    return {"role": "assistant", "content": "", "tool_calls": [{
        "id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


class AITest(ChatBase):
    def setUp(self):
        super().setUp()
        from finnfinn import config
        config.GUFINN_AI_BASE_URL = "https://kimi.example/v1"
        config.GUFINN_AI_API_KEY = "kunci-uji"
        config.GUFINN_AI_MODEL = "kimi-uji"

    def test_sapaan_dijawab_sebagai_gufinn_di_luar_transaksi(self):
        calls = []

        def jawab(messages):
            self.assertFalse(db.connect().in_transaction)
            calls.append(messages)
            return content("Halo! Aku Gufinn. Ada yang bisa kubantu?")

        with unittest.mock.patch.object(ai, "_request", side_effect=jawab):
            self.say("halo")
        self.assertEqual(self.last(), "Halo! Aku Gufinn. Ada yang bisa kubantu?")
        self.assertIn("Namamu Gufinn", calls[0][0]["content"])
        self.assertEqual(calls[0][-1], {"role": "user", "content": "halo"})
        with db.sebagai(db.PEMILIK):
            self.assertEqual(len(ai._history()), 2)

    def test_pertanyaan_bernominal_tidak_menjadi_draf(self):
        with unittest.mock.patch.object(ai, "_request", return_value=content("Kopi Rp 38.000 masih wajar.")):
            self.say("apakah kopi 38rb boros?")
        self.assertEqual(db.list_drafts(), [])
        self.assertEqual(self.last(), "Kopi Rp 38.000 masih wajar.")

    def test_model_memakai_hasil_alat_dan_konteks(self):
        with db.sebagai(db.PEMILIK):
            db.add_tx({"jenis": "keluar", "jumlah": 38000, "kategori": "Makanan & Minuman",
                       "subkategori": "Makan di luar", "catatan": "Kopi", "tanggal": wachat.hari_ini().isoformat()})
        responses = [tool("ringkasan_keuangan", {"periode": "bulan_ini"}),
                     content("Bulan ini keluar Rp 38.000 untuk kopi.")]
        with unittest.mock.patch.object(ai, "_request", side_effect=responses) as request:
            self.say("bagaimana bulan ini?")
        self.assertEqual(request.call_count, 2)
        second = request.call_args_list[1].args[0]
        self.assertEqual(second[-1]["role"], "tool")
        self.assertIn('"pengeluaran": 38000', second[-1]["content"])
        self.assertIn('"Makan di luar"', second[-1]["content"])
        self.assertEqual(self.last(), "Bulan ini keluar Rp 38.000 untuk kopi.")
        with unittest.mock.patch.object(ai, "_request", return_value=content("Masih Rp 38.000.")) as request:
            self.say("dan hari ini?")
        history = request.call_args.args[0]
        self.assertEqual(history[-3]["content"], "bagaimana bulan ini?")
        self.assertEqual(history[-2]["content"], "Bulan ini keluar Rp 38.000 untuk kopi.")

    def test_perintah_dan_pencatatan_tidak_memakai_model(self):
        with unittest.mock.patch.object(ai, "_request") as request:
            self.say("kopi 38rb")
            self.say("ok")
            self.say("menu")
            self.say("chat baru")
        request.assert_not_called()
        self.assertEqual(len(self.txs()), 1)
        self.assertIn("Konteks AI sudah dihapus", self.last())

    def test_perintah_cabang_proyeksi_dan_belajar_tidak_memakai_model(self):
        with unittest.mock.patch.object(ai, "_request") as request:
            for teks in ("bulan ini", "Bulan ini!", "laporan bulan ini", "bulan inii", "link", "login", "masuk web",
                         "bantuan", "?", "ingat", "catatan pakai gopay", "lupakan kopi", "percakapan baru", "1", "orang"):
                wa._sent.clear()  # batas kirim per menit tidak relevan di sini
                self.say(teks)
        request.assert_not_called()
        self.assertEqual(db.list_drafts(), [])

    def test_sapaan_atau_waktu_dengan_nominal_tetap_jadi_catatan(self):
        with unittest.mock.patch.object(ai, "_request") as request:
            for teks in ("pagi ini kopi 20rb", "halo parkir 5rb", "malam nasgor 30rb"):
                self.say(teks)
        request.assert_not_called()
        self.assertEqual(sorted(d["jumlah"] for d in db.list_drafts()), [5000, 20000, 30000])

    def test_chat_baru_dan_kedaluwarsa_menghapus_konteks(self):
        with db.sebagai(db.PEMILIK):
            ai.save_history("halo", "halo juga")
            self.assertEqual(len(ai._history()), 2)
            ai.reset_history()
            self.assertEqual(ai._history(), [])
            ai.save_history("halo", "halo juga")
            saved = json.loads(db.setelan("ai_riwayat"))
            saved["at"] = time.time() - ai.HISTORY_SECONDS - 1
            db.setelan_set("ai_riwayat", json.dumps(saved))
            self.assertEqual(ai._history(), [])

    def test_kegagalan_model_tidak_mengubah_riwayat_atau_draf(self):
        with unittest.mock.patch.object(ai, "_request", side_effect=ai.AIError("sibuk")):
            self.say("halo")
        self.assertIn("kesulitan menjawab", self.last())
        with db.sebagai(db.PEMILIK):
            self.assertEqual(ai._history(), [])
        self.assertEqual(db.list_drafts(), [])

    def test_tanda_pisah_panjang_dinormalisasi(self):
        with unittest.mock.patch.object(ai, "_request", return_value=content("Pemasukan — Rp 1.000\nPengeluaran – Rp 500")):
            self.say("halo")
        self.assertEqual(self.last(), "Pemasukan: Rp 1.000\nPengeluaran: Rp 500")

    def test_request_memakai_header_dan_batas_token_yang_diterima_model(self):
        response = unittest.mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps({"choices": [{"message": content("Halo")}]}).encode()
        with unittest.mock.patch.object(ai.urllib.request, "urlopen", return_value=response) as urlopen:
            self.assertEqual(ai._request([{"role": "user", "content": "halo"}])["content"], "Halo")
        request = urlopen.call_args.args[0]
        body = json.loads(request.data)
        self.assertEqual(request.get_header("User-agent"), "Mozilla/5.0")
        self.assertEqual(request.get_header("Authorization"), "Bearer kunci-uji")
        self.assertEqual((body["max_tokens"], body["reasoning_effort"]), (2048, "low"))
        self.assertEqual(body["temperature"], 1)
        self.assertTrue(body["tools"])


class AlatDataTest(ChatBase):
    def setUp(self):
        super().setUp()
        self.a = orang.undang("0811 1111 1111", "Ani")["id"]
        self.b = orang.undang("0822 2222 2222", "Budi")["id"]
        self.hari = wachat.hari_ini().isoformat()
        for uid, amount, note in ((self.a, 11111, "milik-a%_"), (self.b, 22222, "milik-b")):
            with db.sebagai(uid):
                db.add_tx({"jenis": "keluar", "jumlah": amount, "kategori": "Makanan & Minuman",
                           "subkategori": "Makan di luar", "catatan": note, "tanggal": self.hari})

    def test_ringkasan_dan_pencarian_hanya_membaca_pengguna_aktif(self):
        for uid, amount, other in ((self.a, 11111, "milik-b"), (self.b, 22222, "milik-a")):
            with db.sebagai(uid):
                ringkasan = ai._ringkasan({"periode": "hari_ini"})
                hasil = ai._transaksi({"kata": "milik"})
            self.assertEqual(ringkasan["pengeluaran"], amount)
            self.assertEqual(ringkasan["jumlah_transaksi"], 1)
            self.assertEqual([r["jumlah"] for r in hasil["transaksi"]], [amount])
            self.assertNotIn(other, json.dumps(hasil))

    def test_wildcard_pencarian_diperlakukan_sebagai_teks(self):
        with db.sebagai(self.a):
            hasil = ai._transaksi({"kata": "a%_"})
        self.assertEqual(len(hasil["transaksi"]), 1)
        self.assertEqual(hasil["transaksi"][0]["jumlah"], 11111)

    def test_alat_tidak_dikenal_dan_argumen_rusak_tidak_menulis_data(self):
        before = [dict(r) for r in db.connect().execute("SELECT * FROM transactions")]
        with db.sebagai(self.a):
            unknown = json.loads(ai._tool({"function": {"name": "hapus_semua", "arguments": "{}"}}))
            invalid = json.loads(ai._tool({"function": {"name": "cari_transaksi", "arguments": '{"batas":0}'}}))
            self.assertIn("error", ai._tool({"function": {"name": "cari_transaksi", "arguments": "{"}}))
        after = [dict(r) for r in db.connect().execute("SELECT * FROM transactions")]
        self.assertEqual(before, after)
        self.assertIn("error", unknown)
        self.assertIn("error", invalid)

    def test_riwayat_ai_terpisah_per_orang(self):
        with db.sebagai(self.a):
            ai.save_history("rahasia a", "jawaban a")
        with db.sebagai(self.b):
            self.assertEqual(ai._history(), [])
            ai.save_history("rahasia b", "jawaban b")
        with db.sebagai(self.a):
            self.assertEqual([m["content"] for m in ai._history()], ["rahasia a", "jawaban a"])

    def test_sisa_bulan_ini_sama_dengan_proyeksi_dan_laporan_bulan_ini(self):
        today = wachat.hari_ini()
        akhir = today.replace(day=calendar.monthrange(today.year, today.month)[1])
        with db.sebagai(self.a):
            db.add_tx({"jenis": "masuk", "jumlah": 500000, "kategori": "Pemasukan", "subkategori": "Gaji",
                       "catatan": "gaji", "tanggal": today.isoformat()})
            if akhir > today:  # rencana bulan ini: ikut sisa bersama, tidak ikut selisih sampai hari ini
                db.add_tx({"jenis": "keluar", "jumlah": 70000, "kategori": "Tagihan", "subkategori": "Listrik",
                           "catatan": "listrik", "tanggal": akhir.isoformat()})
            hasil = ai._ringkasan({"periode": "bulan_ini"})
            sisa = proyeksi.ringkasan(today)
            laporan = tw.bulanan(today.year, today.month, today)
            masuk, keluar = report.sums(today.replace(day=1).isoformat(), today.isoformat())[:2]
            self.assertNotIn("sisa_bulan_ini", ai._ringkasan({"periode": "bulan_ini", "kategori": "Makanan"}))
        self.assertEqual((hasil["pemasukan"], hasil["pengeluaran"]), (masuk, keluar))
        self.assertEqual(hasil["sisa_bulan_ini"]["nilai"], sisa["sisa"])
        self.assertIn(tw.rp(sisa["sisa"]), laporan)
        if akhir > today:
            self.assertEqual(hasil["selisih"] - 70000, hasil["sisa_bulan_ini"]["nilai"])

    def test_dompet_sama_dengan_daftar_dompet_web(self):
        today = wachat.hari_ini()
        with db.sebagai(self.a):
            db.add_tx({"jenis": "keluar", "jumlah": 40000, "kategori": "Makanan & Minuman", "subkategori": "Makan di luar",
                       "catatan": "rencana", "tanggal": (today + timedelta(days=40)).isoformat()})
            hasil = ai._dompet_anggaran({})["dompet"]
            web = db.wallet_totals(today.isoformat())
        self.assertEqual([(r["arus_bersih"], r["rencana"]) for r in hasil], [(r["total"], r["rencana"]) for r in web])
        self.assertEqual([r["arus_bersih"] for r in hasil], [-11111])
        self.assertEqual([r["rencana"] for r in hasil], [-40000])
