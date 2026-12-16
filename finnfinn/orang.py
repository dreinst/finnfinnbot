"""Orang yang boleh memakai Gufinn: pemilik (nomor dari env WA_OWNERS) dan anggota undangan (nomor di tabel users).

Modul ini tidak mengirim pesan. Pengiriman sambutan diatur pemanggil lewat antrean WhatsApp.
"""
import sqlite3
from datetime import datetime, timedelta

from . import config, db

MAKS_ORANG = 20  # termasuk pemilik; WAHA bukan jalur resmi, jadi jumlah nomor yang dilayani dijaga kecil
UNDANG_PER_HARI = 5
NAMA_MAKS = 40


class Ditolak(ValueError):
    """Undangan atau perubahan ditolak; pesannya (bahasa Indonesia) aman ditampilkan ke pemilik."""


def samar(nomor):
    return "•••• " + nomor[-4:] if nomor and len(nomor) > 4 else ""


def uid_nomor(nomor):
    """Nomor pengirim → id pengguna aktif, atau None (nomor tak dikenal atau nonaktif diabaikan diam)."""
    if not nomor:
        return None
    if nomor in config.WA_OWNERS:
        return db.PEMILIK
    row = db.pengguna_nomor(nomor)
    return row["id"] if row and row["aktif"] else None


def nomor_pengguna(user_id):
    """Nomor tujuan kiriman untuk satu orang: semua nomor pemilik, atau nomor anggota kalau masih aktif."""
    if user_id == db.PEMILIK:
        return list(dict.fromkeys(config.WA_OWNERS))
    row = db.pengguna(user_id)
    return [row["nomor"]] if row and row["aktif"] and row["nomor"] else []


def boleh_dikirimi(nomor):
    return uid_nomor(nomor) is not None


def nama(user_id):
    if user_id == db.PEMILIK:
        return config.GUFINN_OWNER_NAME
    row = db.pengguna(user_id)
    return row["nama"] if row else ""


def aktif_dengan_wa():
    """Id orang yang bisa dihubungi lewat WhatsApp sekarang (pemilik kalau WA_OWNERS terisi, lalu anggota aktif)."""
    ids = [db.PEMILIK] if config.WA_OWNERS else []
    return ids + [r["id"] for r in db.daftar_pengguna() if r["peran"] == "anggota" and r["aktif"]]


def semua_aktif():
    return [r["id"] for r in db.daftar_pengguna() if r["aktif"]]


def daftar():
    """Untuk panel pemilik: nama, nomor tersamar, status. Tidak ada data keuangan siapa pun."""
    out = []
    for r in db.daftar_pengguna():
        pemilik = r["peran"] == "pemilik"
        out.append({"id": r["id"], "nama": config.GUFINN_OWNER_NAME if pemilik else r["nama"], "peran": r["peran"],
                    "nomor": samar(config.WA_OWNERS[0] if pemilik and config.WA_OWNERS else r["nomor"] or ""),
                    "aktif": bool(r["aktif"]), "diundang_at": r["diundang_at"]})
    return out


def bersih_nama(teks):
    s = " ".join(str(teks or "").split())
    s = "".join(c for c in s if c.isprintable() and c not in "*_~`")
    return s[:NAMA_MAKS].strip()


def undang(nomor_mentah, nama_mentah, sekarang=None):
    """Tambah anggota. → baris users baru. Raises Ditolak dengan alasan yang bisa ditampilkan."""
    sekarang = sekarang or datetime.now(config.WIB)
    nomor = config.nomor_wa(nomor_mentah)
    nama_ = bersih_nama(nama_mentah)
    if not nomor:
        raise Ditolak("Nomornya belum benar. Contoh: *undang 0812 3456 7890 Budi*")
    if not nama_:
        raise Ditolak("Tulis juga namanya. Contoh: *undang 0812 3456 7890 Budi*")
    if nomor in config.WA_OWNERS:
        raise Ditolak("Itu nomor pemilik.")
    ada = db.pengguna_nomor(nomor)
    if ada:
        if ada["aktif"]:
            raise Ditolak(f"{ada['nama']} ({samar(nomor)}) sudah terdaftar.")
        raise Ditolak(f"{ada['nama']} ({samar(nomor)}) sedang nonaktif. Balas *aktifkan {nomor_mentah.strip()}*.")
    semua = db.daftar_pengguna()
    if len(semua) >= MAKS_ORANG:
        raise Ditolak(f"Sudah {MAKS_ORANG} orang, batas Gufinn. Nonaktifkan tidak menambah kuota.")
    batas = (sekarang - timedelta(days=1)).astimezone(config.WIB).isoformat(timespec="seconds")
    if sum(1 for r in semua if r["peran"] == "anggota" and r["diundang_at"] >= batas) >= UNDANG_PER_HARI:
        raise Ditolak(f"Paling banyak {UNDANG_PER_HARI} undangan per hari. Coba lagi besok.")
    try:
        return db.tambah_pengguna(nama_, nomor, sekarang.isoformat(timespec="seconds"))
    except sqlite3.IntegrityError:
        raise Ditolak("Nomor itu baru saja didaftarkan.") from None


def cari_anggota(nomor_mentah):
    nomor = config.nomor_wa(nomor_mentah)
    row = db.pengguna_nomor(nomor) if nomor else None
    if not row:
        raise Ditolak("Nomor itu belum pernah diundang.")
    return row


def set_aktif(user_id, aktif):
    if not db.set_aktif_pengguna(user_id, aktif):
        raise Ditolak("Orang itu tidak ditemukan.")
    return db.pengguna(user_id)
