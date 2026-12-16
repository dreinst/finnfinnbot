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

from . import config, db, ocr, parse, report, stt, wa

log = logging.getLogger("finnfinn.wachat")
BULAN = report.BULAN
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
    "bantuan": ("bantuan", "menu", "help", "tolong", "?", "perintah"),
}
DENGAN_ARG = {"ubah": "ubah", "ganti": "ubah", "edit": "ubah", "kategori": "kategori", "dompet": "dompet"}
FRASA = {f: k for k, v in PERINTAH.items() for f in v}
COCOK_PERSIS = {"simpan", "simpan_semua", "batal", "hapus", "urungkan", "masuk", "keluar"}
BOLEH_TIPO = [f for f, k in FRASA.items() if len(f) >= 4 and k not in COCOK_PERSIS]
KOSONGKAN_DOMPET = {"kosong", "hapus", "tanpa", "-"}

BANTUAN = ("*Cara pakai Gufinn* 📒\n"
           "Kirim catatan seperti *kopi tuku 38rb gopay*, foto struk, atau pesan suara. Aku buatkan draf dulu.\n\n"
           "*ok* simpan draf terakhir (atau draf yang kamu balas)\n"
           "*ok semua* simpan semua draf yang lengkap\n"
           "*ubah 40rb* ganti nominal\n"
           "*kategori* pilih kategori, *kategori transportasi* langsung\n"
           "*dompet bca* ganti dompet\n"
           "*masuk* atau *keluar* balik jenisnya\n"
           "*batal* buang draf, *draf* lihat draf tertunda\n"
           "*hapus* pindahkan catatan terakhir ke Sampah, *urungkan* kembalikan\n"
           "*laporan*, *minggu ini*, *bulan ini* ringkasan\n"
           "*masuk web* tautan masuk ke Gufinn di web")
PETUNJUK = ("Aku belum menemukan nominalnya 🙈\n"
            "Contoh: *kopi tuku 38rb gopay*, *gaji 7,5jt*, atau kirim foto struk.\n"
            "Balas *menu* untuk daftar perintah.")


def rp(n):
    return report.rp(n)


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

def kapan(d):
    try:
        t = datetime.strptime(d["tanggal"], "%Y-%m-%d")
    except ValueError:
        return d["waktu"]
    return f"{t.day} {BULAN[t.month - 1]}" + (f" {d['waktu'].replace(':', '.')}" if d["waktu"] else "")


def ringkas(d):
    """Satu baris: Keluar Rp 38.000 · Kopi tuku · 16 Des 10.23."""
    jumlah = rp(d["jumlah"]) if d["jumlah"] else "nominal belum ada"
    return " · ".join(x for x in (f"{'Masuk' if d['jenis'] == 'masuk' else 'Keluar'} {jumlah}", d["catatan"], kapan(d)) if x)


def kartu(d, judul="Draf baru 📝", tambahan=()):
    lines = [judul, f"{'Masuk' if d['jenis'] == 'masuk' else 'Keluar'} *{rp(d['jumlah'])}*" if d["jumlah"]
             else f"{'Masuk' if d['jenis'] == 'masuk' else 'Keluar'} *nominal belum ada*",
             f"{d['kategori']} › {d['subkategori']}" if d["kategori"] else "Kategori belum ketemu",
             " · ".join(x for x in (d["dompet"], d["catatan"], kapan(d)) if x)]
    lines += [t for t in tambahan if t]
    lines.append("")
    if not d["jumlah"]:
        lines.append("Nominalnya belum ada. Balas *ubah 38rb* dengan nominal yang benar.")
    elif not d["kategori"]:
        lines.append("Balas *kategori* untuk memilih kategori, lalu *ok* untuk simpan. Bisa juga *batal*.")
    else:
        lines.append("Balas *ok* untuk simpan. Bisa juga *ubah 40rb*, *kategori*, *dompet bca*, *masuk*, atau *batal*.")
    n = len(db.list_drafts())
    if n > 1:
        lines.append(f"Ada {n} draf tertunda. Balas *draf* untuk melihat semuanya.")
    return "\n".join(lines)


def balas(pesan, text, draft_id=None):
    pesan["balasan"].append(partial(_kirim_balasan, pesan["nomor"], pesan.get("reply_id"), text, draft_id))


def _kirim_balasan(nomor, reply_id, text, draft_id=None):
    mid = wa.send_text(nomor, text, reply_to=reply_id)
    if draft_id and mid:
        db.add_draft_card(draft_id, mid)


