"""Percakapan Gufinn di WhatsApp: teks jadi draf di server, lalu disimpan lewat balasan singkat.

Draf tersimpan di tabel drafts (tahan restart, terlihat juga di web). Log hanya berisi id dan jenis kejadian.
"""
import difflib
import hashlib
import json
import logging
import re
import secrets
import time
from datetime import datetime, timedelta
from functools import partial

from . import ai, belajar, config, db, kode_masuk, ocr, orang, parse, stiker, stt, wa
from . import teks_wa as tw

log = logging.getLogger("finnfinn.wachat")
# (nama tersimpan, alias yang aman di mana pun, alias yang hanya dihitung di akhir pesan atau sesudah kata sambung
# karena juga kata biasa: "dana darurat", "les mandiri", "jago masak"). Sengaja tanpa "gopek", "gojek", "shopee".
DOMPET = (
    ("GoPay", ("gopay", "go pay", "gopai", "go pai", "gopey", "gopei", "gope", "go pe"), ()),
    ("OVO", ("ovo",), ()),
    ("DANA", (), ("dana",)),
    ("ShopeePay", ("shopeepay", "shopee pay", "shopipay", "shopi pay", "sopipay", "sopi pay", "spay"), ()),
    ("BCA", ("bca", "b c a", "be ce a"), ()),
    ("BRI", ("bri", "brimo", "b r i"), ()),
    ("BNI", ("bni", "b n i"), ()),
    ("Mandiri", ("livin", "livin mandiri"), ("mandiri",)),
    ("Jago", ("bank jago",), ("jago",)),
    ("SeaBank", ("seabank", "sea bank"), ()),
    ("Tunai", ("tunai", "cash", "uang tunai", "uang cash"), ("kontan",)),
    ("LinkAja", ("linkaja", "link aja"), ()),
    ("BSI", ("bsi",), ()),
    ("Jenius", (), ("jenius",)),
    ("blu", ("blu bca",), ("blu",)),
)
SAMBUNG = r"((?:pakai|pake|via|lewat|dari|bayar|bayar pakai|bayar pake)\s+)?"
HINT_EVERY = 600  # petunjuk untuk teks tanpa nominal paling sering sekali per 10 menit
PICK_TTL = 1800  # daftar kategori bernomor berlaku 30 menit
BUKTI_MAX = 300
BUKTI_SUARA_MAX = 2000  # transkrip utuh (suara paling lama 2 menit), terlihat di web
CATATAN_SUARA = 60
ISIAN = re.compile(r"^\s*(?:(?:oke|ok|jadi|eh|ehm|em|tadi|terus|halo|gufinn)\b[\s,.!;:]*)+", re.I)  # pembuka ucapan

PERINTAH = {
    "simpan": ("ok", "oke", "okay", "okey", "oce", "simpan", "ya", "iya", "yes", "y", "sip", "siap"),
    "simpan_semua": ("ok semua", "oke semua", "simpan semua", "ya semua", "semua"),
    "batal": ("batal", "buang", "batalkan", "gak jadi", "ga jadi", "nggak jadi", "tidak jadi", "hapus draf"),
    "masuk": ("masuk", "pemasukan", "jadi masuk"),
    "keluar": ("keluar", "pengeluaran", "jadi keluar"),
    "kategori": ("kategori",),
    "dompet": ("dompet",),
    "draf": ("draf", "draft", "daftar draf", "draf tertunda"),
    "hapus": ("hapus", "hapus terakhir"),
    "urungkan": ("urungkan", "undo", "batal hapus", "kembalikan"),
    "laporan": ("laporan", "hari ini", "laporan hari ini", "laporan harian"),
    "minggu": ("minggu ini", "laporan minggu ini", "laporan mingguan"),
    "bulan": ("bulan ini", "laporan bulan ini", "laporan bulanan"),
    "link": ("masuk web", "link", "tautan", "login", "link masuk", "tautan masuk", "web"),
    "chat_baru": ("chat baru", "percakapan baru", "lupakan percakapan"),
    "bantuan": ("bantuan", "menu", "help", "tolong", "?", "perintah"),
    "stiker_off": ("stiker off", "stiker mati", "matikan stiker", "sticker off"),
    "stiker_on": ("stiker on", "stiker nyala", "nyalakan stiker", "sticker on"),
}
DENGAN_ARG = {"ubah": "ubah", "ganti": "ubah", "edit": "ubah", "kategori": "kategori", "dompet": "dompet"}
FRASA = {f: k for k, v in PERINTAH.items() for f in v}
COCOK_PERSIS = {"simpan", "simpan_semua", "batal", "hapus", "urungkan", "masuk", "keluar", "chat_baru", "stiker_off",
                "stiker_on"}
BOLEH_TIPO = [f for f, k in FRASA.items() if len(f) >= 4 and k not in COCOK_PERSIS]
KOSONGKAN_DOMPET = {"kosong", "hapus", "tanpa", "-"}

def wib():
    return datetime.now(config.WIB)


def norm(text):
    t = " ".join(str(text or "").lower().split())
    return t if t == "?" else t.strip(" !.,;:")


# ---------- dompet dan kategori ----------

def _alias_dompet():
    """→ [(alias, nama tersimpan, perlu konteks)], alias terpanjang dulu. Nama yang sudah ada di database menang."""
    ada = {w["dompet"].lower(): w["dompet"] for w in db.wallet_totals() if w["dompet"]}
    rows = {}
    for nama, bebas, konteks in DOMPET:
        simpan = ada.get(nama.lower(), nama)
        rows.update({a: (simpan, False) for a in bebas})
        rows.update({a: (simpan, True) for a in konteks})
    for low, nama in ada.items():
        rows[low] = (nama, rows.get(low, ("", False))[1])
    return sorted(((a, n, k) for a, (n, k) in rows.items()), key=lambda r: -len(r[0]))


