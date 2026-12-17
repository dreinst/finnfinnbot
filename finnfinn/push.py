import base64
import json
import logging
import os
import re
from datetime import datetime
from urllib.parse import urlsplit

from . import config, db, receivables

log = logging.getLogger("finnfinn.push")
PAYLOADS = {
    "test": ("Notifikasi uji", "Notifikasi Gufinn aktif di perangkat ini.", "/gufinn"),
    "income": ("Pemasukan dicatat", "Buka Gufinn untuk melihat transaksi.", "/gufinn#arus-kas"),
    "expense": ("Pengeluaran dicatat", "Buka Gufinn untuk melihat transaksi.", "/gufinn#arus-kas"),
    "due": ("Piutang jatuh tempo", "Buka Gufinn untuk melihat piutang.", "/gufinn#piutang"),
    "draft": ("Draf menunggu", "Ada catatan WhatsApp yang belum disimpan.", "/gufinn"),
}
PERANGKAT_MAKS = 20  # per orang
DRAF_JAM = 19  # pengingat draf menunggu paling cepat jam ini, sekali sehari


_masalah = ""  # diisi periksa_kunci() saat startup; selama tidak kosong push dimatikan


def enabled():
    return bool(config.GUFINN_PUSH_PUBLIC_KEY and config.GUFINN_PUSH_PRIVATE_KEY) and not _masalah


def periksa_kunci():
    """Dipanggil sekali saat startup. Kunci yang bukan sepasang (atau sub yang tidak sah) mematikan push dengan
    peringatan di log, tanpa menghentikan server dan tanpa mencetak isi kunci → True kalau push siap atau memang mati."""
    global _masalah
    _masalah = _cek_kunci()
    if _masalah:
        log.warning("Push dimatikan: %s", _masalah)
    return not _masalah


def _cek_kunci():
    pub, priv = config.GUFINN_PUSH_PUBLIC_KEY.strip(), config.GUFINN_PUSH_PRIVATE_KEY.strip()
    if not pub and not priv:
        return ""  # push memang tidak dipakai
    if not pub or not priv:
        return "hanya satu dari GUFINN_PUSH_PUBLIC_KEY dan GUFINN_PUSH_PRIVATE_KEY yang diisi"
    try:
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        from py_vapid import Vapid, VapidException
    except ImportError:
        return "pustaka pywebpush belum terpasang"
    try:  # sama dengan cara pywebpush membaca kunci: jalur berkas, atau base64url mentah 32 byte atau DER
        vv = Vapid.from_file(priv) if os.path.isfile(priv) else Vapid.from_string(priv)
        turunan = base64.urlsafe_b64encode(
            vv.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)).rstrip(b"=").decode()
    except Exception as e:  # pesan pustaka tidak dicetak, bisa memuat potongan kunci
        return f"GUFINN_PUSH_PRIVATE_KEY tidak bisa dibaca ({type(e).__name__})"
    if pub.rstrip("=").replace("+", "-").replace("/", "_") != turunan:
        return "GUFINN_PUSH_PUBLIC_KEY bukan pasangan GUFINN_PUSH_PRIVATE_KEY"
    sub = vapid_sub()
    if sub is None:
        return "GUFINN_ORIGIN bukan https://host dan GUFINN_PUSH_CONTACT kosong atau bukan email"
    try:
        vv.sign({"sub": sub, "aud": "https://web.push.apple.com"})
    except VapidException:
        return "klaim sub VAPID ditolak"
    return ""


def valid_endpoint(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 2048 or re.search(r"[\x00-\x20\\]", value):
        return False
    try:
        url = urlsplit(value)
        return (
            url.scheme == "https" and url.netloc == url.hostname and url.path.startswith("/") and not url.fragment
            and (url.hostname in {"fcm.googleapis.com", "updates.push.services.mozilla.com"}
                 or url.hostname.endswith(".push.apple.com"))
        )
    except (ValueError, AttributeError):
        return False


def subscription(body):
    keys = body.get("keys") if isinstance(body, dict) else None
    endpoint = body.get("endpoint") if isinstance(body, dict) else None
    if not valid_endpoint(endpoint) or not isinstance(keys, dict):
        return None
    p256dh, auth = keys.get("p256dh"), keys.get("auth")
    if not isinstance(p256dh, str) or not re.fullmatch(r"[A-Za-z0-9_-]{87}", p256dh):
        return None
    if not isinstance(auth, str) or not re.fullmatch(r"[A-Za-z0-9_-]{22}", auth):
        return None
    return endpoint, p256dh, auth


def remove(endpoint, user_id=None):
    """user_id None hanya untuk alamat yang ditolak penyedia push (404/410), siapa pun pemiliknya."""
    if user_id is None:
        db.connect().execute("DELETE FROM push_devices WHERE endpoint=?", (endpoint,))
    else:
        db.connect().execute("DELETE FROM push_devices WHERE endpoint=? AND user_id=?", (endpoint, user_id))


def vapid_sub():
    """Klaim sub VAPID → 'mailto:alamat' (dari GUFINN_PUSH_CONTACT) atau 'https://host' dari GUFINN_ORIGIN, atau None.

    py_vapid menolak sub dengan port atau path, dan penyedia push (Apple) menolak token tanpa sub yang sah."""
    kontak = config.GUFINN_PUSH_CONTACT
    if kontak:
        alamat = kontak[7:] if kontak.lower().startswith("mailto:") else kontak
        if re.fullmatch(r"[^@\s:/<>]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+", alamat):
            return "mailto:" + alamat
    try:
        url = urlsplit(config.GUFINN_ORIGIN)
        host = url.hostname
    except ValueError:
        return None
    if url.scheme != "https" or not host or not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host):
        return None
    return "https://" + host


