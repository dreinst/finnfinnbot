"""Belajar dari tindakan jelas pengguna, per orang: penggantian kata (suara dan struk) serta kategori dan dompet.

Hanya kata berhuruf yang dipelajari, angka dan nominal tidak pernah. Semua data dibaca dan ditulis atas nama pengguna
aktif (lihat db), jadi koreksi satu orang tidak pernah dipakai untuk orang lain.
"""
import re

from . import db, parse, stt

MAKS_KATA = 50  # penggantian kata per orang, per sumber
MAKS_KEBIASAAN = 100  # kunci catatan per orang
MAKS_HOTWORDS = 20  # kata tambahan milik orang itu untuk transkripsi
SUMBER = ("suara", "struk")
SAMBUNG = frozenset("di ke dari dan atau yang untuk buat pakai pake via lewat bayar beli sama dengan ini itu tadi juga "
                    "lagi aja saja udah sudah".split())
BUKAN_KUNCI = SAMBUNG | frozenset("pagi siang sore malam kemarin hari bulan minggu kali buah biji porsi struk".split())
ANGKA = stt.KATA | frozenset("setengah rp rb jt perak goceng ceban goban cepek seceng".split())
# Kata keuangan dan kata penanda struk yang sudah benar tidak boleh diganti: "kopi" jadi "kopo" itu salah ketik baru,
# bukan salah dengar, dan mengganti "tunai" di semua struk akan merusak pembacaan total.
KOSAKATA = frozenset(stt.HOTWORDS.split()) | frozenset(
    w for rx, _k, _s in parse.KELUAR_MAP + parse.MASUK_MAP for w in re.split(r"[|()?:\\ ]+", rx.pattern) if w.isalpha()
) | frozenset("total subtotal jumlah tunai cash kembali kembalian debit kredit kartu qris diskon pajak".split())


def _kata(teks):
    bersih = (w.strip(".,!?;:()[]\"'…*_-").lower() for w in str(teks or "").split())
    return [w for w in bersih if w]


def _kata_penting(teks):
    return [w for w in _kata(teks) if len(w) >= 2 and w.isalpha() and w not in BUKAN_KUNCI and w not in ANGKA]


def kunci(catatan):
    """Kata kunci catatan atau nama toko, atau "" kalau tidak ada kata yang cukup berarti."""
    kata = list(dict.fromkeys(_kata_penting(catatan)))[:4]
    return " ".join(kata) if any(len(w) >= 3 for w in kata) else ""


# ---------- penggantian kata ----------

def _jarak(a, b):
    """Jarak edit (Levenshtein)."""
    baris = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        sebelum, baris[0] = baris[0], i
        for j, y in enumerate(b, 1):
            sebelum, baris[j] = baris[j], min(baris[j] + 1, baris[j - 1] + 1, sebelum + (x != y))
    return baris[-1]


def _satu_ganti(lama, baru):
    """(salah, benar) kalau yang berubah tepat satu kata dan keduanya kata biasa (bukan angka atau kata sambung)."""
    a, b = _kata(lama), _kata(baru)
    if len(a) != len(b):
        return None
    beda = [(x, y) for x, y in zip(a, b) if x != y]
    if len(beda) != 1:
        return None
    if not all(w.isalpha() and 3 <= len(w) <= 30 and w not in SAMBUNG and w not in ANGKA for w in beda[0]):
        return None
    return beda[0]


def belajar_kata(lama, baru):
    """Catatan diubah pengguna → ("belajar", salah, benar), ("lupa", salah, benar) kalau ia membalik koreksi yang
    pernah dipelajari, atau None."""
    ganti = _satu_ganti(lama, baru)
    if not ganti:
        return None
    salah, benar = ganti
    if any([db.hapus_koreksi_pasangan(s, benar, salah) for s in SUMBER]):
        return "lupa", benar, salah
    # "mirip" = beda satu huruf, atau dua untuk kata enam huruf ke atas ("benzen" → "bensin", tapi "susu" ≠ "sushi")
    if salah in KOSAKATA or _jarak(salah, benar) > (2 if max(len(salah), len(benar)) >= 6 else 1):
        return None
    for sumber in SUMBER:
        db.hapus_koreksi_salah(sumber, benar)  # pengguna bilang kata ini benar: jangan diganti lagi
        db.alihkan_koreksi(sumber, salah, benar)  # rantai lama "x → salah" jadi "x → benar"
        db.tambah_koreksi(sumber, salah, benar)
        db.pakai_koreksi(sumber, salah)
        db.pangkas_koreksi(sumber, MAKS_KATA)
    return "belajar", salah, benar