# ---------- membuat draf ----------

def buat_draf(pesan, fields, sumber, bukti, tambahan=()):
    t = pesan["waktu"]
    d = db.add_draft({**fields, "sumber": sumber, "asal": "whatsapp", "bukti": (bukti or "")[:BUKTI_MAX],
                      "pesan_id": pesan["id"], "dikirim_at": t.isoformat(timespec="seconds")})
    log.info("draf %s dibuat dari pesan %s (%s)", d["id"], pesan["id"], sumber)
    balas(pesan, kartu(d, tambahan=tambahan), d["id"])
    return d


def draf_dari_teks(pesan, teks, sumber="teks", tambahan=(), bukti=None):
    """Teks → draf. → False kalau tidak ada nominal (pemanggil yang memutuskan balasannya)."""
    t = pesan["waktu"]
    dompet, rest = cari_dompet(teks)
    p = parse.parse_text(rest, t.date())
    if p["error"] == "kosong":
        return False
    tambahan = list(tambahan)
    jumlah = p["jumlah"]
    if p["error"] == "range" and not p["ambiguous"]:
        balas(pesan, f"Nominal {rp(jumlah)} kelihatannya salah ketik 🤔 Coba kirim ulang, misalnya *kopi 25rb*.")
        return True
    if p["ambiguous"]:
        jumlah = jumlah * 1000
        tambahan.append(f"Angka {p['jumlah']} kubaca {rp(jumlah)}.")
    if p["multiple"]:
        tambahan.append("Ada lebih dari satu angka, aku pakai yang pertama.")
    k, s = (p["kategori"], p["subkategori"]) if p["kategori"] and _leaf_ok(p["jenis"], p["kategori"], p["subkategori"]) else ("", "")
    fields = {"jenis": p["jenis"], "jumlah": jumlah, "kategori": k, "subkategori": s, "catatan": p["catatan"],
              "tanggal": p["tanggal"], "waktu": t.strftime("%H:%M") if p["tanggal"] == t.date().isoformat() else "",
              "dompet": dompet}
    buat_draf(pesan, fields, sumber, teks if bukti is None else bukti, tambahan)
    return True


# ---------- menyimpan ----------

def _tx(d):
    return {"jenis": d["jenis"], "jumlah": d["jumlah"], "kategori": d["kategori"], "subkategori": d["subkategori"],
            "catatan": (d["catatan"] or d["subkategori"])[:80], "tanggal": d["tanggal"], "waktu": d["waktu"],
            "dompet": d["dompet"][:40], "sumber": "struk" if d["sumber"] == "struk" else "teks", "asal": "whatsapp"}


def lengkap(d):
    return bool(d["jumlah"]) and bool(d["kategori"]) and _leaf_ok(d["jenis"], d["kategori"], d["subkategori"])


def total_keluar():
    today = wib().date()
    return (report.sums(today.isoformat(), today.isoformat())[1],
            report.sums(today.replace(day=1).isoformat(), today.isoformat())[1])


def tersimpan_text(tx):
    hari, bulan = total_keluar()
    return (f"Tersimpan ✅\n{'Masuk' if tx['jenis'] == 'masuk' else 'Keluar'} *{rp(tx['jumlah'])}* · "
            f"{tx['kategori']} › {tx['subkategori']}\n"
            f"Hari ini keluar {rp(hari)} · Bulan ini {rp(bulan)}\n"
            "Salah? balas *hapus*")


# ---------- perintah ----------

def draf_aktif(pesan):
    """→ (draf, pesan galat). Kutipan menunjuk draf tertentu; tanpa kutipan dipakai draf terakhir."""
    if pesan.get("kutip"):
        d = db.draft_by_message(pesan["kutip"])
        if d:
            return d, None
        if db.latest_draft() is None:
            return None, "Tidak ada draf yang menunggu. Kirim catatan dulu, misalnya *kopi tuku 38rb gopay*."
        return None, "Draf yang kamu balas sudah tidak ada (mungkin sudah disimpan atau dibuang). Balas *draf* untuk melihat yang tersisa."
    d = db.latest_draft()
    return (d, None) if d else (None, "Tidak ada draf yang menunggu. Kirim catatan dulu, misalnya *kopi tuku 38rb gopay*.")


def _pick_get():
    raw = db.meta_get("wa_pilih")
    try:
        pick = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not pick or time.time() - pick.get("at", 0) > PICK_TTL:
        return None
    return pick


