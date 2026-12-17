"""Sisa dan proyeksi bulan berjalan. Satu-satunya hitungan "sisa bulan ini" untuk Beranda, kartu proyeksi, dan
WhatsApp (web/forecast.mjs hanya salinan untuk mode demo, dijaga sama oleh tests/fixtures/proyeksi.json).

Definisi untuk bulan dari tanggal `hari` (WIB):
  masuk    = semua pemasukan tercatat bulan ini, termasuk rencana (bertanggal sesudah hari ini)
  keluar   = semua pengeluaran tercatat bulan ini, termasuk rencana
  estimasi = rata-rata pengeluaran harian x sisa hari sesudah hari ini (None kalau data belum cukup)
  sisa     = masuk - keluar - estimasi

Rata-rata harian: pengeluaran dari catatan pertama (paling jauh tanggal 1 bulan ketiga sebelum bulan ini) sampai
kemarin, dibagi jumlah hari itu. Yang tidak ikut dirata-rata:
  - belanja besar: satu pengeluaran di atas BESAR_X kali median pengeluaran bulanan kategorinya (dihitung tanpa
    pengeluaran itu sendiri, bulan tanpa pengeluaran kategori itu bernilai nol) dan di atas LANTAI_X kali median
    pengeluaran harian (hari yang ada pengeluarannya). Tetap dihitung sebagai realisasi di bulannya.
  - pengeluaran rutin yang sudah punya rencana di sisa bulan ini (jenis yang jarang, paling banyak RUTIN_PER_BULAN
    kali per bulan, misalnya listrik atau setor tabungan), supaya tagihan yang sudah dicatat tidak terhitung dua kali.

Status: "kurang" (kurang dari MIN_HARI hari sejak catatan pertama, atau kurang dari MIN_TERCATAT hari tercatat),
"kasar" (sampai KASAR_HARI hari), "normal", atau "selesai" (hari terakhir bulan, tidak ada sisa hari).
Angka perkiraan dibulatkan ke ribuan.
"""
import calendar
import statistics
from datetime import date, timedelta

BESAR_X = 3
LANTAI_X = 5
RUTIN_PER_BULAN = 2
MIN_HARI = 14
MIN_TERCATAT = 7
KASAR_HARI = 30