def _pola(alias):
    """Spasi di dalam alias boleh jadi titik, tanda hubung, atau hilang: "go pay" = "go-pay" = "gopay"."""
    return r"[ .\-]*".join(map(re.escape, alias.split()))


def nama_dompet(arg):
    """Nama yang diketik sesudah "dompet" → nama tersimpan, atau None kalau tidak dikenal."""
    return next((nama for alias, nama, _ in _alias_dompet() if re.fullmatch(_pola(alias), arg, re.I)), None)


def cari_dompet(text):
    """→ (nama dompet, teks tanpa nama dompet dan kata sambungnya)."""
    for alias, nama, konteks in _alias_dompet():
        rx = re.compile(r"(?<![\w])" + SAMBUNG + _pola(alias) + r"(?![\w])", re.I)
        for m in rx.finditer(text):
            if konteks and not m.group(1) and text[m.end():].strip(" .,!"):
                continue
            return nama, " ".join((text[:m.start()] + " " + text[m.end():]).split())
    return "", text


def _leaves(jenis):
    return [c for c in db.categories() if c["jenis"] == jenis and c["aktif"]]


def _leaf_ok(jenis, kategori, sub):
    return any(c["kategori"] == kategori and c["subkategori"] == sub for c in db.categories() if c["jenis"] == jenis)


def tebak_kategori(text, jenis):
    k, s = parse.guess_kategori(text or "", jenis)
    return (k, s) if k and _leaf_ok(jenis, k, s) else ("", "")


def cari_kategori(arg, jenis):
    """Nama yang diketik → daftar kategori cocok (subkategori atau kategori; boleh salah ketik ringan)."""
    a = norm(arg)
    leaves = _leaves(jenis)
    exact = [c for c in leaves if a in (c["subkategori"].lower(), c["kategori"].lower(),
                                         f"{c['kategori']} {c['subkategori']}".lower())]
    if exact:
        sub = [c for c in exact if c["subkategori"].lower() == a]
        return sub or exact
    part = [c for c in leaves if a and (a in c["subkategori"].lower() or a in c["kategori"].lower())]
    if part:
        return part
    names = {}
    for c in leaves:
        names.setdefault(c["subkategori"].lower(), []).append(c)
        names.setdefault(c["kategori"].lower(), []).append(c)
    close = difflib.get_close_matches(a, list(names), n=1, cutoff=0.75)
    return names[close[0]] if close else []


# ---------- kartu ----------

def hari_ini():
    return wib().date()


def kartu(d, judul="", baru="", tambahan=()):
    dengar = tw.kutipan(d["bukti"]) if d["sumber"] == "suara" else ""
    if baru:  # kartu sesudah diubah: cek ulang terhadap riwayat. Nominal ketikan sendiri tidak dianggap dari suara.
        cek = {**d, "sumber": "teks"} if baru == "nominal" else d
        tambahan = [*tambahan, *tw.peringatan_nominal(cek, hari_ini(), transkrip=d["bukti"])]
    return tw.kartu(d, hari_ini(), judul=judul, baru=baru, peringatan=tambahan, dengar=dengar,
                    jumlah_draf=len(db.list_drafts()))


def balas(pesan, text, draft_id=None, daftar=False):
    if not daftar:  # angka hanya berarti pilihan kalau pesan Gufinn terakhir memang daftar kategori
        _pick_clear()
    pesan["balasan"].append(partial(_kirim_balasan, pesan["nomor"], pesan.get("reply_id"), text, draft_id))


def balas_stiker(pesan, txs):
    """Antrekan stiker untuk transaksi yang baru disimpan, dikirim sesudah balasan teks. Galat saat memilih tidak
    boleh membatalkan simpan; aturan dan batasnya ada di stiker.py."""
    try:
        n = stiker.pilih(txs, hari_ini())
    except Exception as e:
        log.warning("stiker tidak dipilih (%s)", type(e).__name__)
        return
    if n:
        pesan["balasan"].append(partial(stiker.kirim, pesan["nomor"], n))


def _kirim_balasan(nomor, reply_id, text, draft_id=None):
    mid = wa.send_text(nomor, text, reply_to=reply_id)
    if draft_id and mid:
        db.add_draft_card(draft_id, mid)


# ---------- tawaran "ingat" ----------

def _tawaran_get():
    raw = db.setelan("wa_tawaran")
    tawaran = json.loads(raw) if raw else None
    return tawaran if tawaran and time.time() - tawaran["at"] <= PICK_TTL else None


def _tawaran_set(draft_id, salah, benar):
    db.setelan_set("wa_tawaran", json.dumps({"draft": draft_id, "salah": salah, "benar": benar, "at": time.time()}))


def _tawaran_clear():
    if db.setelan("wa_tawaran"):
        db.setelan_set("wa_tawaran", "")


# ---------- membuat draf ----------

def buat_draf(pesan, fields, sumber, bukti, tambahan=()):
    _tawaran_clear()  # tawaran "ingat" hanya untuk draf terakhir
    t = pesan["waktu"]
    d = db.add_draft({**fields, "sumber": sumber, "asal": "whatsapp", "bukti": (bukti or "")[:BUKTI_SUARA_MAX if sumber == "suara" else BUKTI_MAX],
                      "pesan_id": pesan["id"], "dikirim_at": t.isoformat(timespec="seconds")})
    log.info("draf %s dibuat dari pesan %s (%s)", d["id"], pesan["id"], sumber)
    balas(pesan, kartu(d, tambahan=tambahan), d["id"])
    return d