def _pick_set(draft_id, leaves):
    db.meta_set("wa_pilih", json.dumps({"draft": draft_id, "ids": [c["id"] for c in leaves], "at": time.time()}))


def _pick_clear():
    db.meta_set("wa_pilih", "")


def daftar_kategori(pesan, d, leaves, judul):
    _pick_set(d["id"], leaves)
    lines = [judul] + [f"{n}. {c['kategori']} › {c['subkategori']}" for n, c in enumerate(leaves, 1)]
    balas(pesan, "\n".join(lines), d["id"])


def pasang_kategori(pesan, d, c):
    _pick_clear()
    d = db.update_draft(d["id"], {"kategori": c["kategori"], "subkategori": c["subkategori"]})
    if not d:
        return balas(pesan, "Draf itu sudah disimpan atau dibuang dari web.")
    balas(pesan, kartu(d, "Kategori diganti ✏️"), d["id"])


def cmd_simpan(pesan, _arg):
    d, err = draf_aktif(pesan)
    if err:
        return balas(pesan, err)
    if not d["jumlah"]:
        return balas(pesan, "Nominalnya belum ada. Balas *ubah 38rb* dulu, lalu *ok*.", d["id"])
    if not lengkap(d):
        return daftar_kategori(pesan, d, _leaves(d["jenis"]), "Pilih kategori dulu ya, balas nomornya:")
    tx = db.commit_draft(d["id"], _tx(d))
    if tx is None:
        return balas(pesan, "Draf itu sudah disimpan atau dibuang dari web.")
    _pick_clear()
    log.info("draf %s disimpan jadi transaksi %s", d["id"], tx["id"])
    balas(pesan, tersimpan_text(tx))


def cmd_simpan_semua(pesan, _arg):
    drafts = list(reversed(db.list_drafts()))
    if not drafts:
        return balas(pesan, "Tidak ada draf yang menunggu.")
    saved, sisa = [], 0
    for d in drafts:
        if lengkap(d) and (tx := db.commit_draft(d["id"], _tx(d))):
            saved.append(tx)
        else:
            sisa += 1
    if saved:
        _pick_clear()
    keluar = sum(t["jumlah"] for t in saved if t["jenis"] == "keluar")
    masuk = sum(t["jumlah"] for t in saved if t["jenis"] == "masuk")
    hari, bulan = total_keluar()
    lines = [f"Tersimpan ✅ {len(saved)} draf" if saved else "Belum ada draf yang lengkap untuk disimpan."]
    if saved:
        lines.append(" · ".join(x for x in (f"Keluar *{rp(keluar)}*" if keluar else "", f"Masuk *{rp(masuk)}*" if masuk else "") if x))
        lines.append(f"Hari ini keluar {rp(hari)} · Bulan ini {rp(bulan)}")
    if sisa:
        lines.append(f"{sisa} draf belum lengkap (nominal atau kategori). Balas *draf* untuk melihat.")
    balas(pesan, "\n".join(lines))


def cmd_batal(pesan, _arg):
    d, err = draf_aktif(pesan)
    if err:
        return balas(pesan, err)
    if not db.delete_draft(d["id"]):
        return balas(pesan, "Draf itu sudah disimpan atau dibuang dari web.")
    _pick_clear()
    sisa = len(db.list_drafts())
    balas(pesan, f"Draf dibuang 🗑\n{ringkas(d)}" + (f"\nMasih ada {sisa} draf tertunda." if sisa else ""))


def cmd_ubah(pesan, arg):
    d, err = draf_aktif(pesan)
    if err:
        return balas(pesan, err)
    amt = parse.parse_amount(arg or "")
    if not amt or (amt["error"] and not amt["ambiguous"]):
        return balas(pesan, "Tulis nominalnya, misalnya *ubah 40rb* atau *ubah 125000*.", d["id"])
    jumlah = amt["jumlah"] * 1000 if amt["ambiguous"] else amt["jumlah"]
    d = db.update_draft(d["id"], {"jumlah": jumlah})
    if not d:
        return balas(pesan, "Draf itu sudah disimpan atau dibuang dari web.")
    balas(pesan, kartu(d, "Nominal diganti ✏️", [f"Angka {amt['jumlah']} kubaca {rp(jumlah)}." if amt["ambiguous"] else ""]), d["id"])