def bulat(n):
    """Pembulatan ke ribuan terdekat, setengah menjauhi nol."""
    s = -1 if n < 0 else 1
    return s * ((abs(n) + 500) // 1000) * 1000


def _rata_bulat(total, hari):
    """total / hari dibulatkan ke ribuan, hitungan bilangan bulat supaya sama persis dengan versi JavaScript."""
    return (total * 2 + hari * 1000) // (hari * 2000) * 1000


def _awal_bulan_mundur(d, n):
    y, m = d.year, d.month - n
    while m < 1:
        y, m = y - 1, m + 12
    return date(y, m, 1)


def _bulan(d):
    return d.isoformat()[:7]


def nama_jenis(t):
    return t["kategori"] if t["subkategori"] == "Umum" else t["subkategori"]


def hitung(tx, hari, pertama=None):
    """tx: transaksi pengguna (dict dengan tanggal, jumlah, jenis, kategori, subkategori, catatan), paling sedikit
    sejak tanggal 1 bulan ketiga sebelum `hari` sampai akhir bulan ini. pertama: tanggal catatan pertama pengguna
    ('YYYY-MM-DD', sampai hari ini), kalau lebih tua dari tx. hari: date atau 'YYYY-MM-DD'."""
    if isinstance(hari, str):
        hari = date.fromisoformat(hari)
    awal = hari.replace(day=1)
    akhir = hari.replace(day=calendar.monthrange(hari.year, hari.month)[1])
    sisa_hari = (akhir - hari).days
    hi, aw, ak = hari.isoformat(), awal.isoformat(), akhir.isoformat()

    bulan_ini = [t for t in tx if aw <= t["tanggal"] <= ak]
    masuk = sum(t["jumlah"] for t in bulan_ini if t["jenis"] == "masuk")
    keluar = sum(t["jumlah"] for t in bulan_ini if t["jenis"] == "keluar")
    rencana = [t for t in bulan_ini if t["tanggal"] > hi]
    masuk_rencana = sum(t["jumlah"] for t in rencana if t["jenis"] == "masuk")
    keluar_rencana = sum(t["jumlah"] for t in rencana if t["jenis"] == "keluar")

    lalu = [t for t in tx if t["tanggal"] <= hi]
    pertama = min([t["tanggal"] for t in lalu] + ([pertama] if pertama else []), default=None)
    hari_data = (hari - date.fromisoformat(pertama)).days + 1 if pertama else 0
    hari_tercatat = len({t["tanggal"] for t in lalu})

    hasil = {"hari": hi, "akhir": ak, "sisa_hari": sisa_hari, "masuk": masuk, "keluar": keluar,
             "masuk_rencana": masuk_rencana, "keluar_rencana": keluar_rencana, "hari_data": hari_data,
             "hari_tercatat": hari_tercatat, "status": "", "hari_sampel": None, "rata_harian": None, "estimasi": None,
             "perkiraan_keluar": None, "sisa": masuk - keluar, "belanja_besar": [], "tanpa_rata": []}
    if sisa_hari == 0:
        hasil.update(status="selesai", estimasi=0, perkiraan_keluar=keluar)
        return hasil
    if hari_data < MIN_HARI or hari_tercatat < MIN_TERCATAT:
        hasil["status"] = "kurang"
        return hasil

    mulai = max(date.fromisoformat(pertama), _awal_bulan_mundur(hari, 3))
    kemarin = (hari - timedelta(1)).isoformat()
    jendela = [t for t in tx if t["jenis"] == "keluar" and mulai.isoformat() <= t["tanggal"] <= kemarin]
    n_hari = (hari - mulai).days

    # total bulanan per kategori di jendela, untuk median belanja besar
    bulan_list = []
    d = mulai.replace(day=1)
    while d.isoformat() <= kemarin:
        bulan_list.append(_bulan(d))
        d = (d + timedelta(32)).replace(day=1)
    per_kat = {}
    for t in jendela:
        per_kat.setdefault(t["kategori"], {}).setdefault(t["tanggal"][:7], 0)
        per_kat[t["kategori"]][t["tanggal"][:7]] += t["jumlah"]
    per_hari = {}
    for t in jendela:
        per_hari[t["tanggal"]] = per_hari.get(t["tanggal"], 0) + t["jumlah"]
    lantai = LANTAI_X * statistics.median(per_hari.values()) if per_hari else 0

    jenis_rencana = {(t["kategori"], t["subkategori"]) for t in rencana if t["jenis"] == "keluar"}
    hitung_jenis = {}
    for t in jendela:
        k = (t["kategori"], t["subkategori"])
        hitung_jenis[k] = hitung_jenis.get(k, 0) + 1
    tanpa_rata = {k for k in jenis_rencana if hitung_jenis.get(k, 0) <= RUTIN_PER_BULAN * len(bulan_list)}

    dasar = 0
    besar = []
    for t in jendela:
        bulanan = per_kat[t["kategori"]]
        tanpa_ini = [bulanan.get(b, 0) - (t["jumlah"] if b == t["tanggal"][:7] else 0) for b in bulan_list]
        if t["jumlah"] > BESAR_X * statistics.median(tanpa_ini) and t["jumlah"] > lantai:
            besar.append(t)
        elif (t["kategori"], t["subkategori"]) not in tanpa_rata:
            dasar += t["jumlah"]

    rata = _rata_bulat(dasar, n_hari)
    estimasi = rata * sisa_hari
    perkiraan_keluar = bulat(keluar + estimasi)
    hasil.update(status="kasar" if hari_data <= KASAR_HARI else "normal", hari_sampel=n_hari, rata_harian=rata, estimasi=estimasi,
                 perkiraan_keluar=perkiraan_keluar, sisa=bulat(masuk - perkiraan_keluar),
                 belanja_besar=[{"tanggal": t["tanggal"], "catatan": t.get("catatan") or nama_jenis(t),
                                 "kategori": t["kategori"], "jumlah": t["jumlah"]}
                                for t in sorted(besar, key=lambda t: (t["tanggal"], -t["jumlah"]))],
                 tanpa_rata=sorted({nama_jenis({"kategori": k, "subkategori": s}) for k, s in tanpa_rata}))
    return hasil


def ringkasan(hari):
    """hitung() untuk pengguna aktif dari database."""
    from . import db  # db tidak dibutuhkan oleh hitung(), yang juga dipakai tes paritas

    if isinstance(hari, str):
        hari = date.fromisoformat(hari)
    akhir = hari.replace(day=calendar.monthrange(hari.year, hari.month)[1])
    tx = db.list_tx(_awal_bulan_mundur(hari, 3).isoformat(), akhir.isoformat())
    return hitung(tx, hari, db.tanggal_pertama(hari.isoformat()))