def draf_dari_teks(pesan, teks, sumber="teks", tambahan=(), bukti=None, diganti=()):
    """Teks → draf. → False kalau tidak ada nominal (pemanggil yang memutuskan balasannya)."""
    t = pesan["waktu"]
    dompet, rest = cari_dompet(teks)
    if sumber == "suara":
        rest = ISIAN.sub("", rest)
    p = parse.parse_text(rest, t.date())
    if p["error"] == "kosong":
        return False
    if sumber == "suara":
        catatan = p["catatan"]
        if p["multiple"]:  # dua nominal terucap: catatan hanya bagian milik nominal yang dipakai
            catatan = parse.parse_text(rest[:parse.parse_amount(rest)["span"][1]], t.date())["catatan"] or catatan
        p["catatan"] = parse.rapikan_catatan(catatan, CATATAN_SUARA)
    tambahan = list(tambahan)
    jumlah = p["jumlah"]
    if p["error"] == "range" and not p["ambiguous"]:
        balas(pesan, tw.salah_ketik(jumlah))
        return True
    if p["ambiguous"]:
        jumlah = jumlah * 1000
        tambahan.append(tw.dibaca_ribuan(p["jumlah"], jumlah))
    k, s = (p["kategori"], p["subkategori"]) if p["kategori"] and _leaf_ok(p["jenis"], p["kategori"], p["subkategori"]) else ("", "")
    fields = {"jenis": p["jenis"], "jumlah": jumlah, "kategori": k, "subkategori": s, "catatan": p["catatan"],
              "tanggal": p["tanggal"], "waktu": t.strftime("%H:%M") if p["tanggal"] == t.date().isoformat() else "",
              "dompet": dompet}
    fields, bidang, kunci = belajar.pakai_kebiasaan(fields, p["catatan"])
    asli = teks if bukti is None else bukti
    tambahan += tw.peringatan_nominal({**fields, "sumber": sumber}, t.date(), rest, asli)
    tambahan += tw.dari_kebiasaan(diganti, bidang, kunci)
    buat_draf(pesan, fields, sumber, asli, tambahan)
    return True


# ---------- menyimpan ----------

def _tx(d):
    return {"jenis": d["jenis"], "jumlah": d["jumlah"], "kategori": d["kategori"], "subkategori": d["subkategori"],
            "catatan": (d["catatan"] or d["subkategori"])[:80], "tanggal": d["tanggal"], "waktu": d["waktu"],
            "dompet": d["dompet"][:40], "sumber": "struk" if d["sumber"] == "struk" else "teks", "asal": "whatsapp"}


def lengkap(d):
    return bool(d["jumlah"]) and bool(d["kategori"]) and _leaf_ok(d["jenis"], d["kategori"], d["subkategori"])


# ---------- perintah ----------

def draf_aktif(pesan):
    """→ (draf, pesan galat). Kutipan menunjuk draf tertentu; tanpa kutipan dipakai draf terakhir."""
    if pesan.get("kutip"):
        d = db.draft_by_message(pesan["kutip"])
        if d:
            return d, None
        if db.latest_draft() is None:
            return None, tw.TIDAK_ADA_DRAF
        return None, tw.DRAF_KUTIPAN_HILANG
    d = db.latest_draft()
    return (d, None) if d else (None, tw.TIDAK_ADA_DRAF)


def _pick_get():
    raw = db.setelan("wa_pilih")
    try:
        pick = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not pick or time.time() - pick.get("at", 0) > PICK_TTL:
        return None
    return pick


def _pick_set(draft_id, leaves):
    db.setelan_set("wa_pilih", json.dumps({"draft": draft_id, "ids": [c["id"] for c in leaves], "at": time.time()}))


def _pick_clear():
    db.setelan_set("wa_pilih", "")


def daftar_kategori(pesan, d, leaves, judul):
    _pick_set(d["id"], leaves)
    balas(pesan, tw.daftar_kategori(leaves, judul), d["id"], daftar=True)


def pasang_kategori(pesan, d, c):
    _pick_clear()
    d = db.update_draft(d["id"], {"kategori": c["kategori"], "subkategori": c["subkategori"]})
    if not d:
        return balas(pesan, tw.DRAF_HILANG_WEB)
    db.tandai_ubahan(d["id"], "kategori")
    balas(pesan, kartu(d, tw.judul_ganti("Kategori"), "kategori"), d["id"])


def _simpan(d):
    """Draf jadi transaksi, lalu belajar dari bidang yang sempat diganti pengguna."""
    diubah = db.ubahan(d["id"])
    tx = db.commit_draft(d["id"], _tx(d))
    if tx:
        belajar.dari_simpan(d, d, diubah)
    return tx


def cmd_simpan(pesan, _arg):
    d, err = draf_aktif(pesan)
    if err:
        return balas(pesan, err)
    if not d["jumlah"]:
        return balas(pesan, tw.NOMINAL_BELUM, d["id"])
    if not lengkap(d):
        return daftar_kategori(pesan, d, _leaves(d["jenis"]), tw.PILIH_KATEGORI_DULU)
    tx = _simpan(d)
    if tx is None:
        return balas(pesan, tw.DRAF_HILANG_WEB)
    _pick_clear()
    log.info("draf %s disimpan jadi transaksi %s", d["id"], tx["id"])
    balas(pesan, tw.tersimpan(tx, hari_ini()))
    balas_stiker(pesan, [tx])