def _balik(pesan, jenis):
    d, err = draf_aktif(pesan)
    if err:
        return balas(pesan, err)
    k, s = (d["kategori"], d["subkategori"]) if d["jenis"] == jenis else tebak_kategori(d["catatan"] or d["bukti"], jenis)
    if jenis == "masuk" and not k:
        k, s = ("Lainnya", "Umum") if _leaf_ok("masuk", "Lainnya", "Umum") else ("", "")
    d = db.update_draft(d["id"], {"jenis": jenis, "kategori": k, "subkategori": s})
    if not d:
        return balas(pesan, "Draf itu sudah disimpan atau dibuang dari web.")
    balas(pesan, kartu(d, "Jenis diganti ✏️"), d["id"])


def cmd_masuk(pesan, _arg):
    _balik(pesan, "masuk")


def cmd_keluar(pesan, _arg):
    _balik(pesan, "keluar")


def cmd_kategori(pesan, arg):
    d, err = draf_aktif(pesan)
    if err:
        return balas(pesan, err)
    if not arg:
        return daftar_kategori(pesan, d, _leaves(d["jenis"]), "Pilih kategori, balas nomornya:")
    found = cari_kategori(arg, d["jenis"])
    if len(found) == 1:
        return pasang_kategori(pesan, d, found[0])
    if found:
        return daftar_kategori(pesan, d, found, "Ada beberapa yang cocok, balas nomornya:")
    daftar_kategori(pesan, d, _leaves(d["jenis"]), "Kategori itu belum ada. Pilih salah satu, balas nomornya:")


def pilih_nomor(pesan, n):
    pick = _pick_get()
    if not pick:
        return balas(pesan, "Daftar kategorinya sudah lewat. Balas *kategori* untuk melihat lagi.")
    d = db.get_draft(pick["draft"])
    if d is None:
        _pick_clear()
        return balas(pesan, "Draf itu sudah tidak ada (mungkin sudah disimpan atau dibuang).")
    if not 1 <= n <= len(pick["ids"]):
        return balas(pesan, f"Pilih nomor 1 sampai {len(pick['ids'])}.", d["id"])
    c = next((c for c in db.categories() if c["id"] == pick["ids"][n - 1]), None)
    if c is None or c["jenis"] != d["jenis"]:
        return balas(pesan, "Kategori itu sudah berubah. Balas *kategori* untuk melihat lagi.", d["id"])
    pasang_kategori(pesan, d, c)


def cmd_dompet(pesan, arg):
    d, err = draf_aktif(pesan)
    if err:
        return balas(pesan, err)
    if not arg:
        return balas(pesan, "Tulis nama dompetnya, misalnya *dompet bca* atau *dompet tunai*.", d["id"])
    nama = "" if arg in KOSONGKAN_DOMPET else nama_dompet(arg)
    d = db.update_draft(d["id"], {"dompet": nama})
    if not d:
        return balas(pesan, "Draf itu sudah disimpan atau dibuang dari web.")
    balas(pesan, kartu(d, "Dompet diganti ✏️"), d["id"])


def cmd_draf(pesan, _arg):
    drafts = db.list_drafts()
    if not drafts:
        return balas(pesan, "Tidak ada draf yang menunggu 👌")
    lines = [f"Draf tertunda ({len(drafts)}):"]
    for n, d in enumerate(drafts[:10], 1):
        kurang = "" if lengkap(d) else " (belum ada nominal)" if not d["jumlah"] else " (belum ada kategori)"
        lines.append(f"{n}. {ringkas(d)}{kurang}")
    if len(drafts) > 10:
        lines.append(f"…dan {len(drafts) - 10} lagi, lihat di web.")
    lines += ["", "Balas kartu drafnya untuk mengubah, *ok* untuk yang terakhir, atau *ok semua*."]
    balas(pesan, "\n".join(lines))


def _wa_tx(deleted):
    row = db.connect().execute(
        "SELECT * FROM transactions WHERE asal='whatsapp' AND " +
        ("deleted_at >= datetime('now','-30 days') ORDER BY deleted_at DESC, id DESC" if deleted
         else "deleted_at IS NULL ORDER BY id DESC") + " LIMIT 1").fetchone()
    return dict(row) if row else None


def cmd_hapus(pesan, _arg):
    tx = _wa_tx(False)
    if not tx:
        return balas(pesan, "Belum ada catatan dari WhatsApp yang bisa dipindahkan ke Sampah.")
    db.delete_tx(tx["id"])
    log.info("transaksi %s dipindah ke Sampah dari WhatsApp", tx["id"])
    balas(pesan, f"Dipindahkan ke Sampah 🗑\n{ringkas(tx)}\nBalas *urungkan* untuk mengembalikan.")


