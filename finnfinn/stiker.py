"""Stiker Gufinn di WhatsApp: dikirim sesudah balasan teks untuk beberapa kejadian saja.

Gambar stiker tidak ada di repo. Kode hanya tahu nama berkas (01.webp sampai 36.webp) di folder GUFINN_STIKER_DIR
(bawaan /data/stiker). Kalau folder atau berkasnya tidak ada, stiker dilewati tanpa galat.

Kejadian → nomor pose (dicek berurutan, yang pertama cocok dipakai):
  1. Pengeluaran membuat anggaran bulan ini lewat → 3 (boros). Sisa anggaran baru turun ke 20% atau kurang → 9
     (saldo menipis). Tanpa anggaran: pengeluaran bulan ini baru melewati pemasukan bulan ini → 9.
  2. Pengeluaran dengan kata tertentu di kategori atau catatan: "lunas", "pelunasan", "cicilan terakhir" → 30
     (bebas utang); "target ... tercapai/terpenuhi" → 17 (target tercapai); "dana darurat" → 34; "nabung",
     "menabung", "tabungan", "deposito" → 20 (tabungan bertambah); "investasi", "reksadana", "saham", "obligasi",
     "emas" → 16 (investasi). Kata "tabung" saja sengaja tidak dihitung (tabung gas).
  3. Pemasukan: gaji, gajian, atau THR → 7; pemasukan lain → 1.
  4. Pengeluaran biasa: hanya tiap 10 pengeluaran tersimpan per orang. Kategori Tagihan → 23, lainnya bergantian
     13 (pengeluaran dicatat) dan 2 (ada pengeluaran lagi).
  Sapaan: sambutan anggota baru, atau balasan *menu* pertama kali, → 35 (sekali per orang).

Batas per orang: paling sering sekali per 30 menit dan paling banyak 5 per hari (WIB), bisa dimatikan dengan
*stiker off*. Stiker hanya untuk catatan yang berhasil disimpan, tidak untuk draf, galat, jawaban AI, atau grup.
Kiriman yang gagal hanya dicatat jenis galatnya di log.
"""
import base64
import logging
import os
import re
import time
from datetime import datetime

from . import config, db, orang, report, wa

log = logging.getLogger("finnfinn.stiker")

POSE = {
    1: "pemasukan", 2: "pengeluaran", 3: "boros", 4: "hemat", 5: "menabung", 6: "kartu kredit", 7: "gaji",
    8: "dompet aman", 9: "saldo menipis", 10: "atur anggaran", 11: "tahan jajan", 12: "uang ke mana",
    13: "catatan pengeluaran", 14: "prioritas kebutuhan", 15: "evaluasi keuangan", 16: "investasi",
    17: "goal keuangan", 18: "cashflow sehat", 19: "rencana keuangan", 20: "tabungan bertambah", 21: "diskon",
    22: "unboxing", 23: "tagihan muncul", 24: "harga naik", 25: "hadiah untuk diri sendiri", 26: "sisihkan",
    27: "pemasukan naik", 28: "tips hemat", 29: "beli nggak ya", 30: "bebas utang", 31: "mode hemat",
    32: "uang bukan segalanya", 33: "kerja keras", 34: "dana darurat", 35: "kelola uang bijak",
    36: "target keuangan",
}
SAPA = 35
JEDA = 1800  # detik antara dua stiker untuk orang yang sama
MAKS_HARIAN = 5
SETIAP_KELUAR = 10  # pengeluaran biasa: satu stiker tiap sekian pengeluaran tersimpan
MENIPIS = 20  # persen sisa anggaran
UKURAN_MAKS = 512 * 1024
KATA = (  # (pola, nomor pose) untuk pengeluaran, urut dari yang paling khusus
    (re.compile(r"\b(?:lunas|pelunasan|cicilan terakhir)\b", re.I), 30),
    (re.compile(r"\btarget\b.*\b(?:tercapai|terpenuhi)\b", re.I), 17),
    (re.compile(r"\bdana darurat\b", re.I), 34),
    (re.compile(r"\b(?:nabung|menabung|tabungan|deposito)\b", re.I), 20),
    (re.compile(r"\b(?:investasi|reksadana|reksa dana|saham|obligasi|emas)\b", re.I), 16),
)
GAJI = re.compile(r"\b(?:gaji|gajian|thr)\b", re.I)


def _sekarang():
    return time.time()


def nama_berkas(n):
    return f"{n:02d}.webp"


def aktif():
    """Sakelar stiker pengguna aktif; bawaan nyala."""
    return db.setelan("stiker", "1") != "0"


def set_aktif(nyala):
    db.setelan_set("stiker", "1" if nyala else "0")


def _teks(tx):
    return " ".join(str(tx.get(k) or "") for k in ("kategori", "subkategori", "catatan"))


