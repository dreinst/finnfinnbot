"""Klaim sub VAPID yang diterima py_vapid dan Apple, galat VAPID yang jelas, dan pemeriksaan pasangan kunci."""
import base64
import importlib.util
import json
import logging
import unittest
from unittest import mock

from finnfinn import config, push

from .wa_bantu import ORIGIN, WaBase

ADA_VAPID = importlib.util.find_spec("py_vapid") is not None and importlib.util.find_spec("pywebpush") is not None
ENDPOINT = "https://web.push.apple.com/QWERTY"
P256DH = "B" + "A" * 86
AUTH = "A" * 22


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def pasangan_kunci():
    """→ (publik base64url titik tak terkompres, privat base64url DER) seperti yang dipakai di environment."""
    from cryptography.hazmat.primitives import serialization
    from py_vapid import Vapid

    v = Vapid()
    v.generate_keys()
    pub = v.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    der = v.private_key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption())
    return b64(pub), b64(der)


class SubTest(unittest.TestCase):
    def setUp(self):
        self.saved = (config.GUFINN_ORIGIN, config.GUFINN_PUSH_CONTACT)
        config.GUFINN_PUSH_CONTACT = ""

    def tearDown(self):
        config.GUFINN_ORIGIN, config.GUFINN_PUSH_CONTACT = self.saved

    def sub(self, origin, kontak=""):
        config.GUFINN_ORIGIN, config.GUFINN_PUSH_CONTACT = origin, kontak
        return push.vapid_sub()

    def test_origin_jadi_https_host_tanpa_port_dan_path(self):
        self.assertEqual(self.sub("https://gufinn.example.com"), "https://gufinn.example.com")
        self.assertEqual(self.sub("https://gufinn.example.com:8443"), "https://gufinn.example.com")
        self.assertEqual(self.sub("https://Gufinn.Example.com/gufinn/"), "https://gufinn.example.com")
        self.assertEqual(self.sub("https://user@gufinn.example.com"), "https://gufinn.example.com")

    def test_origin_tidak_sah_tanpa_kontak(self):
        for origin in ("http://gufinn.example.com", "http://localhost:8080", "", "https://localhost", "gufinn.example.com",
                       "https://[::1]:8443"):
            self.assertIsNone(self.sub(origin), origin)

    def test_kontak_email_didahulukan(self):
        self.assertEqual(self.sub("http://localhost:8080", "admin@gufinn.example"), "mailto:admin@gufinn.example")
        self.assertEqual(self.sub("https://a.example", "mailto:admin@gufinn.example"), "mailto:admin@gufinn.example")
        # Kontak yang bukan email diabaikan, origin dipakai.
        self.assertEqual(self.sub("https://a.example:1", "bukan email"), "https://a.example")
        self.assertEqual(self.sub("https://a.example", "x@y"), "https://a.example")

    @unittest.skipUnless(ADA_VAPID, "pywebpush tidak terpasang")
    def test_py_vapid_menerima_hasilnya_dan_menolak_origin_mentah(self):
        from py_vapid import Vapid, VapidException

        v = Vapid()
        v.generate_keys()
        mentah = "https://gufinn.example.com:8443"
        with self.assertRaises(VapidException):  # bug lama: GUFINN_ORIGIN dengan port langsung dipakai sebagai sub
            v.sign({"sub": mentah, "aud": "https://web.push.apple.com"})
        for kontak in ("", "admin@gufinn.example"):
            self.assertIn("Authorization", v.sign({"sub": self.sub(mentah, kontak), "aud": "https://web.push.apple.com"}))