def cmd_urungkan(pesan, _arg):
    tx = _wa_tx(True)
    if not tx or not db.restore_tx(tx["id"]):
        return balas(pesan, "Tidak ada catatan dari WhatsApp di Sampah yang bisa dikembalikan.")
    log.info("transaksi %s dikembalikan dari Sampah lewat WhatsApp", tx["id"])
    balas(pesan, f"Dikembalikan ✅\n{ringkas(tx)}")


def cmd_laporan(pesan, _arg):
    balas(pesan, wa.html_ke_wa(report.build_harian(wib().date())))


def cmd_minggu(pesan, _arg):
    today = wib().date()
    balas(pesan, wa.html_ke_wa(report.build_mingguan(today - timedelta(today.weekday()))))


def cmd_bulan(pesan, _arg):
    today = wib().date()
    balas(pesan, wa.html_ke_wa(report.build_bulanan(today.year, today.month)))


LINK_SECONDS = 600


def _teks_tautan_masuk():
    """Buat token acak 32 byte. Simpan hash saja selama 10 menit."""
    token = secrets.token_urlsafe(32)
    db.save_wa_login(hashlib.sha256(token.encode()).hexdigest(), int(time.time()) + LINK_SECONDS)
    link = f"{config.GUFINN_ORIGIN}/gufinn/masuk?t={token}"
    return (f"Tautan masuk Gufinn 🔐\n{link}\n\nBerlaku 10 menit, sekali pakai.\n"
            "Kalau kamu tidak meminta, abaikan pesan ini.")


def kirim_tautan_masuk(nomor):
    wa.send_text(nomor, _teks_tautan_masuk())
    log.info("tautan masuk web dikirim")


def cmd_link(pesan, _arg):
    if not re.fullmatch(r"[0-9a-f]{64}", config.GUFINN_ACCESS_HASH):  # tanpa ini tautannya pasti ditolak web
        return balas(pesan, "Akses web belum disiapkan, jadi tautan masuk belum bisa dikirim.")
    balas(pesan, _teks_tautan_masuk())


def cmd_bantuan(pesan, _arg):
    balas(pesan, BANTUAN)


def perintah(t, pesan=None):
    """Kenali perintah setelah memastikan argumen tidak memuat bagian dari catatan transaksi."""
    if t in FRASA:
        return FRASA[t], ""
    first, _, rest = t.partition(" ")
    name = DENGAN_ARG.get(first)
    if name == "ubah" and parse.AMOUNT_RE.fullmatch(rest):
        return name, rest
    if re.search(r"\d", t):
        return None, None
    if not name and len(first) >= 5 and rest:
        close = difflib.get_close_matches(first, ("kategori", "dompet"), n=1, cutoff=0.8)
        name = close[0] if close else None
    if name == "dompet" and (not rest or rest in KOSONGKAN_DOMPET or nama_dompet(rest)):
        return name, rest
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
    last = float(db.meta_get("wa_petunjuk_at") or 0)
    if time.time() - last < HINT_EVERY:
        log.info("pesan %s tanpa nominal, petunjuk sudah dikirim baru-baru ini", pesan["id"])
        return
    db.meta_set("wa_petunjuk_at", str(time.time()))
    balas(pesan, PETUNJUK)


def on_text(pesan, teks):
    t = norm(teks)
    if not t:
        return
    pick = _pick_get()
    if pick and re.fullmatch(r"\d{1,2}", t):
        return pilih_nomor(pesan, int(t))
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
            return daftar_kategori(pesan, d, found, "Ada beberapa yang cocok, balas nomornya:")
    if not draf_dari_teks(pesan, teks):
        petunjuk(pesan)