def cmd_simpan_semua(pesan, _arg):
    drafts = list(reversed(db.list_drafts()))
    if not drafts:
        return balas(pesan, tw.DRAF_KOSONG)
    saved, sisa = [], []
    for d in drafts:
        if lengkap(d) and (tx := _simpan(d)):
            saved.append(tx)
        else:
            sisa.append(d)
    if saved:
        _pick_clear()
    balas(pesan, tw.simpan_semua(saved, sisa, hari_ini()))
    if saved:
        balas_stiker(pesan, saved)


def cmd_batal(pesan, _arg):
    d, err = draf_aktif(pesan)
    if err:
        return balas(pesan, err)
    if not db.delete_draft(d["id"]):
        return balas(pesan, tw.DRAF_HILANG_WEB)
    if (_tawaran_get() or {}).get("draft") == d["id"]:
        _tawaran_clear()
    _pick_clear()
    balas(pesan, tw.draf_dibuang(d, len(db.list_drafts())))


def cmd_ubah(pesan, arg):
    d, err = draf_aktif(pesan)
    if err:
        return balas(pesan, err)
    amt = parse.parse_amount(arg or "")
    if not amt or (amt["error"] and not amt["ambiguous"]):
        return balas(pesan, tw.TULIS_NOMINAL, d["id"])
    jumlah = amt["jumlah"] * 1000 if amt["ambiguous"] else amt["jumlah"]
    d = db.update_draft(d["id"], {"jumlah": jumlah})
    if not d:
        return balas(pesan, tw.DRAF_HILANG_WEB)
    catatan = [tw.dibaca_ribuan(amt["jumlah"], jumlah)] if amt["ambiguous"] else []
    balas(pesan, kartu(d, tw.judul_ganti("Nominal"), "nominal", catatan), d["id"])


def _balik(pesan, jenis):
    d, err = draf_aktif(pesan)
    if err:
        return balas(pesan, err)
    k, s = (d["kategori"], d["subkategori"]) if d["jenis"] == jenis else tebak_kategori(d["catatan"] or d["bukti"], jenis)
    if jenis == "masuk" and not k:
        k, s = ("Lainnya", "Umum") if _leaf_ok("masuk", "Lainnya", "Umum") else ("", "")
    if d["jenis"] != jenis:  # kategorinya ditebak ulang, bukan lagi pilihan pengguna
        db.hapus_ubahan(d["id"], "kategori")
    d = db.update_draft(d["id"], {"jenis": jenis, "kategori": k, "subkategori": s})
    if not d:
        return balas(pesan, tw.DRAF_HILANG_WEB)
    balas(pesan, kartu(d, tw.judul_ganti("Jenis"), "jenis"), d["id"])


def cmd_masuk(pesan, _arg):
    _balik(pesan, "masuk")


def cmd_keluar(pesan, _arg):
    _balik(pesan, "keluar")


def cmd_kategori(pesan, arg):
    d, err = draf_aktif(pesan)
    if err:
        return balas(pesan, err)
    if not arg:
        return daftar_kategori(pesan, d, _leaves(d["jenis"]), tw.PILIH_KATEGORI)
    found = cari_kategori(arg, d["jenis"])
    if len(found) == 1:
        return pasang_kategori(pesan, d, found[0])
    if found:
        return daftar_kategori(pesan, d, found, tw.BEBERAPA_COCOK)
    daftar_kategori(pesan, d, _leaves(d["jenis"]), tw.BELUM_ADA_KATEGORI)


def pilih_nomor(pesan, n):
    pick = _pick_get()
    if not pick:
        return balas(pesan, tw.DAFTAR_KEDALUWARSA)
    d = db.get_draft(pick["draft"])
    if d is None:
        _pick_clear()
        return balas(pesan, tw.DRAF_HILANG)
    if not 1 <= n <= len(pick["ids"]):
        return balas(pesan, tw.pilih_nomor(len(pick["ids"])), d["id"], daftar=True)
    c = next((c for c in db.categories() if c["id"] == pick["ids"][n - 1]), None)
    if c is None or c["jenis"] != d["jenis"]:
        return balas(pesan, tw.KATEGORI_BERUBAH, d["id"])
    pasang_kategori(pesan, d, c)


def cmd_dompet(pesan, arg):
    d, err = draf_aktif(pesan)
    if err:
        return balas(pesan, err)
    if not arg:
        return balas(pesan, tw.TULIS_DOMPET, d["id"])
    nama = "" if arg in KOSONGKAN_DOMPET else nama_dompet(arg)
    if nama is None:
        dipakai = [w["dompet"] for w in db.wallet_totals() if w["dompet"]]
        sudah = {w.lower() for w in dipakai}
        lainnya = [n for n, _, _ in DOMPET if n.lower() not in sudah]
        return balas(pesan, tw.dompet_tak_dikenal(arg, dipakai, lainnya), d["id"])
    d = db.update_draft(d["id"], {"dompet": nama})
    if not d:
        return balas(pesan, tw.DRAF_HILANG_WEB)
    db.tandai_ubahan(d["id"], "dompet")
    balas(pesan, kartu(d, tw.judul_ganti("Dompet"), "dompet"), d["id"])


