"""Kode masuk 8 angka dari WhatsApp, untuk aplikasi Layar Utama di iPhone yang tidak berbagi cookie dengan Safari.

Kode hanya disimpan sebagai HMAC (kuncinya dari environment, bukan dari database), terikat ke orang yang meminta,
berlaku 10 menit, dan sekali pakai. Kode baru membatalkan kode lama orang yang sama.
"""
import hashlib
import hmac
import re
import secrets
import time

from . import config, db

DETIK = 600  # sama dengan umur tautan masuk
BATAS_MINTA = 5  # per orang per JENDELA_MINTA detik
JENDELA_MINTA = 900
_ANGKA = re.compile(r"[0-9]{8}")  # bukan \d, karena angka Unicode lain ikut cocok


def _hash(kode):
    # Kunci HMAC dari environment: salinan database saja tidak cukup untuk menebak 10^8 kode secara luring.
    kunci = ("kode-masuk:" + config.GUFINN_ACCESS_HASH).encode()
    return hmac.new(kunci, kode.encode(), hashlib.sha256).hexdigest()


def tampil(kode):
    """12345678 → '1234 5678' (lebih mudah dibaca dan diketik)."""
    return f"{kode[:4]} {kode[4:]}"


def bersihkan(masukan):
    """Teks dari kolom isian → 8 angka, atau None. Spasi dan tanda hubung boleh."""
    if not isinstance(masukan, str) or len(masukan) > 32:
        return None
    angka = re.sub(r"[\s-]", "", masukan)
    return angka if _ANGKA.fullmatch(angka) else None


def buat(user_id):
    """Kode baru untuk orang ini → string 8 angka, atau None kalau batas minta per orang sudah tercapai."""
    con = db.connect()
    if con.in_transaction:  # perintah chat berjalan di dalam transaksi kotak masuk WhatsApp
        return _buat(con, user_id)
    with db.write_transaction() as con:
        return _buat(con, user_id)


def _buat(con, user_id):
    sekarang = int(time.time())
    con.execute("DELETE FROM wa_login_kode WHERE dibuat_at < ?", (sekarang - 86400,))
    n = con.execute("SELECT COUNT(*) FROM wa_login_kode WHERE user_id=? AND dibuat_at > ?",
                    (user_id, sekarang - JENDELA_MINTA)).fetchone()[0]
    if n >= BATAS_MINTA:
        return None
    con.execute("UPDATE wa_login_kode SET expires_at=? WHERE user_id=? AND used_at IS NULL AND expires_at > ?",
                (sekarang, user_id, sekarang))
    while True:
        kode = f"{secrets.randbelow(10 ** 8):08d}"
        h = _hash(kode)
        # Dua kode aktif yang sama untuk dua orang tidak boleh ada: kode A tidak boleh pernah cocok untuk B.
        if not con.execute("SELECT 1 FROM wa_login_kode WHERE kode_hash=? AND used_at IS NULL AND expires_at > ?",
                           (h, sekarang)).fetchone():
            break
    con.execute("INSERT INTO wa_login_kode (user_id, kode_hash, dibuat_at, expires_at) VALUES (?,?,?,?)",
                (user_id, h, sekarang, sekarang + DETIK))
    return kode


def pakai(masukan):
    """Kode dari layar masuk → id pengguna pemiliknya (pemakaian pertama, belum kedaluwarsa, orangnya aktif), atau None.

    Semua kode aktif dibandingkan dengan compare_digest tanpa berhenti di yang cocok, jadi lama proses tidak bergantung
    pada isi kode. Kode salah, kedaluwarsa, dan terpakai sama-sama menghasilkan None."""
    kode = bersihkan(masukan)
    h = _hash(kode if kode else "salah-format")
    sekarang = int(time.time())
    con = db.connect()
    rows = con.execute("SELECT id, kode_hash FROM wa_login_kode WHERE used_at IS NULL AND expires_at > ?",
                       (sekarang,)).fetchall()
    cocok = [r["id"] for r in rows if hmac.compare_digest(r["kode_hash"], h)]
    if kode is None or len(cocok) != 1:
        return None
    row = con.execute(
        "UPDATE wa_login_kode SET used_at=? WHERE id=? AND used_at IS NULL AND expires_at > ? "
        "AND user_id IN (SELECT id FROM users WHERE aktif=1) RETURNING user_id", (sekarang, cocok[0], sekarang)).fetchone()
    return row[0] if row else None