GAGAL_VAPID = "Kunci atau identitas notifikasi di server belum benar. Minta pemilik memeriksa pengaturan push."


def send(row, kind):
    return kirim(row, kind)[0]


def kirim(row, kind):
    """Kirim satu push → (berhasil, alasan gagal dalam bahasa Indonesia atau '')."""
    from py_vapid import VapidException
    from pywebpush import WebPushException, webpush
    from requests import RequestException, Session

    class PushSession(Session):
        def request(self, method, url, **kwargs):
            return super().request(method, url, **{**kwargs, "allow_redirects": False})

    endpoint = row["endpoint"]
    if not valid_endpoint(endpoint):
        return False, "Alamat notifikasi tidak didukung."
    sub = vapid_sub()
    if sub is None:
        log.warning("Push tidak dikirim: GUFINN_ORIGIN bukan https://host dan GUFINN_PUSH_CONTACT kosong atau tidak sah")
        return False, GAGAL_VAPID
    title, body, target = PAYLOADS[kind]
    try:
        with PushSession() as transport:
            response = webpush(
                subscription_info={"endpoint": endpoint, "keys": {"p256dh": row["p256dh"], "auth": row["auth"]}},
                data=json.dumps({"title": title, "body": body, "target": target}),
                vapid_private_key=config.GUFINN_PUSH_PRIVATE_KEY,
                vapid_claims={"sub": sub},
                timeout=5, ttl=1800, requests_session=transport,
            )
        if 200 <= response.status_code < 300:
            return True, ""
        log.warning("Pengiriman push gagal (%s)", response.status_code)
        return False, f"Layanan push menolak kiriman (kode {response.status_code})."
    except VapidException:
        # Jangan cetak pesan pustakanya: bisa memuat isi klaim. Kuncinya sendiri tidak pernah dicatat.
        log.warning("Pengiriman push ditolak pustaka VAPID: kunci privat atau klaim sub tidak sah")
        return False, GAGAL_VAPID
    except WebPushException as error:
        code = error.response.status_code if error.response is not None else None
        if code in (404, 410):
            remove(endpoint)
            return False, "Perangkat ini sudah tidak terdaftar di layanan push. Aktifkan ulang notifikasi."
        log.warning("Pengiriman push gagal (%s)", code)
        return False, f"Layanan push menolak kiriman (kode {code})." if code else "Notifikasi uji belum terkirim."
    except RequestException:
        log.warning("Pengiriman push gagal: layanan push tidak bisa dihubungi")
        return False, "Layanan push tidak bisa dihubungi. Coba lagi nanti."
    except (ValueError, TypeError) as error:  # kunci privat rusak, dibaca oleh py_vapid
        log.warning("Pengiriman push gagal (%s)", type(error).__name__)
        return False, GAGAL_VAPID


def tick(now):
    """Kejadian terjadwal per orang (piutang jatuh tempo, draf menunggu), lalu kirim notifikasi yang antre."""
    from . import notif, orang  # notif memakai modul ini untuk mengirim push

    today = now.date().isoformat()
    con = db.connect()
    con.execute("DELETE FROM push_pending WHERE created_at < datetime('now','-1 day')")  # antrean lama HEAD
    for u in orang.semua_aktif():
        try:
            _jadwal_orang(con, notif, u, now, today)
        except Exception as e:  # galat satu orang tidak boleh menahan pengingat dan kiriman orang lain
            log.error("kejadian terjadwal orang %s gagal: %s", u, type(e).__name__)
    notif.proses(now)


def _jadwal_orang(con, notif, u, now, today):
    with db.sebagai(u):
        if now.hour >= 9 and receivables.jatuh_tempo(today):
            # Pengingat yang sudah dikirim kode lama hari ini tidak dikirim lagi sesudah rilis.
            lama = {s for s, kind in (("whatsapp", "wa_piutang"), ("push", "push_piutang"))
                    if u == db.PEMILIK and con.execute("SELECT 1 FROM sent_reports WHERE kind=? AND period_key=?",
                                                       (kind, today)).fetchone()}
            notif.catat("piutang", today, {"tanggal": today}, kecuali=lama)
        if now.hour >= DRAF_JAM and db.jumlah_draf_lama(3600):
            notif.catat("draf", today)


def loop(stop):
    try:
        while not stop.is_set():
            try:
                tick(datetime.now(config.WIB))
            except Exception:
                log.exception("Pemrosesan push gagal")
            stop.wait(15)
    finally:
        db.close()