def cmd_catatan(pesan, arg):
    d, err = draf_aktif(pesan)
    if err:
        return balas(pesan, err)
    catatan = parse.rapikan_catatan(arg)
    if not catatan:
        return balas(pesan, tw.TULIS_CATATAN, d["id"])
    patch, bidang, kunci = {"catatan": catatan}, [], ""
    if not d["kategori"]:  # catatan yang sudah benar mungkin cukup untuk menebak kategori
        isi, bidang, kunci = belajar.pakai_kebiasaan({**d, **patch}, catatan)
        if not isi["kategori"]:
            isi["kategori"], isi["subkategori"] = tebak_kategori(catatan, d["jenis"])
        patch.update({k: isi[k] for k in ("kategori", "subkategori", "dompet")})
    lama = d["catatan"]
    d = db.update_draft(d["id"], patch)
    if not d:
        return balas(pesan, tw.DRAF_HILANG_WEB)
    pelajari = {"suara": belajar.tawaran_kata, "struk": belajar.belajar_struk}.get(d["sumber"])
    hasil = pelajari(lama, catatan) if pelajari else None
    _tawaran_clear()
    if hasil and hasil[0] == "tawar":
        _tawaran_set(d["id"], *hasil[1:])
    tambahan = tw.kata_dipelajari(hasil) + tw.dari_kebiasaan(bidang=bidang, kunci=kunci)
    balas(pesan, kartu(d, tw.judul_ganti("Catatan"), "catatan", tambahan), d["id"])


def cmd_ingat(pesan):
    tawaran = _tawaran_get()
    if not tawaran:
        return balas(pesan, tw.TIDAK_ADA_TAWARAN)
    _tawaran_clear()
    belajar.ingat_kata(tawaran["salah"], tawaran["benar"])
    balas(pesan, tw.diingat(tawaran["salah"], tawaran["benar"]))


def cmd_lupakan(pesan, arg):
    if not arg.strip(" .!?"):
        return balas(pesan, tw.LUPAKAN_APA)
    balas(pesan, tw.dilupakan(arg, *belajar.lupakan(arg)))


def cmd_draf(pesan, _arg):
    drafts = db.list_drafts()
    if not drafts:
        return balas(pesan, tw.DRAF_KOSONG)
    balas(pesan, tw.daftar_draf(drafts, {d["id"] for d in drafts if lengkap(d)}, hari_ini()))


def _wa_tx(deleted):
    row = db.connect().execute(
        "SELECT * FROM transactions WHERE user_id=? AND asal='whatsapp' AND " +
        ("deleted_at >= datetime('now','-30 days') ORDER BY deleted_at DESC, id DESC" if deleted
         else "deleted_at IS NULL ORDER BY id DESC") + " LIMIT 1", (db.uid(),)).fetchone()
    return dict(row) if row else None


def cmd_hapus(pesan, arg):
    tx = _wa_tx(False)
    if arg != "terakhir":  # "hapus" saja: jangan sampai catatan tersimpan terhapus padahal yang dimaksud draf
        if pesan.get("kutip") and db.draft_by_message(pesan["kutip"]):
            return cmd_batal(pesan, "")
        draf = db.latest_draft()
        if draf and (not tx or draf["created_at"] > tx["created_at"]):
            return balas(pesan, tw.hapus_pilih(draf, tx))
    if not tx:
        return balas(pesan, tw.TIDAK_ADA_HAPUS)
    db.delete_tx(tx["id"])
    log.info("transaksi %s dipindah ke Sampah dari WhatsApp", tx["id"])
    balas(pesan, tw.dipindah_ke_sampah(tx, hari_ini()))


def cmd_urungkan(pesan, _arg):
    tx = _wa_tx(True)
    if not tx or not db.restore_tx(tx["id"]):
        return balas(pesan, tw.SAMPAH_KOSONG)
    log.info("transaksi %s dikembalikan dari Sampah lewat WhatsApp", tx["id"])
    balas(pesan, tw.dikembalikan(tx, hari_ini()))


def cmd_laporan(pesan, _arg):
    sekarang = wib()
    balas(pesan, tw.harian(sekarang.date(), sekarang.hour))


def cmd_minggu(pesan, _arg):
    today = hari_ini()
    balas(pesan, tw.mingguan(today - timedelta(today.weekday()), today))


def cmd_bulan(pesan, _arg):
    today = hari_ini()
    balas(pesan, tw.bulanan(today.year, today.month, today))


LINK_SECONDS = 600


def _teks_tautan_masuk():
    """Buat token acak 32 byte dan kode 8 angka untuk orang aktif. Simpan hash saja selama 10 menit."""
    kode = kode_masuk.buat(db.uid())
    if kode is None:  # batas minta per orang: tautan juga tidak dibuat
        return tw.MASUK_TERLALU_SERING
    token = secrets.token_urlsafe(32)
    db.save_wa_login(hashlib.sha256(token.encode()).hexdigest(), int(time.time()) + LINK_SECONDS)
    link = f"{config.GUFINN_ORIGIN}/gufinn/masuk?t={token}"
    return tw.tautan_masuk(link, wib() + timedelta(seconds=LINK_SECONDS), kode_masuk.tampil(kode))


def kirim_tautan_masuk(nomor):
    """Dijalankan di antrean kirim: tautan dibuat untuk pemilik nomor itu, dan hanya kalau orangnya masih aktif."""
    user_id = orang.uid_nomor(nomor)
    if user_id is None:
        return
    with db.sebagai(user_id):
        wa.send_text(nomor, _teks_tautan_masuk())
        _pick_clear()
    log.info("tautan masuk web dikirim")


def kirim_sambutan(user_id):
    """Sambutan sekali untuk anggota baru → True kalau terkirim. Galat WAHA tidak dilempar (undangan tetap sah)."""
    nomor = orang.nomor_pengguna(user_id)
    if not nomor or user_id == db.PEMILIK:
        return False
    try:
        wa.send_text(nomor[0], tw.sambutan(orang.nama(user_id)), wajib=True)
    except wa.WahaError as e:
        log.warning("sambutan anggota %s belum terkirim: %s", user_id, e)
        return False
    log.info("sambutan anggota %s dikirim", user_id)
    with db.sebagai(user_id):
        stiker.sapa(nomor[0])
    return True


