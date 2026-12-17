"""Plugin Hermes (Tanya Gufinn) membaca database yang sama, jadi wajib menghormati Sampah."""
import importlib.util
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import timedelta

from finnfinn import config, db

from .wa_bantu import WaBase

PLUGIN = os.path.join(os.path.dirname(__file__), "..", "hermes-plugin", "finnfinn", "__init__.py")


def muat(path):
    spec = importlib.util.spec_from_file_location("gufinn_hermes", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.DB = path
    return mod


class PluginTest(WaBase):
    def setUp(self):
        super().setUp()
        self.p = muat(db._path)
        self.hari = self.p._range("hari_ini")[0].isoformat()
        dasar = {"jenis": "keluar", "kategori": "Makanan & Minuman", "subkategori": "Makan di luar", "tanggal": self.hari}
        self.aktif = db.add_tx({**dasar, "jumlah": 38000})["id"]
        self.sampah = db.add_tx({**dasar, "jumlah": 3_088_000})["id"]
        db.delete_tx(self.sampah)

    def panggil(self, fn, **args):
        return json.loads(getattr(self.p, fn)(args))

    def test_ringkasan_dan_daftar_tanpa_sampah(self):
        r = self.panggil("finnfinn_ringkasan", periode="hari_ini", detail=True)
        self.assertEqual((r["keluar"], len(r["transaksi"])), (38000, 1))
        for args in ({}, {"periode": "hari_ini", "jenis": "keluar", "kategori": "Makan"}):
            d = self.panggil("finnfinn_daftar_transaksi", **args)
            self.assertEqual([t["id"] for t in d["transaksi"]], [self.aktif])

    def test_ubah_menolak_sampah_dan_kategori_nonaktif(self):
        arg = {"kategori": "Transportasi", "subkategori": "Parkir"}
        out = self.panggil("finnfinn_ubah_kategori", transaksi_id=self.sampah, **arg)
        self.assertEqual(out, {"ok": False, "error": "transaksi ada di Sampah, pulihkan dulu di web"})
        self.assertEqual(db.list_trash()[0]["subkategori"], "Makan di luar")
        self.assertTrue(self.panggil("finnfinn_ubah_kategori", transaksi_id=self.aktif, **arg)["ok"])
        db.connect().execute("UPDATE categories SET aktif=0 WHERE subkategori='BBM'")
        arg["subkategori"] = "BBM"
        self.assertFalse(self.panggil("finnfinn_ubah_kategori", transaksi_id=self.aktif, **arg)["ok"])
        self.assertFalse(self.panggil("finnfinn_catat_transaksi", jenis="keluar", jumlah=1000, **arg)["ok"])

    def test_hapus_masuk_sampah_dan_bisa_dipulihkan(self):
        out = self.panggil("finnfinn_hapus_transaksi", transaksi_id=self.aktif)
        self.assertTrue(out["ok"])
        self.assertEqual(out["dipindah_ke_sampah"]["id"], self.aktif)
        self.assertIn(self.aktif, [t["id"] for t in db.list_trash()])
        self.assertFalse(self.panggil("finnfinn_hapus_transaksi", transaksi_id=self.aktif)["ok"])
        config.DEV_NO_AUTH, config.OWNER_IDS = True, {0}
        status = self.http("POST", f"/api/trash/{self.aktif}/restore", body={}, headers={"Origin": config.GUFINN_ORIGIN})[0]
        self.assertEqual(status, 200)
        self.assertEqual(db.get_tx(self.aktif)["jumlah"], 38000)

    def test_catat_tanggal_lampau_tanpa_jam(self):
        arg = {"jenis": "keluar", "jumlah": 1000, "kategori": "Transportasi", "subkategori": "Parkir"}
        lampau = (self.p._range("hari_ini")[0] - timedelta(3)).isoformat()
        self.assertEqual(self.panggil("finnfinn_catat_transaksi", tanggal=lampau, **arg)["transaksi"]["waktu"], "")
        self.assertRegex(self.panggil("finnfinn_catat_transaksi", **arg)["transaksi"]["waktu"], r"^\d\d:\d\d$")


class DatabaseLamaTest(unittest.TestCase):
    """Salinan cadangan lama tanpa kolom deleted_at: baca jalan, hapus ditolak (jangan DELETE permanen)."""

    def test_tanpa_deleted_at(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "lama.db")
        con = sqlite3.connect(path)
        con.executescript(
            "CREATE TABLE transactions (id INTEGER PRIMARY KEY, jenis TEXT, jumlah INTEGER, kategori TEXT, "
            "subkategori TEXT, catatan TEXT, tanggal TEXT, waktu TEXT, sumber TEXT, updated_at TEXT);")
        p = muat(path)
        hari = p._range("hari_ini")[0].isoformat()
        con.execute("INSERT INTO transactions VALUES (1,'keluar',5000,'Transportasi','Parkir','',?, '', 'teks', '')", (hari,))
        con.commit()
        con.close()
        self.assertEqual(json.loads(p.finnfinn_ringkasan({"periode": "hari_ini"}))["keluar"], 5000)
        self.assertEqual(json.loads(p.finnfinn_daftar_transaksi({}))["n"], 1)
        out = json.loads(p.finnfinn_hapus_transaksi({"transaksi_id": 1}))
        self.assertEqual(out, {"ok": False, "error": "database Gufinn belum diperbarui, hapus lewat web"})
        self.assertEqual(json.loads(p.finnfinn_daftar_transaksi({}))["n"], 1)