@unittest.skipUnless(ADA_VAPID, "pywebpush tidak terpasang")
class KirimTest(WaBase):
    def setUp(self):
        super().setUp()
        self.pub, self.priv = pasangan_kunci()
        self.saved_push = (config.GUFINN_PUSH_PUBLIC_KEY, config.GUFINN_PUSH_PRIVATE_KEY, config.GUFINN_PUSH_CONTACT)
        config.GUFINN_PUSH_PUBLIC_KEY, config.GUFINN_PUSH_PRIVATE_KEY, config.GUFINN_PUSH_CONTACT = self.pub, self.priv, ""
        config.GUFINN_ORIGIN = ORIGIN + ":8443"  # port di origin dulu membuat py_vapid melempar galat
        self.row = {"endpoint": ENDPOINT, "p256dh": P256DH, "auth": AUTH}

    def tearDown(self):
        config.GUFINN_PUSH_PUBLIC_KEY, config.GUFINN_PUSH_PRIVATE_KEY, config.GUFINN_PUSH_CONTACT = self.saved_push
        super().tearDown()

    @staticmethod
    def jawaban(status):
        return mock.Mock(status_code=status, text="", reason="")

    def test_token_vapid_berisi_sub_https_host(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        kunci = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        row = {"endpoint": ENDPOINT, "p256dh": b64(kunci), "auth": b64(b"0123456789abcdef")}
        with mock.patch("requests.Session.request", return_value=self.jawaban(201)) as req:
            self.assertEqual(push.kirim(row, "test"), (True, ""))
        auth = req.call_args.kwargs["headers"]["Authorization"]
        jwt = auth.split(" ", 1)[1].split(",")[0].replace("t=", "")
        klaim = json.loads(base64.urlsafe_b64decode(jwt.split(".")[1] + "=="))
        self.assertEqual(klaim["sub"], "https://gufinn.example")
        self.assertEqual(klaim["aud"], "https://web.push.apple.com")
        self.assertIn("k=" + self.pub, auth)

    def test_vapid_exception_ditangkap(self):
        from py_vapid import VapidException

        with mock.patch("pywebpush.webpush", side_effect=VapidException("Missing 'sub' from claims")):
            self.assertEqual(push.kirim(self.row, "test"), (False, push.GAGAL_VAPID))
            self.assertFalse(push.send(self.row, "test"))

    def test_kunci_privat_rusak_tidak_crash(self):
        config.GUFINN_PUSH_PRIVATE_KEY = "rusak"
        self.assertEqual(push.kirim(self.row, "test"), (False, push.GAGAL_VAPID))

    def test_origin_http_tanpa_kontak_tidak_mengirim(self):
        config.GUFINN_ORIGIN = "http://localhost:8080"
        with mock.patch("pywebpush.webpush") as wp:
            self.assertEqual(push.kirim(self.row, "test"), (False, push.GAGAL_VAPID))
        wp.assert_not_called()

    def test_api_push_test_memberi_galat_jelas(self):
        from py_vapid import VapidException

        config.GUFINN_ORIGIN = ORIGIN
        st, _, headers = self.http("POST", "/api/web/login", {"key": "kunci-web"}, {"Origin": ORIGIN})
        sesi = {"Cookie": headers["Set-Cookie"].split(";", 1)[0], "Origin": ORIGIN}
        body = {"endpoint": ENDPOINT, "keys": {"p256dh": P256DH, "auth": AUTH}}
        self.assertEqual(self.http("POST", "/api/push/device", body, sesi)[0], 200)
        tampung = []
        h = logging.Handler()
        h.emit = lambda r: tampung.append(r.getMessage())
        logging.root.addHandler(h)
        try:
            with mock.patch("pywebpush.webpush", side_effect=VapidException("bad")):
                st, out, _ = self.http("POST", "/api/push/test", {"endpoint": ENDPOINT}, sesi)
        finally:
            logging.root.removeHandler(h)
        self.assertEqual((st, out), (502, {"error": push.GAGAL_VAPID}))
        self.assertTrue(any("VAPID" in t for t in tampung))
        self.assertFalse(any(self.priv[:20] in t for t in tampung))


class PeriksaKunciTest(unittest.TestCase):
    def setUp(self):
        self.saved = (config.GUFINN_PUSH_PUBLIC_KEY, config.GUFINN_PUSH_PRIVATE_KEY, config.GUFINN_PUSH_CONTACT,
                      config.GUFINN_ORIGIN, push._masalah)
        config.GUFINN_ORIGIN, config.GUFINN_PUSH_CONTACT = ORIGIN, ""

    def tearDown(self):
        (config.GUFINN_PUSH_PUBLIC_KEY, config.GUFINN_PUSH_PRIVATE_KEY, config.GUFINN_PUSH_CONTACT,
         config.GUFINN_ORIGIN, push._masalah) = self.saved

    def periksa(self, pub, priv):
        config.GUFINN_PUSH_PUBLIC_KEY, config.GUFINN_PUSH_PRIVATE_KEY = pub, priv
        with mock.patch.object(push.log, "warning") as peringatan:
            ok = push.periksa_kunci()
        log = " ".join(c.args[0] % c.args[1:] for c in peringatan.call_args_list)
        self.assertEqual(ok, not peringatan.called)  # gagal selalu memberi peringatan, berhasil tidak
        for rahasia in (pub, priv):
            if rahasia:
                self.assertNotIn(rahasia[:16], log)
        return ok, log

    def test_tanpa_kunci_push_mati_tanpa_peringatan(self):
        self.assertEqual(self.periksa("", ""), (True, ""))
        self.assertFalse(push.enabled())

    def test_hanya_satu_kunci(self):
        ok, log = self.periksa("BAAA", "")
        self.assertFalse(ok)
        self.assertIn("hanya satu", log)
        self.assertFalse(push.enabled())

    @unittest.skipUnless(ADA_VAPID, "pywebpush tidak terpasang")
    def test_sepasang_menyalakan_push(self):
        pub, priv = pasangan_kunci()
        self.assertEqual(self.periksa(pub, priv), (True, ""))
        self.assertTrue(push.enabled())
        # Publik dalam base64 standar berpadding dari kunci yang sama juga diterima.
        standar = base64.b64encode(base64.urlsafe_b64decode(pub + "=")).decode()
        self.assertTrue(self.periksa(standar, priv)[0])

    @unittest.skipUnless(ADA_VAPID, "pywebpush tidak terpasang")
    def test_bukan_sepasang_push_mati_tanpa_crash(self):
        pub, _ = pasangan_kunci()
        _, priv = pasangan_kunci()
        ok, log = self.periksa(pub, priv)
        self.assertFalse(ok)
        self.assertIn("bukan pasangan", log)
        self.assertFalse(push.enabled())

    @unittest.skipUnless(ADA_VAPID, "pywebpush tidak terpasang")
    def test_kunci_privat_rusak(self):
        pub, _ = pasangan_kunci()
        ok, log = self.periksa(pub, "bukan-kunci")
        self.assertFalse(ok)
        self.assertIn("tidak bisa dibaca", log)

    @unittest.skipUnless(ADA_VAPID, "pywebpush tidak terpasang")
    def test_origin_http_tanpa_kontak(self):
        pub, priv = pasangan_kunci()
        config.GUFINN_ORIGIN = "http://localhost:8080"
        ok, log = self.periksa(pub, priv)
        self.assertFalse(ok)
        self.assertIn("GUFINN_ORIGIN", log)
        config.GUFINN_PUSH_CONTACT = "admin@gufinn.example"
        self.assertTrue(self.periksa(pub, priv)[0])


@unittest.skipUnless(ADA_VAPID, "pywebpush tidak terpasang")
class KunciMatiDiWebTest(WaBase):
    def test_api_key_kosong_kalau_kunci_bukan_sepasang(self):
        saved = (config.GUFINN_PUSH_PUBLIC_KEY, config.GUFINN_PUSH_PRIVATE_KEY, push._masalah)
        self.addCleanup(lambda: setattr(push, "_masalah", saved[2]))
        self.addCleanup(setattr, config, "GUFINN_PUSH_PRIVATE_KEY", saved[1])
        self.addCleanup(setattr, config, "GUFINN_PUSH_PUBLIC_KEY", saved[0])
        config.GUFINN_PUSH_PUBLIC_KEY = pasangan_kunci()[0]
        config.GUFINN_PUSH_PRIVATE_KEY = pasangan_kunci()[1]
        with self.assertLogs("finnfinn.push", "WARNING"):
            push.periksa_kunci()
        st, _, headers = self.http("POST", "/api/web/login", {"key": "kunci-web"}, {"Origin": ORIGIN})
        sesi = {"Cookie": headers["Set-Cookie"].split(";", 1)[0], "Origin": ORIGIN}
        self.assertEqual(self.http("GET", "/api/push/key", headers=sesi)[:2], (200, {"key": ""}))
        body = {"endpoint": ENDPOINT, "keys": {"p256dh": P256DH, "auth": AUTH}}
        self.assertEqual(self.http("POST", "/api/push/device", body, sesi)[:2], (503, {"error": "Notifikasi belum tersedia."}))


class IkonLayarUtamaTest(WaBase):
    def test_apple_touch_icon_180(self):
        st, halaman, _ = self.http("GET", "/gufinn")
        self.assertEqual(st, 200)
        self.assertIn(b'<link rel="apple-touch-icon" sizes="180x180" href="/static/gufinn-icon-180.png">', halaman)
        st, png, headers = self.http("GET", "/static/gufinn-icon-180.png")
        self.assertEqual((st, headers["Content-Type"]), (200, "image/png"))
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        lebar, tinggi = int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")
        self.assertEqual((lebar, tinggi), (180, 180))