def cmd_link(pesan, _arg):
    if not re.fullmatch(r"[0-9a-f]{64}", config.GUFINN_ACCESS_HASH):  # tanpa ini tautannya pasti ditolak web
        return balas(pesan, tw.AKSES_WEB_MATI)
    balas(pesan, _teks_tautan_masuk())


def cmd_chat_baru(pesan, _arg):
    ai.reset_history()
    balas(pesan, tw.AI_CHAT_BARU)


def cmd_bantuan(pesan, _arg):
    balas(pesan, tw.BANTUAN + (tw.BANTUAN_PEMILIK if db.uid() == db.PEMILIK else ""))
    pesan["balasan"].append(partial(stiker.sapa, pesan["nomor"]))


def cmd_stiker_off(pesan, _arg):
    stiker.set_aktif(False)
    balas(pesan, tw.STIKER_MATI)


def cmd_stiker_on(pesan, _arg):
    stiker.set_aktif(True)
    balas(pesan, tw.STIKER_NYALA)


# ---------- orang (khusus pemilik) ----------

NOMOR = r"(\+?\d[\d .\-]{6,20}\d)"
PERINTAH_ORANG = (
    # nomor pendek ikut ditangkap supaya pemilik diberi tahu nomornya salah, bukan dibuatkan draf
    ("undang", re.compile(r"undang\s+(\+?\d[\d .\-]*\d|\d)(?:\s+(.+))?", re.I)),
    ("nonaktifkan", re.compile(r"(?:nonaktifkan|matikan)\s+" + NOMOR, re.I)),
    ("aktifkan", re.compile(r"aktifkan\s+" + NOMOR, re.I)),
)
DAFTAR_ORANG = {"orang", "daftar orang", "anggota", "daftar anggota"}


def perintah_orang(pesan, teks):
    """→ True kalau pesan ini perintah orang (sudah dijawab). Anggota diberi tahu bahwa ini khusus pemilik."""
    t = " ".join(teks.split())
    if norm(t) in DAFTAR_ORANG:
        if db.uid() != db.PEMILIK:
            return False  # kata biasa untuk anggota, biarkan jalur lain menjawab
        balas(pesan, tw.daftar_orang(orang.daftar()))
        return True
    for nama, rx in PERINTAH_ORANG:
        m = rx.fullmatch(t.strip(" .!"))
        if not m:
            continue
        if db.uid() != db.PEMILIK:
            balas(pesan, tw.KHUSUS_PEMILIK)
            return True
        try:
            if nama == "undang":
                baru = orang.undang(m.group(1), m.group(2) or "")
                log.info("anggota %s diundang lewat WhatsApp", baru["id"])
                pesan["balasan"].append(partial(_kirim_undangan, pesan["nomor"], pesan.get("reply_id"), baru))
                _pick_clear()
                return True
            row = orang.cari_anggota(m.group(1))
            row = orang.set_aktif(row["id"], nama == "aktifkan")
            log.info("anggota %s %s lewat WhatsApp", row["id"], nama)
            balas(pesan, tw.orang_diubah(row["nama"], orang.samar(row["nomor"]), bool(row["aktif"])))
        except orang.Ditolak as e:
            balas(pesan, f"⚠️ {e}")
        return True
    return False


def _kirim_undangan(nomor_pemilik, reply_id, baru):
    terkirim = kirim_sambutan(baru["id"])
    wa.send_text(nomor_pemilik, tw.orang_diundang(baru["nama"], orang.samar(baru["nomor"]), terkirim), reply_to=reply_id)


def perintah(t, pesan=None):
    """Kenali perintah setelah memastikan argumen tidak memuat bagian dari catatan transaksi."""
    if t in FRASA:
        return FRASA[t], "terakhir" if t == "hapus terakhir" else ""
    first, _, rest = t.partition(" ")
    name = DENGAN_ARG.get(first)
    if name == "ubah" and (parse.parse_amount(rest) or {}).get("span") == (0, len(rest)):
        return name, rest
    if re.search(r"\d", t):
        return None, None
    if not name and len(first) >= 5 and rest:
        close = difflib.get_close_matches(first, ("kategori", "dompet"), n=1, cutoff=0.8)
        name = close[0] if close else None
    if name == "dompet" and (not rest or rest in KOSONGKAN_DOMPET or nama_dompet(rest) or draf_aktif(pesan or {})[0]):
        return name, rest  # nama tak dikenal tetap dijawab kalau ada draf yang bisa diubah
    if name == "kategori":
        d, _ = draf_aktif(pesan or {})
        if rest and cari_kategori(rest, d["jenis"] if d else "keluar"):
            return name, rest
    if name:
        return None, None
    if len(t) >= 4:
        close = difflib.get_close_matches(t, BOLEH_TIPO, n=1, cutoff=0.8)
        if close:
            return FRASA[close[0]], ""
    return None, None


def petunjuk(pesan):
    last = float(db.setelan("wa_petunjuk_at") or 0)
    if time.time() - last < HINT_EVERY:
        log.info("pesan %s tanpa nominal, petunjuk sudah dikirim baru-baru ini", pesan["id"])
        return
    db.setelan_set("wa_petunjuk_at", str(time.time()))
    balas(pesan, tw.PETUNJUK)


PERINTAH_BELAJAR = re.compile(r"\s*(catatan|lupakan)(?:[\s:]+(.*?))?\s*", re.I | re.S)