def terapkan(baris, sumber):
    """Ganti kata yang sudah dipelajari di transkrip atau baris struk → (baris baru, [(salah, benar)] yang terpakai)."""
    aturan = {r["salah"]: r["benar"] for r in db.daftar_koreksi(sumber)}
    if not aturan:
        return baris, []
    rx = re.compile(r"(?<!\w)(?:%s)(?!\w)" % "|".join(map(re.escape, aturan)), re.I)
    dipakai = {}

    def ganti(m):
        salah = m[0].lower()
        benar = dipakai[salah] = aturan[salah]
        return benar[:1].upper() + benar[1:] if m[0][:1].isupper() else benar

    baru = [rx.sub(ganti, b) for b in baris]
    for salah in dipakai:
        db.pakai_koreksi(sumber, salah)
    return baru, list(dipakai.items())


def hotwords():
    """Kata benar milik pengguna untuk membantu transkripsi, dibatasi MAKS_HOTWORDS."""
    dasar = set(stt.HOTWORDS.split())
    milik = dict.fromkeys(r["benar"] for r in db.daftar_koreksi("suara") if r["benar"] not in dasar)
    return tuple(milik)[:MAKS_HOTWORDS]


# ---------- kategori dan dompet ----------

def _cocok(jenis, teks):
    """Kebiasaan yang semua kata kuncinya ada di teks; yang paling spesifik dan paling baru dulu."""
    ada = set(_kata_penting(teks))
    rows = [r for r in db.daftar_kebiasaan(jenis) if set(r["kunci"].split()) <= ada]
    return sorted(rows, key=lambda r: (len(r["kunci"].split()), r["dipakai_at"], r["id"]), reverse=True)


def pakai_kebiasaan(fields, teks):
    """Isi draf dengan kebiasaan pengguna → (fields, bidang yang terpakai, kunci untuk perintah lupakan).

    Kategori dari kebiasaan mengalahkan tebakan bawaan; dompet hanya diisi kalau pesannya tidak menyebut dompet.
    """
    fields, rows, pakai = dict(fields), _cocok(fields["jenis"], teks), []
    ada = {(c["kategori"], c["subkategori"]) for c in db.categories() if c["jenis"] == fields["jenis"] and c["aktif"]}
    kat = next((r for r in rows if (r["kategori"], r["subkategori"]) in ada), None)
    if kat and (kat["kategori"], kat["subkategori"]) != (fields["kategori"], fields["subkategori"]):
        fields.update(kategori=kat["kategori"], subkategori=kat["subkategori"])
        pakai.append(("kategori", kat))
    dom = next((r for r in rows if r["dompet"]), None)
    if dom and not fields["dompet"]:
        fields["dompet"] = dom["dompet"]
        pakai.append(("dompet", dom))
    for _bidang, r in pakai:
        db.pakai_kebiasaan(r["id"])
    return fields, [b for b, _ in pakai], pakai[0][1]["kunci"] if pakai else ""


def dari_simpan(draf, akhir, diubah=()):
    """Dipanggil sesudah draf tersimpan. akhir = isi yang disimpan (dari web bisa berbeda dengan draf),
    diubah = bidang yang sudah diganti pengguna lewat chat."""
    catatan = akhir.get("catatan", draf["catatan"])
    if draf["sumber"] in SUMBER:
        belajar_kata(draf["catatan"], catatan)
    diubah = set(diubah)
    if (akhir["kategori"], akhir["subkategori"]) != (draf["kategori"], draf["subkategori"]):
        diubah.add("kategori")
    dompet = akhir.get("dompet", draf["dompet"])
    if dompet != draf["dompet"]:
        diubah.add("dompet")
    k = kunci(catatan)
    if not k or not diubah & {"kategori", "dompet"}:
        return
    jenis, isi = akhir["jenis"], {}
    if "kategori" in diubah:
        isi.update(kategori=akhir["kategori"], subkategori=akhir["subkategori"])
    if "dompet" in diubah:
        isi["dompet"] = dompet
        if not dompet:  # dikosongkan: kebiasaan yang lebih umum juga tidak boleh mengisinya lagi
            for r in _cocok(jenis, catatan):
                if r["dompet"]:
                    db.simpan_kebiasaan(jenis, r["kunci"], dompet="")
    db.simpan_kebiasaan(jenis, k, **isi)
    db.pangkas_kebiasaan(MAKS_KEBIASAAN)


# ---------- melupakan ----------

def lupakan(arg):
    """→ ([(salah, benar)], [kunci]) yang dihapus. Kata cocok sebagai kata salah, kata benar, atau bagian kunci."""
    kata = _kata(arg)
    koreksi = list(dict.fromkeys(db.hapus_koreksi(kata[0]))) if len(kata) == 1 else []
    penting = set(_kata_penting(arg))
    rows = [r for r in db.daftar_kebiasaan() if penting and penting <= set(r["kunci"].split())]
    for r in rows:
        db.hapus_kebiasaan(r["id"])
    return koreksi, list(dict.fromkeys(r["kunci"] for r in rows))