MANUAL = "Ketik saja nominalnya, misalnya *87500 indomaret*."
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
        return balas(pesan, "Baca struk sedang nonaktif. " + MANUAL)
    url = (pesan.get("media") or {}).get("url")
    if not url:
        return balas(pesan, "Fotonya belum sampai ke Gufinn. Kirim ulang sebagai foto biasa ya 📷")
    try:
        data = wa.download_media(url)
    except ValueError:
        return balas(pesan, "Fotonya terlalu besar (maks 5 MB). Kirim sebagai foto biasa ya 📷")
    except wa.WahaError as e:
        log.warning("foto %s tidak bisa diambil: %s", pesan["id"], e)
        return balas(pesan, "Fotonya tidak bisa kuambil. Kirim ulang ya 📷")
    try:
        lines = baca_struk(data)
    except ocr.Busy:
        return balas(pesan, "Sedang membaca struk lain. Kirim ulang fotonya sebentar lagi ya ⏳")
    except TimeoutError:
        return balas(pesan, "Struknya kelamaan dibaca (lebih dari 30 detik). Coba foto yang lebih kecil dan jelas. " + MANUAL)
    except ValueError:
        return balas(pesan, "Itu bukan gambar yang bisa kubaca. Kirim sebagai foto biasa ya 📷")
    except RuntimeError as e:
        log.warning("OCR foto %s gagal: %s", pesan["id"], type(e).__name__)
        return balas(pesan, "Maaf, struknya kurang jelas 🙏 Foto tegak lurus dengan cahaya terang, atau " + MANUAL[0].lower() + MANUAL[1:])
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
        tambahan.append("Total belum terbaca dari struk.")
    elif r["confidence"] == "low" and r["jumlah"]:
        tambahan.append("Totalnya kurang yakin, cek lagi ya.")
    fields = {"jenis": r["jenis"], "jumlah": jumlah, "kategori": k, "subkategori": s, "catatan": catatan[:80],
              "tanggal": r["tanggal"], "dompet": dompet,
              "waktu": r["waktu"] or (t.strftime("%H:%M") if r["tanggal"] == t.date().isoformat() else "")}
    buat_draf(pesan, fields, "struk", pesan.get("teks") or "", ["Dari foto struk 🧾"] + tambahan)


def ubah_suara(data):
    end = time.monotonic() + OCR_WAIT
    while True:
        try:
            return stt.run(data)
        except stt.Busy:
            if time.monotonic() > end:
                raise
            time.sleep(1)


def on_voice(pesan):
    """Pesan suara → teks di server → diperlakukan seperti teks dengan sumber suara. Audio tidak disimpan."""
    ketik = "Ketik saja, misalnya *kopi 20rb gopay*."
    if not config.WA_STT:
        return balas(pesan, "Pesan suara sedang tidak dibaca. " + ketik)
    if pesan.get("detik", 0) > stt.MAX_SECONDS:
        return balas(pesan, "Pesan suaranya lebih dari 2 menit. Kirim yang lebih singkat, atau " + ketik[0].lower() + ketik[1:])
    url = (pesan.get("media") or {}).get("url")
    if not url:
        return balas(pesan, "Pesan suaranya belum sampai ke Gufinn. Kirim ulang ya 🎙")
    try:
        data = wa.download_media(url)
    except ValueError:
        return balas(pesan, "Pesan suaranya terlalu besar. " + ketik)
    except wa.WahaError as e:
        log.warning("suara %s tidak bisa diambil: %s", pesan["id"], e)
        return balas(pesan, "Pesan suaranya tidak bisa kuambil. Kirim ulang ya 🎙")
    try:
        hasil = ubah_suara(data)
    except stt.Busy:
        return balas(pesan, "Sedang mendengarkan pesan suara lain. Kirim ulang sebentar lagi ya ⏳")
    except TimeoutError:
        return balas(pesan, "Pesan suaranya kelamaan diproses. " + ketik)
    except ValueError as e:
        return balas(pesan, ("Pesan suaranya lebih dari 2 menit. " if "2 menit" in str(e) else "Suaranya tidak bisa kubaca. ") + ketik)
    except RuntimeError as e:
        log.warning("transkripsi %s gagal: %s", pesan["id"], type(e).__name__)
        return balas(pesan, "Suaranya belum bisa kubaca. " + ketik)
    finally:
        del data
    teks = " ".join((hasil.get("teks") or "").split())
    log.info("pesan suara %s ditranskripsi (%s detik audio)", pesan["id"], hasil.get("detik"))
    if not teks:
        return balas(pesan, "Suaranya tidak terdengar jelas 🙉 Coba ulangi di tempat yang lebih tenang, atau " + ketik[0].lower() + ketik[1:])
    dengar = f"🎙 Aku dengar: \"{teks[:200]}\""
    return partial(_draf_suara, pesan, teks, dengar)


def _draf_suara(pesan, teks, dengar):
    if not draf_dari_teks(pesan, stt.angka_dari_kata(teks), "suara", [dengar], bukti=teks):
        balas(pesan, dengar + "\nTapi belum ada nominalnya. Ulangi dengan nominal, misalnya \"kopi dua puluh ribu pakai gopay\".")


def handle(pesan):
    if pesan["jenis"] == "teks":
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
    "link": cmd_link, "bantuan": cmd_bantuan,
}
wa.handler = handle