def perintah_belajar(pesan, teks):
    """"ingat", "catatan <teks>", dan "lupakan <kata>" → True kalau sudah dijawab. Dengan nominal, atau "catatan" yang
    diikuti angka ("catatan 2 gelas"), itu catatan transaksi baru."""
    if norm(teks) == "ingat":
        log.info("pesan %s: perintah ingat", pesan["id"])
        cmd_ingat(pesan)
        return True
    m = PERINTAH_BELAJAR.fullmatch(teks)
    arg = (m[2] or "") if m else ""
    nama = m[1].lower() if m else ""
    if not m or parse.bernominal(arg) or (nama == "catatan" and arg[:1].isdigit()):
        return False
    log.info("pesan %s: perintah %s", pesan["id"], nama)
    (cmd_catatan if nama == "catatan" else cmd_lupakan)(pesan, arg)
    return True


def on_text(pesan, teks):
    t = norm(teks)
    if not t:
        return
    if perintah_orang(pesan, teks) or perintah_belajar(pesan, teks):
        return
    pick = _pick_get()
    if re.fullmatch(r"\d{1,2}", t):
        if pick:
            return pilih_nomor(pesan, int(t))
        # isi yang masih ada di sini berarti daftarnya sudah lewat waktu
        return balas(pesan, tw.DAFTAR_KEDALUWARSA if db.setelan("wa_pilih") else tw.ANGKA_SAJA)
    name, arg = perintah(t, pesan)
    if name:
        log.info("pesan %s: perintah %s", pesan["id"], name)
        return COMMANDS[name](pesan, arg)
    if pick and not re.search(r"\d", t):
        d = db.get_draft(pick["draft"])
        found = [c for c in cari_kategori(t, d["jenis"]) if c["id"] in pick["ids"]] if d else []
        if len(found) == 1:
            return pasang_kategori(pesan, d, found[0])
        if found:
            return daftar_kategori(pesan, d, found, tw.BEBERAPA_COCOK)
    if not draf_dari_teks(pesan, teks):
        petunjuk(pesan)


OCR_WAIT = 30  # detik menunggu kalau pembaca struk sedang dipakai


def baca_struk(data):
    """Bytes gambar → baris OCR. Menunggu sebentar kalau pembaca struk sedang dipakai proses lain."""
    end = time.monotonic() + OCR_WAIT
    while True:
        try:
            return ocr.run(data)
        except ocr.Busy:
            if time.monotonic() > end:
                raise
            time.sleep(1)


def on_photo(pesan):
    """Foto struk → OCR di server → draf sumber struk. Foto tidak disimpan; keterangan foto ikut dibaca."""
    if not config.OCR_ENABLED:
        return balas(pesan, tw.STRUK_MATI)
    url = (pesan.get("media") or {}).get("url")
    if not url:
        return balas(pesan, tw.FOTO_BELUM_SAMPAI)
    try:
        data = wa.download_media(url)
    except ValueError:
        return balas(pesan, tw.FOTO_BESAR)
    except wa.WahaError as e:
        log.warning("foto %s tidak bisa diambil: %s", pesan["id"], e)
        return balas(pesan, tw.FOTO_GAGAL)
    try:
        lines = baca_struk(data)
    except ocr.Busy:
        return balas(pesan, tw.STRUK_SIBUK)
    except TimeoutError:
        return balas(pesan, tw.STRUK_LAMA)
    except ValueError:
        return balas(pesan, tw.BUKAN_GAMBAR)
    except RuntimeError as e:
        log.warning("OCR foto %s gagal: %s", pesan["id"], type(e).__name__)
        return balas(pesan, tw.STRUK_KABUR)
    finally:
        del data
    return partial(_draf_foto, pesan, lines)


def _draf_foto(pesan, lines):
    t = pesan["waktu"]
    r = parse.parse_receipt(lines, t.date())
    dompet, rest = cari_dompet(pesan.get("teks") or "")
    jumlah, catatan, tambahan = r["jumlah"], r["catatan"] or "", []
    if rest:
        p = parse.parse_text(rest, t.date())
        if p["catatan"]:
            catatan = p["catatan"]
        if not jumlah and p["jumlah"] and not p["error"]:
            jumlah = p["jumlah"]
    k, s = (r["kategori"], r["subkategori"]) if r["kategori"] and _leaf_ok(r["jenis"], r["kategori"], r["subkategori"]) else ("", "")
    if not k and rest:
        k, s = tebak_kategori(rest, r["jenis"])
    if not jumlah:
        tambahan.append(tw.STRUK_TANPA_TOTAL)
    elif r["confidence"] == "low" and r["jumlah"]:
        tambahan.append(tw.STRUK_KURANG_YAKIN)
    catatan, pasangan = belajar.catatan_struk(parse.potong(catatan, 80))
    if pasangan and not k:
        k, s = tebak_kategori(catatan, r["jenis"])
    fields = {"jenis": r["jenis"], "jumlah": jumlah, "kategori": k, "subkategori": s, "catatan": parse.potong(catatan, 80),
              "tanggal": r["tanggal"], "dompet": dompet,
              "waktu": r["waktu"] or (t.strftime("%H:%M") if r["tanggal"] == t.date().isoformat() else "")}
    fields, bidang, kunci = belajar.pakai_kebiasaan(fields, f"{catatan} {r['catatan']}")
    tambahan += tw.peringatan_nominal({**fields, "sumber": "struk"}, hari_ini())
    tambahan += tw.dari_kebiasaan(bidang=bidang, kunci=kunci, struk=pasangan)
    buat_draf(pesan, fields, "struk", pesan.get("teks") or "", tambahan)