def _anggaran(keluar, hari_ini):
    """Pengeluaran yang baru disimpan → 3 kalau anggaran baru lewat, 9 kalau sisanya baru menipis, selain itu None."""
    awal, akhir = hari_ini.replace(day=1).isoformat(), hari_ini.isoformat()
    tambah = sum(t["jumlah"] for t in keluar if awal <= t["tanggal"] <= akhir)
    if not tambah:
        return None
    masuk_bulan, keluar_bulan = report.sums(awal, akhir)[:2]
    total = report.budget_bulanan()
    if total:
        sesudah, sebelum = total - keluar_bulan, total - keluar_bulan + tambah
        if sesudah < 0 <= sebelum:
            return 3
        batas = total * MENIPIS // 100
        return 9 if 0 <= sesudah <= batas < sebelum else None
    return 9 if masuk_bulan and keluar_bulan - tambah <= masuk_bulan < keluar_bulan else None


def pilih(txs, hari_ini):
    """Transaksi yang baru disimpan dari chat → nomor pose, atau None. Dipanggil di dalam transaksi simpan, jadi
    angka bulan ini sudah termasuk transaksi itu. Juga memajukan hitungan pengeluaran biasa milik pengguna aktif."""
    keluar = [t for t in txs if t["jenis"] == "keluar"]
    masuk = [t for t in txs if t["jenis"] == "masuk"]
    hitung = int(db.setelan("stiker_keluar") or 0) + len(keluar)
    n = _anggaran(keluar, hari_ini) if keluar else None
    n = n or next((no for t in keluar for pola, no in KATA if pola.search(_teks(t))), None)
    if not n and masuk:
        n = 7 if any(t["kategori"] == "Gaji" or GAJI.search(_teks(t)) for t in masuk) else 1
    if not n and keluar and hitung >= SETIAP_KELUAR:
        giliran = db.setelan("stiker_giliran") == "1"
        db.setelan_set("stiker_giliran", "0" if giliran else "1")
        n = 23 if any(t["kategori"] == "Tagihan" for t in keluar) else 2 if giliran else 13
    db.setelan_set("stiker_keluar", "0" if n else str(hitung))
    return n


def _baca(n):
    """Isi berkas WebP stiker n, atau None kalau folder atau berkasnya tidak ada atau bukan WebP."""
    folder = config.GUFINN_STIKER_DIR
    if n not in POSE or not folder:
        return None
    try:
        path = os.path.join(folder, nama_berkas(n))
        if os.path.getsize(path) > UKURAN_MAKS:
            return None
        with open(path, "rb") as f:
            data = f.read(UKURAN_MAKS + 1)
    except OSError:
        return None
    return data if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None


def _jatah():
    """Pakai satu jatah stiker pengguna aktif → False kalau masih dalam jeda 30 menit atau sudah 5 hari ini."""
    t = _sekarang()
    if t - float(db.setelan("stiker_at") or 0) < JEDA:
        return False
    hari = datetime.fromtimestamp(t, config.WIB).date().isoformat()
    tanggal, _, n = (db.setelan("stiker_hari") or "").partition(":")
    n = int(n) if tanggal == hari and n.isdigit() else 0
    if n >= MAKS_HARIAN:
        return False
    db.setelan_set("stiker_at", str(t))
    db.setelan_set("stiker_hari", f"{hari}:{n + 1}")
    return True


def kirim(nomor, n):
    """Kirim stiker n ke chat pribadi nomor ini sebagai pengguna aktif. Tidak pernah melempar galat: balasan teks
    sudah terkirim lebih dulu dan tidak boleh ikut gagal."""
    try:
        _kirim(nomor, n)
    except Exception as e:
        log.warning("stiker tidak terkirim (%s)", type(e).__name__)


def sapa(nomor):
    """Stiker sapaan untuk pengguna aktif, sekali seumur akun (sambutan anggota baru atau *menu* pertama)."""
    try:
        if db.setelan("stiker_sapa"):
            return
        db.setelan_set("stiker_sapa", "1")
    except Exception as e:
        log.warning("stiker sapaan dilewati (%s)", type(e).__name__)
        return
    kirim(nomor, SAPA)


def _kirim(nomor, n):
    if not re.fullmatch(r"\d{8,15}", str(nomor or "")) or not aktif() or not wa.active():
        return
    if not orang.boleh_dikirimi(nomor):
        return
    data = _baca(n)
    if data is None or not _jatah():
        return
    wa._throttle()
    wa._request("POST", "/api/sendSticker", {
        "session": config.WAHA_SESSION, "chatId": f"{nomor}@c.us",
        "file": {"mimetype": "image/webp", "filename": nama_berkas(n), "data": base64.b64encode(data).decode()},
    }, timeout=10)
    log.info("stiker %s dikirim", nama_berkas(n))
