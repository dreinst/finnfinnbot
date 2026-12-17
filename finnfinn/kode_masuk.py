"""Kode masuk 8 angka dari WhatsApp, untuk aplikasi Layar Utama di iPhone yang tidak berbagi cookie dengan Safari.

Kode hanya disimpan sebagai HMAC (kuncinya dari environment, bukan dari database), terikat ke orang yang meminta,
berlaku 10 menit, dan sekali pakai. Kode baru membatalkan kode lama orang yang sama. Kode diketik bersama nomor
WhatsApp, dan tiap kode hangus sesudah GAGAL_MAKS tebakan salah.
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
GAGAL_MAKS = 5  # tebakan salah per kode; sesudah itu kodenya hangus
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


def pakai(user_id, masukan):
    """Pemilik nomor yang diketik (id pengguna aktif, atau None) dan kode dari layar masuk → user_id kalau kodenya
    benar, belum kedaluwarsa, belum dipakai, dan belum hangus. Selain itu None.

    Tebakan hanya dicocokkan dengan kode aktif milik nomor itu (paling banyak satu, karena kode baru membatalkan yang
    lama). Tebakan salah dihitung di baris kodenya, dan sesudah GAGAL_MAKS kali kodenya hangus, jadi satu kode hanya
    bisa ditebak GAGAL_MAKS kali dari IP mana pun. Kode benar tidak pernah terhitung sebagai tebakan salah.
    Nomor tak terdaftar, nonaktif, atau tanpa kode menempuh langkah yang sama (satu HMAC pembanding, satu
    compare_digest, satu UPDATE), jadi jawaban dan lamanya tidak membedakan nomor terdaftar."""
    kode = bersihkan(masukan)
    h = _hash(kode if kode else "salah-format")
    kosong = _hash("tanpa-kode")  # pembanding saat tidak ada kode aktif; tidak pernah sama dengan h
    sekarang = int(time.time())
    # BEGIN IMMEDIATE: permintaan serentak dengan kode yang sama diproses bergiliran, jadi hanya satu yang berhasil
    # dan hitungan gagal tidak hilang.
    with db.write_transaction() as con:
        row = con.execute(
            "SELECT id, kode_hash FROM wa_login_kode WHERE user_id=? AND used_at IS NULL AND expires_at > ? AND gagal < ? "
            "AND user_id IN (SELECT id FROM users WHERE aktif=1) ORDER BY id DESC LIMIT 1",
            (-1 if user_id is None else user_id, sekarang, GAGAL_MAKS)).fetchone()
        cocok = hmac.compare_digest(row["kode_hash"] if row else kosong, h)
        if kode is not None and cocok:
            con.execute("UPDATE wa_login_kode SET used_at=? WHERE id=?", (sekarang, row["id"]))
            return user_id
        # Masukan yang bukan 8 angka tidak mungkin benar, jadi tidak memakan jatah tebakan (salah ketik tetap aman).
        con.execute("UPDATE wa_login_kode SET gagal = gagal + ? WHERE id=?",
                    (1 if kode is not None else 0, row["id"] if row else -1))
        return None