def ubah_suara(data):
    tambahan = belajar.hotwords()
    end = time.monotonic() + OCR_WAIT
    while True:
        try:
            return stt.run(data, tambahan) if tambahan else stt.run(data)
        except stt.Busy:
            if time.monotonic() > end:
                raise
            time.sleep(1)


def on_voice(pesan):
    """Pesan suara → teks di server → diperlakukan seperti teks dengan sumber suara. Audio tidak disimpan."""
    if not config.WA_STT:
        return balas(pesan, tw.SUARA_MATI)
    if pesan.get("detik", 0) > stt.MAX_SECONDS:
        return balas(pesan, tw.SUARA_PANJANG)
    url = (pesan.get("media") or {}).get("url")
    if not url:
        return balas(pesan, tw.SUARA_BELUM_SAMPAI)
    try:
        data = wa.download_media(url)
    except ValueError:
        return balas(pesan, tw.SUARA_BESAR)
    except wa.WahaError as e:
        log.warning("suara %s tidak bisa diambil: %s", pesan["id"], e)
        return balas(pesan, tw.SUARA_GAGAL_AMBIL)
    try:
        hasil = ubah_suara(data)
    except stt.Busy:
        return balas(pesan, tw.SUARA_SIBUK)
    except TimeoutError:
        return balas(pesan, tw.SUARA_LAMA)
    except ValueError as e:
        return balas(pesan, tw.SUARA_LEBIH_2_MENIT if "2 menit" in str(e) else tw.SUARA_RUSAK)
    except RuntimeError as e:
        log.warning("transkripsi %s gagal: %s", pesan["id"], type(e).__name__)
        return balas(pesan, tw.SUARA_BELUM_TERBACA)
    finally:
        del data
    teks = " ".join((hasil.get("teks") or "").split())
    log.info("pesan suara %s ditranskripsi (%s detik audio)", pesan["id"], hasil.get("detik"))
    if not teks:
        return balas(pesan, tw.SUARA_HENING)
    return partial(_draf_suara, pesan, teks)


def _draf_suara(pesan, teks):
    rapi, diganti = belajar.terapkan(stt.kata(teks))
    rapi = stt.angka(stt.angka_dari_kata(rapi))  # bukti tetap transkrip asli
    if not draf_dari_teks(pesan, rapi, "suara", bukti=teks, diganti=diganti):
        balas(pesan, tw.suara_tanpa_nominal(tw.kutipan(teks)))


# Kata tanya tetap ke AI walau ada nominal ("apakah kopi 38rb boros?"). Sapaan dan keterangan waktu tidak ada di sini:
# tanpa nominal pesannya sudah ke AI, dan dengan nominal ("pagi ini kopi 20rb", "halo parkir 5rb") itu catatan.
AWALAN_AI = re.compile(
    r"^(?:apa|apakah|berapa|kenapa|mengapa|bagaimana|bandingkan|analisis|analisa|jelaskan)\b", re.I)


def perlu_ai(pesan, teks):
    """Klasifikasi tanpa mengubah data; panggilan model nantinya terjadi di luar transaksi database."""
    t = norm(teks)
    if not t or t in FRASA or t in DAFTAR_ORANG or t == "ingat":
        return False
    if any(rx.fullmatch(" ".join(teks.split()).strip(" .!")) for _, rx in PERINTAH_ORANG):
        return False
    m = PERINTAH_BELAJAR.fullmatch(teks)
    if m and not parse.bernominal(m[2] or "") and not (m[1].lower() == "catatan" and (m[2] or "")[:1].isdigit()):
        return False
    if re.fullmatch(r"\d{1,2}", t) or perintah(t, pesan)[0] or _pick_get():
        return False
    return bool(AWALAN_AI.match(t)) or parse.parse_amount(teks) is None


def _balas_ai(pesan, pertanyaan, jawaban):
    ai.save_history(pertanyaan, jawaban)
    balas(pesan, jawaban)


def jawab_ai(pesan, pertanyaan):
    try:
        jawaban = ai.ask(pertanyaan)
    except ai.AIError as e:
        log.warning("AI untuk pesan %s gagal: %s", pesan["id"], type(e).__name__)
        return partial(balas, pesan, tw.AI_GAGAL)
    return partial(_balas_ai, pesan, pertanyaan, jawaban)


def handle(pesan):
    if pesan["jenis"] == "teks":
        if ai.configured() and perlu_ai(pesan, pesan["teks"]):
            return jawab_ai(pesan, pesan["teks"])
        return partial(on_text, pesan, pesan["teks"])
    if pesan["jenis"] == "gambar":
        return on_photo(pesan)
    if pesan["jenis"] == "suara":
        return on_voice(pesan)
    log.info("pesan %s jenis lain, diberi petunjuk", pesan["id"])
    return partial(petunjuk, pesan)


COMMANDS = {
    "simpan": cmd_simpan, "simpan_semua": cmd_simpan_semua, "batal": cmd_batal, "ubah": cmd_ubah,
    "masuk": cmd_masuk, "keluar": cmd_keluar, "kategori": cmd_kategori, "dompet": cmd_dompet, "draf": cmd_draf,
    "hapus": cmd_hapus, "urungkan": cmd_urungkan, "laporan": cmd_laporan, "minggu": cmd_minggu, "bulan": cmd_bulan,
    "link": cmd_link, "chat_baru": cmd_chat_baru, "bantuan": cmd_bantuan,
    "stiker_off": cmd_stiker_off, "stiker_on": cmd_stiker_on,
}
wa.handler = handle
