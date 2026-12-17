"""Semua teks chat WhatsApp Gufinn, langsung dalam format WhatsApp. Modul ini hanya menyusun teks, tidak mengirim
dan tidak mengubah data.

Aturan teks: satu informasi per baris, sasaran paling banyak 34 karakter terlihat, perintah ditulis *tebal*.
"""
import calendar
import itertools
import re
import statistics
from datetime import date, timedelta

from . import db, parse, proyeksi, report, stt

BULAN = report.BULAN
BULAN_FULL = report.BULAN_FULL
HARI = report.HARI
rp = report.rp


# ---------- fungsi bantu ----------

def bersih(s):
    """Catatan dari pengguna atau struk: tanda pisah panjang dijadikan tanda hubung biasa."""
    return str(s or "").replace("—", "-").replace("–", "-")


potong = parse.potong


def kutipan(transkrip):
    """Potongan transkrip di sekitar angka pertama, supaya angka yang terdengar bisa dicek tanpa membaca semuanya."""
    s = " ".join(transkrip.split())
    if len(s) <= 70:
        return s
    kata = s.split(" ")

    def angka(w):
        return w.strip(".,!?").lower() in stt.KATA or any(c.isdigit() for c in w)

    mulai = next((i for i, w in enumerate(kata) if angka(w)), None)
    if mulai is None:
        return potong(s, 70)
    akhir = mulai
    while akhir + 1 < len(kata) and angka(kata[akhir + 1]):
        akhir += 1
    a, b = max(0, mulai - 4), akhir + 4
    isi = " ".join(kata[a:b]).rstrip(" ,.;:")
    return ("…" if a else "") + isi + ("…" if b < len(kata) else "")


def hari_tanggal(d, hari_ini):
    return f"{HARI[d.weekday()]}, {d.day} {BULAN[d.month - 1]}" + (f" {d.year}" if d.year != hari_ini.year else "")


def kapan(tanggal, waktu, hari_ini):
    """"hari ini 10.23", "kemarin 19.00", "Sab, 6 Sep 19.42"."""
    jam = (waktu or "").replace(":", ".")
    try:
        d = date.fromisoformat(tanggal)
    except ValueError:
        return jam
    sebut = ("hari ini" if d == hari_ini else "kemarin" if d == hari_ini - timedelta(1)
             else hari_tanggal(d, hari_ini))
    return f"{sebut} {jam}" if jam else sebut


def ikon(kategori):
    i = report.ikon(kategori)
    return "🏷" if i == "•" else i


def nama_leaf(kategori, sub):
    return kategori if sub == "Umum" else sub


def label_kategori(kategori, sub):
    return f"{ikon(kategori)} {kategori}" + ("" if sub == "Umum" else f" › {sub}")


def label_kategori_pendek(kategori, sub):
    return f"{ikon(kategori)} {nama_leaf(kategori, sub)}"


def _nominal(d):
    return rp(d["jumlah"]) if d["jumlah"] else "Tanpa nominal"


def _nama(d):
    return potong(bersih(d["catatan"] or nama_leaf(d["kategori"], d["subkategori"])), 40)


def _item(d):
    return " · ".join(x for x in (_nominal(d), _nama(d)) if x)


def rentang_lalu(frm, to, satuan="bulan", penuh=False):
    """Periode sebelumnya yang sama panjang. Bulan: tanggal 1 sampai tanggal yang sama bulan lalu (dijepit ke akhir
    bulan); penuh=True berarti seluruh bulan lalu."""
    if satuan == "minggu":
        return frm - timedelta(7), to - timedelta(7)
    if satuan == "tahun":
        return date(frm.year - 1, 1, 1), date(frm.year - 1, 12, 31)
    akhir = frm - timedelta(1)
    sampai = akhir if penuh else akhir.replace(day=min(to.day, akhir.day))
    return akhir.replace(day=1), sampai


def banding(frm, to, satuan="bulan", penuh=False):
    """Total keluar periode sebelumnya yang sama panjang."""
    a, b = rentang_lalu(frm, to, satuan, penuh)
    return report.sums(a.isoformat(), b.isoformat())[1]


def kalimat_periode_lalu(keluar, frm, to, nama, satuan="bulan", penuh=False):
    a, b = rentang_lalu(frm, to, satuan, penuh)
    return kalimat_banding(keluar, report.sums(a.isoformat(), b.isoformat())[1], nama, a, b)


BANDING_MIN_HARI = 14
BANDING_RASIO = 3


def boleh_banding(frm, to):
    """Periode pembanding frm..to layak dipakai: tercatat sejak awalnya dan pengguna sudah punya minimal
    BANDING_MIN_HARI hari data sampai akhir periode itu."""
    pertama = db.tanggal_pertama(to.isoformat())
    return bool(pertama) and pertama <= frm.isoformat() and (to - date.fromisoformat(pertama)).days + 1 >= BANDING_MIN_HARI


def kalimat_banding(keluar, lalu, nama, frm=None, to=None):
    """"" kalau tidak ada pembanding, pembandingnya belum layak (frm..to), atau selisihnya tidak wajar (lebih dari
    BANDING_RASIO kali lipat, biasanya karena belanja besar sekali): persentasenya menyesatkan."""
    if not lalu or not keluar or (frm and not boleh_banding(frm, to)):
        return ""
    if not 1 / BANDING_RASIO <= keluar / lalu <= BANDING_RASIO:
        return ""
    pct = round((keluar - lalu) * 100 / lalu)
    if abs(pct) < 5:
        return f"hampir sama dengan {nama}"
    return f"{abs(pct)}% lebih {'boros' if pct > 0 else 'hemat'} dari {nama}"


def banding_bulan(hari, keluar):
    """Kalimat perbandingan bulan berjalan (tanggal 1 sampai `hari`) dengan rentang sama bulan lalu."""
    frm = hari.replace(day=1)
    a, b = rentang_lalu(frm, hari)
    nama = (f"1 {BULAN[a.month - 1]}" if b.day == 1 else f"1-{b.day} {BULAN[a.month - 1]}")
    return kalimat_periode_lalu(keluar, frm, hari, nama)


HARI_INI_SAMPAI_JAM = 12


def anggaran(hari, jam=None):
    """→ (anggaran, terpakai, sisa, hari_tersisa), atau None kalau anggaran belum diatur. Hari ini ikut dihitung
    sebagai hari tersisa hanya kalau masih pagi (jam < HARI_INI_SAMPAI_JAM); laporan malam dan terjadwal (jam None)
    menghitung mulai besok, jadi tanggal terakhir bulan malam hari bernilai 0."""
    total = report.budget_bulanan()
    if not total:
        return None
    terpakai = report.sums(hari.replace(day=1).isoformat(), hari.isoformat())[1]
    sisa_hari = calendar.monthrange(hari.year, hari.month)[1] - hari.day
    if jam is not None and jam < HARI_INI_SAMPAI_JAM:
        sisa_hari += 1
    return total, terpakai, total - terpakai, sisa_hari


def _baris_anggaran(hari, label):
    a = anggaran(hari)
    if a is None:
        return []
    return [f"🎯 {label} {rp(a[2])}" if a[2] >= 0 else f"🎯 Anggaran lewat {rp(-a[2])}"]


def _bulan_dari(d, hari_ini):
    """→ (awal, akhir) bulan tanggal d; bulan berjalan berhenti di hari ini."""
    awal = d.replace(day=1)
    if (d.year, d.month) == (hari_ini.year, hari_ini.month):
        return awal, max(d, hari_ini)
    return awal, d.replace(day=calendar.monthrange(d.year, d.month)[1])


def nama_bulan(d, hari_ini):
    return BULAN_FULL[d.month - 1] + (f" {d.year}" if d.year != hari_ini.year else "")


def _total_bulan(jenis, d, hari_ini):
    awal, akhir = _bulan_dari(d, hari_ini)
    masuk, keluar = report.sums(awal.isoformat(), akhir.isoformat())[:2]
    return masuk if jenis == "masuk" else keluar


# ---------- peringatan nominal ----------

# "3088 ribu" atau "3.088 ribu": dua angka yang terdengar jadi satu
GABUNGAN = re.compile(r"\b\d{4,}\s*(?:ribu|rb|juta|jt)\b|\b\d{1,3}(?:[.,]\d{3})+\s*(?:ribu|rb)\b", re.I)


def _angka(n):
    return f"{n:,}".replace(",", ".")


def _untuk_ubah(n):
    """Bentuk pendek untuk perintah *ubah*, hanya kalau terbaca kembali sama persis."""
    pendek = report.short(n)
    baca = parse.parse_amount(pendek)
    return pendek if baca and baca["jumlah"] == n else _angka(n)


def peringatan_nominal(d, hari_ini, teks_angka="", transkrip=None):
    """Baris peringatan untuk nominal yang patut dicek. Hanya teks; tidak menghalangi *ok*."""
    n = d["jumlah"]
    if not n:
        return []
    lines, saran = [], ""
    suara = d["sumber"] == "suara"
    angka = parse.semua_angka(teks_angka or "", pecahan=suara)
    if len(angka) > 1:
        sebut = [_angka(v) for v in angka[:3]]
        lines.append(f"⚠️ Ada {len(angka)} angka: {', '.join(sebut[:-1])} dan {sebut[-1]}. Kupakai *{rp(n)}*.")
        lain = next((v for v in angka if v >= 1000 and v != n), None)
        if lain:
            saran = f"Kalau salah, balas *ubah {_untuk_ubah(lain)}*. Yang satu lagi kirim sebagai catatan baru."
    riwayat = db.jumlah_sejenis(d["jenis"], d["kategori"], d["subkategori"], (hari_ini - timedelta(90)).isoformat(),
                                hari_ini.isoformat()) if d["kategori"] else []
    median = statistics.median(riwayat) if len(riwayat) >= 3 else None
    biasa = (round(median / 1000) * 1000 or int(median)) if median else None
    gabungan = suara and bool(GABUNGAN.search(stt.kata(transkrip or "")))  # ejaan "rebu" ikut terbaca
    janggal = False
    if median:
        # nominal jauh di bawah kebiasaan hanya dicurigai dari suara ("tiga ribu delapan puluh delapan")
        if n >= 10 * median or (suara and n * 10 <= median) or gabungan:
            janggal = True
            lines.append(f"⚠️ *{rp(n)}* untuk {nama_leaf(d['kategori'], d['subkategori'])}? Biasanya sekitar {rp(biasa)}.")
    elif suara and (n >= 1_000_000 or gabungan):
        lines.append("⚠️ Nominal dari suara cukup besar. Cek lagi sebelum *ok*.")
    if lines:
        # median hanya jadi saran kalau nominalnya memang janggal dibanding kebiasaan
        lines.append(saran or (f"Kalau salah, balas *ubah {_untuk_ubah(biasa)}*." if janggal and biasa
                               else "Kalau salah, balas *ubah* dan nominalnya."))
    return lines


# ---------- kartu draf ----------

JUDUL = {"teks": "📝 *Draf baru*", "struk": "🧾 *Draf dari struk*", "suara": "🎙 *Draf dari pesan suara*"}


def judul_ganti(apa):
    return f"✏️ *{apa} diganti*"


def peringatan_tanggal(tanggal, hari_ini):
    """Untuk struk: tanggal selain hari ini harus kelihatan sebelum disimpan."""
    try:
        d = date.fromisoformat(tanggal)
    except ValueError:
        return []
    selisih = (hari_ini - d).days
    if not selisih:
        return []
    if selisih == 1:
        sebut = "kemarin"
    elif selisih <= 30:
        sebut = hari_tanggal(d, hari_ini)
    else:
        sebut = f"{d.day} {BULAN[d.month - 1]}" + (f" {d.year}" if d.year != hari_ini.year else "") + f", {selisih} hari lalu"
    return [f"⚠️ Tanggal struk {sebut}.",
            "Dicatat di tanggal itu, bukan hari ini. Kalau salah, ubah tanggalnya di web."]


def kartu(d, hari_ini, *, judul="", baru="", peringatan=(), dengar="", jumlah_draf=1):
    """baru = baris yang baru diubah: "nominal" | "jenis" | "kategori" | "dompet" | "catatan"."""
    def tanda(*nama):
        return " (baru)" if baru in nama else ""

    nominal = f"*{rp(d['jumlah'])}* {d['jenis']}" if d["jumlah"] else "*Nominal belum ada*"
    lines = [judul or JUDUL.get(d["sumber"], JUDUL["teks"]), nominal + tanda("nominal", "jenis"), *peringatan]
    if dengar:
        lines.append(f"🎧 _\"{bersih(dengar)}\"_")
    lines.append(label_kategori(d["kategori"], d["subkategori"]) + tanda("kategori") if d["kategori"]
                 else "🏷 Kategori belum ketemu")
    if d["catatan"]:
        lines.append(f"🗒 {bersih(d['catatan'])}{tanda('catatan')}")
    jam = "🕙" if d["tanggal"] == hari_ini.isoformat() else "📅"
    lines.append(f"💳 {d['dompet'] or '_belum dipilih_'}{tanda('dompet')} · {jam} {kapan(d['tanggal'], d['waktu'], hari_ini)}")
    if d["sumber"] == "struk":
        lines += peringatan_tanggal(d["tanggal"], hari_ini)
    lines.append("")
    if not d["jumlah"]:
        lines.append("Balas nominalnya, misalnya *ubah 38rb*.")
    elif not d["kategori"]:
        lines += ["Balas *kategori* untuk memilih, lalu *ok*.", "*batal* untuk buang."]
    else:
        lines += ["*ok* simpan · *batal* buang", "✏️ *ubah 40rb* · *kategori* · *dompet bca*"]
    if jumlah_draf > 1:
        lines.append(f"📥 Ada {jumlah_draf} draf menunggu. Balas *draf*.")
    return "\n".join(lines)


def dibaca_ribuan(angka, jumlah):
    return f"ℹ️ \"{angka}\" kubaca {rp(jumlah)}."


# ---------- hasil belajar ----------

TULIS_CATATAN = "Tulis catatannya,\nmisalnya *catatan bensin motor*."
LUPAKAN_APA = "Tulis katanya,\nmisalnya *lupakan bensin*."


def _jangan_diingat(kata):
    return f"Jangan diingat? *lupakan {kata}*"


def kata_dipelajari(hasil):
    """Hasil belajar.tawaran_kata atau belajar.belajar_struk sesudah perintah catatan."""
    if not hasil:
        return []
    aksi, salah, benar = hasil
    if aksi == "lupa":
        return [f"ℹ️ Kulupakan: {salah} → {benar}."]
    if aksi == "tawar":
        return [f"ℹ️ Balas *ingat* supaya \"{salah}\"", f"di pesan suara dibaca \"{benar}\"."]
    return ["ℹ️ Kuingat untuk struk:", f"{salah} → {benar}", _jangan_diingat(benar.lower())]


TIDAK_ADA_TAWARAN = "Belum ada yang perlu diingat.\nTawarannya muncul sesudah *catatan*\ndi draf pesan suara."


def diingat(salah, benar):
    return "\n".join([f"ℹ️ Kuingat: {salah} → {benar}", "Dipakai untuk pesan suara.", _jangan_diingat(benar)])


def dari_kebiasaan(diganti=(), bidang=(), kunci="", struk=None):
    """Catatan singkat di kartu draf yang memakai hasil belajar; cara melupakannya disebut sekali per kata."""
    lines, lupakan = [], []
    if diganti:
        lines = ["ℹ️ Kata dari kebiasaanmu:", *(f"{salah} → {benar}" for salah, benar in diganti[:3])]
        lupakan.append(diganti[0][1])
    if struk:
        lines += ["ℹ️ Catatan dari kebiasaanmu.", f"Di struk: {struk[0]}"]
        lupakan.append(struk[1].lower())
    if bidang:
        lines += [f"ℹ️ {b.capitalize()} dari kebiasaanmu." for b in bidang]
        lupakan.append(kunci)
    return lines + [_jangan_diingat(k) for k in dict.fromkeys(lupakan)]


def dilupakan(arg, koreksi, kunci):
    if not koreksi and not kunci:
        return f"Tidak ada yang kuingat soal\n\"{potong(bersih(arg), 30)}\"."
    return "\n".join(["🧹 *Sudah kulupakan*", *(f"{salah} → {benar}" for salah, benar in koreksi[:5]),
                      *(f"Kebiasaan \"{potong(k, 24)}\"" for k in kunci[:5])])


# ---------- tersimpan, buang, daftar draf ----------

SALAH_HAPUS = "Salah? Balas *hapus*."


def _tersimpan_tanggal_lain(tx, d, hari_ini):
    """Total hari ini tidak berubah, jadi yang ditampilkan total bulan tanggal catatan itu."""
    rincian = [f"💳 {tx['dompet']}"] if tx["dompet"] else []
    if tx["catatan"]:
        rincian.append(f"🗒 {potong(bersih(tx['catatan']), 30)}")
    lines = [f"✅ *Tersimpan di {hari_tanggal(d, hari_ini)}*",
             f"{rp(tx['jumlah'])} {tx['jenis']} · {label_kategori_pendek(tx['kategori'], tx['subkategori'])}"]
    if rincian:
        lines.append(" · ".join(rincian))
    lines += ["", f"{nama_bulan(d, hari_ini)} {tx['jenis']} jadi *{rp(_total_bulan(tx['jenis'], d, hari_ini))}*",
              "Bukan hari ini, jadi total hari ini tidak berubah.", "", SALAH_HAPUS]
    return "\n".join(lines)


def tersimpan(tx, hari_ini):
    d = date.fromisoformat(tx["tanggal"])
    if d != hari_ini:
        return _tersimpan_tanggal_lain(tx, d, hari_ini)
    bulan = BULAN_FULL[hari_ini.month - 1]
    dompet = [f"💳 {tx['dompet']}"] if tx["dompet"] else []
    lines = ["✅ *Tersimpan*",
             f"{rp(tx['jumlah'])} {tx['jenis']} · {label_kategori_pendek(tx['kategori'], tx['subkategori'])}",
             " · ".join(dompet + [f"🕙 {kapan(d.isoformat(), tx['waktu'], hari_ini)}"]), ""]
    awal = hari_ini.replace(day=1)
    masuk_bulan, keluar_bulan = report.sums(awal.isoformat(), hari_ini.isoformat())[:2]
    if tx["jenis"] == "masuk":
        label, r = _sisa_bersama(hari_ini)
        lines += [f"{bulan} masuk *{rp(masuk_bulan)}*", f"{bulan} keluar {rp(keluar_bulan)}", f"{label} {rp(r['sisa'])}"]
    else:
        hari = report.sums(hari_ini.isoformat(), hari_ini.isoformat())[1]
        lines += [f"Hari ini keluar *{rp(hari)}*", f"{bulan} keluar *{rp(keluar_bulan)}*"]
        banding_ = banding_bulan(hari_ini, keluar_bulan)
        if banding_:
            lines.append(banding_[0].upper() + banding_[1:])
        lines += _baris_anggaran(hari_ini, "Sisa anggaran")
        if tx["dompet"]:
            total = next((w["total"] for w in db.keluar_per_dompet(awal.isoformat(), hari_ini.isoformat())
                          if w["dompet"] == tx["dompet"]), 0)
            lines.append(f"💳 {tx['dompet']} {bulan} keluar {rp(total)}")
    return "\n".join(lines + ["", SALAH_HAPUS])


def _paling_banyak(baris, n=5):
    return baris[:n] + ([f"…dan {len(baris) - n} lagi"] if len(baris) > n else [])


def simpan_semua(saved, sisa, hari_ini):
    """saved = transaksi yang baru disimpan, sisa = draf yang belum lengkap."""
    lines = []
    if saved:
        lines.append(f"✅ *{len(saved)} draf tersimpan*")
        lines += _paling_banyak([f"• {rp(t['jumlah'])}{' masuk' if t['jenis'] == 'masuk' else ''} · {_nama(t)}"
                                 for t in saved])
        if len(saved) > 1:
            for jenis in ("keluar", "masuk"):
                total = sum(t["jumlah"] for t in saved if t["jenis"] == jenis)
                if total:
                    lines.append(f"Total {jenis} {rp(total)}")
        hari = report.sums(hari_ini.isoformat(), hari_ini.isoformat())[1]
        lines += ["", f"Hari ini keluar *{rp(hari)}*",
                  f"{BULAN_FULL[hari_ini.month - 1]} keluar *{rp(_total_bulan('keluar', hari_ini, hari_ini))}*"]
    else:
        lines.append("Belum ada draf yang lengkap untuk disimpan.")
    if sisa:
        lines += ["", f"⏳ {len(sisa)} draf belum lengkap:"]
        lines += _paling_banyak([f"• {_nominal(d)} · {potong(bersih(d['catatan']), 30) or 'tanpa catatan'} "
                                 f"({'kategori?' if d['jumlah'] else 'nominal?'})" for d in sisa])
        lines.append("Balas kartunya, lalu *kategori*." if any(d["jumlah"] for d in sisa)
                     else "Balas kartunya, lalu *ubah 38rb*.")
    return "\n".join(lines)


def draf_dibuang(d, sisa):
    return "\n".join(["🗑 *Draf dibuang*", _item(d)]
                     + ([f"📥 Masih ada {sisa} draf. Balas *draf*."] if sisa else []))


def daftar_draf(drafts, siap, hari_ini):
    """drafts terbaru dulu; siap = id draf yang lengkap."""
    lines = [f"📥 *{len(drafts)} draf menunggu*", ""]
    for d in drafts[:10]:
        status = ("siap disimpan" if d["id"] in siap else
                  "⚠️ belum ada nominal" if not d["jumlah"] else "⚠️ belum ada kategori")
        nominal = f"*{rp(d['jumlah'])}*" if d["jumlah"] else "*Tanpa nominal*"
        lines += [" · ".join(x for x in (f"• {nominal}", _nama(d)) if x),
                  f"  {kapan(d['tanggal'], d['waktu'], hari_ini)} · {status}"]
    if len(drafts) > 10:
        lines.append(f"…dan {len(drafts) - 10} lagi, lihat di web.")
    lines += ["", "*ok* simpan yang paling atas."]
    if siap:
        lines.append(f"*ok semua* simpan yang siap ({len(siap)}).")
    lines.append("Untuk draf lain, balas kartunya.")
    return "\n".join(lines)


# ---------- hapus dan urungkan ----------

def _item_tx(tx, hari_ini):
    return f"{_item(tx)} · {kapan(tx['tanggal'], tx['waktu'], hari_ini)}"


def _total_sesudah(tx, hari_ini):
    d = date.fromisoformat(tx["tanggal"])
    peringatan = [] if d == hari_ini else [f"⚠️ Ini catatan {hari_tanggal(d, hari_ini)}."]
    return "\n".join(peringatan + [f"{nama_bulan(d, hari_ini)} {tx['jenis']} jadi "
                                   f"{rp(_total_bulan(tx['jenis'], d, hari_ini))}"])


def dipindah_ke_sampah(tx, hari_ini):
    return "\n".join(["🗑 *Dipindah ke Sampah*", _item_tx(tx, hari_ini), _total_sesudah(tx, hari_ini),
                      "Bisa dikembalikan 30 hari. Balas *urungkan*."])


def dikembalikan(tx, hari_ini):
    return "\n".join(["↩️ *Dikembalikan*", _item_tx(tx, hari_ini), _total_sesudah(tx, hari_ini)])


def hapus_pilih(draf, tx):
    lines = ["Mau hapus yang mana?", f"• Draf {_item(draf)}, balas *batal*"]
    if tx:
        lines.append(f"• Catatan tersimpan {_item(tx)}, balas *hapus terakhir*")
    return "\n".join(lines)


TIDAK_ADA_HAPUS = "Belum ada catatan dari WhatsApp yang bisa dipindah ke Sampah."
SAMPAH_KOSONG = "Sampah kosong untuk catatan dari WhatsApp."


# ---------- kategori dan dompet ----------

LEBAR_DAFTAR = 36
PILIH_KATEGORI = "🏷 *Pilih kategori*, balas nomornya"
PILIH_KATEGORI_DULU = "🏷 *Pilih kategori dulu*, balas nomornya"
BEBERAPA_COCOK = "🏷 *Ada beberapa yang cocok*, balas nomornya"
BELUM_ADA_KATEGORI = "🏷 *Kategori itu belum ada.* Pilih nomornya"


def daftar_kategori(leaves, judul):
    """Satu baris per kategori; nomor mengikuti urutan leaves supaya pilihan nomor tetap cocok."""
    induk = {}
    for c in leaves:
        induk.setdefault(c["subkategori"], set()).add(c["kategori"])
    lines, sendiri = [judul], 0  # sendiri = jumlah kategori "Umum" di baris terakhir
    for kategori, grup in itertools.groupby(enumerate(leaves, 1), key=lambda x: x[1]["kategori"]):
        grup, lambang = list(grup), ikon(kategori)
        if len(grup) == 1 and grup[0][1]["subkategori"] == "Umum":
            isi = f"{lambang} {grup[0][0]} {kategori}"
            if sendiri == 1 and len(f"{lines[-1]} · {isi}") <= LEBAR_DAFTAR:
                lines[-1] += f" · {isi}"
                sendiri = 2
            else:
                lines.append(isi)
                sendiri = 1
            continue
        sendiri, baris = 0, ""
        for n, c in grup:
            sub = c["subkategori"]
            nama = nama_leaf(kategori, sub)
            if sub != "Umum" and len(induk[sub]) > 1:
                nama = f"{sub} ({kategori})"
            if baris and len(f"{baris} · {n} {nama}") <= LEBAR_DAFTAR:
                baris += f" · {n} {nama}"
                continue
            if baris:
                lines.append(baris)
            baris = f"{lambang} {n} {nama}"
        lines.append(baris)
    contoh = "gaji" if leaves and leaves[0]["jenis"] == "masuk" else "parkir"
    return "\n".join(lines + [f"Atau ketik namanya, misalnya *{contoh}*."])


TULIS_DOMPET = "Tulis nama dompetnya, misalnya *dompet bca*."


def dompet_tak_dikenal(nama, dipakai, lainnya):
    lines = [f"💳 Dompet \"{potong(bersih(nama), 30)}\" belum kukenal."]
    if dipakai:
        lines.append(f"Yang pernah dipakai: {', '.join(dipakai[:6])}.")
    lines += [f"Lainnya: {', '.join(lainnya[:6])}.", "Contoh: *dompet gopay*. Kosongkan: *dompet kosong*."]
    return "\n".join(lines)


# ---------- bantuan dan galat ----------

BANTUAN = """📒 *Cara pakai Gufinn*
Kirim teks, foto struk, atau pesan suara. Contoh: *kopi 38rb gopay*

*Untuk draf*
*ok* simpan
*batal* buang
*ubah 40rb* ganti nominal
*kategori* pilih kategori
*dompet bca* ganti dompet
*catatan bensin motor* ganti catatan
*ingat* setujui tawaran kata suara
*masuk* / *keluar* balik jenis
Balas kartu draf tertentu untuk mengubah draf itu saja.

*Tanya Gufinn*
Tanya langsung, misalnya:
*apa yang paling boros bulan ini?*
*bandingkan minggu ini dan lalu*
*chat baru* hapus konteks AI

*Lainnya*
*draf* lihat draf yang menunggu
*ok semua* simpan semua yang siap
*hapus terakhir* catatan terakhir ke Sampah
*urungkan* kembalikan dari Sampah
*lupakan bensin* hapus yang kuingat
*laporan* · *minggu ini* · *bulan ini*
*stiker off* / *stiker on* matikan atau nyalakan stiker
*masuk web* tautan masuk ke web"""
BANTUAN_PEMILIK = """

*Orang*
*undang 0812 3456 7890 Budi*
*orang* lihat daftar
*nonaktifkan 0812...* cabut akses
*aktifkan 0812...* buka lagi"""
PETUNJUK = """Aku belum menemukan nominalnya 🙈
Contoh: *kopi 38rb gopay*
atau kirim foto struk.
Ketik *menu* untuk semua perintah."""
AI_GAGAL = """Aku lagi kesulitan menjawab lewat AI.
Coba beberapa saat lagi ya.
Untuk mencatat, kirim *kopi 38rb gopay*."""
AI_CHAT_BARU = "Konteks AI sudah dihapus. Kita mulai percakapan baru."
STIKER_MATI = "Stiker dimatikan. Balas *stiker on* kalau mau stiker lagi."
STIKER_NYALA = "Stiker dinyalakan lagi. Balas *stiker off* untuk mematikannya."

ANGKA_SAJA = """Angka saja belum cukup.
Kirim seperti *kopi 25rb*, atau balas *kategori* dulu kalau mau memilih kategori."""
TIDAK_ADA_DRAF = "👌 Tidak ada draf yang menunggu. Kirim catatan dulu, misalnya *kopi 38rb gopay*."
DRAF_KOSONG = "👌 Tidak ada draf yang menunggu."
DRAF_KUTIPAN_HILANG = "Draf itu sudah disimpan atau dibuang. Balas *draf* untuk melihat sisanya."
DRAF_HILANG_WEB = "Draf itu sudah disimpan atau dibuang di web."
DRAF_HILANG = "Draf itu sudah tidak ada (mungkin sudah disimpan atau dibuang)."
NOMINAL_BELUM = "Nominalnya belum ada. Balas *ubah 38rb*, lalu *ok*."
TULIS_NOMINAL = "Tulis nominalnya, misalnya *ubah 40rb* atau *ubah 125000*."
DAFTAR_KEDALUWARSA = "Daftar kategori sudah kedaluwarsa. Balas *kategori* lagi."
KATEGORI_BERUBAH = "Kategori itu sudah berubah. Balas *kategori* untuk melihat lagi."
AKSES_WEB_MATI = "Akses web belum disiapkan, jadi tautan masuk belum bisa dikirim."


def salah_ketik(jumlah):
    return f"Nominal {rp(jumlah)} kelihatannya salah ketik 🤔 Kirim ulang, misalnya *kopi 25rb*."


def pilih_nomor(n):
    return f"Pilih nomor 1 sampai {n}."


# struk
_KETIK_STRUK = "ketik saja, misalnya *indomaret 87500*."
STRUK_MATI = "Baca struk sedang mati. Ketik saja, misalnya *indomaret 87500*."
FOTO_BELUM_SAMPAI = "Fotonya belum sampai ke Gufinn. Kirim ulang sebagai foto biasa ya 📷"
FOTO_BESAR = "Fotonya terlalu besar (maks 5 MB). Kirim sebagai foto biasa ya 📷"
FOTO_GAGAL = "Fotonya tidak bisa kuambil. Kirim ulang ya 📷"
STRUK_SIBUK = "Sedang membaca struk lain. Kirim ulang fotonya sebentar lagi ya ⏳"
STRUK_LAMA = "Struknya kelamaan dibaca ⏳ Coba foto lebih dekat dan terang, atau " + _KETIK_STRUK
BUKAN_GAMBAR = "Itu bukan gambar yang bisa kubaca. Kirim sebagai foto biasa ya 📷"
STRUK_KABUR = "Struknya kurang jelas 🙏 Foto tegak lurus di tempat terang, atau " + _KETIK_STRUK
STRUK_TANPA_TOTAL = "⚠️ Total tidak terbaca dari struk."
STRUK_KURANG_YAKIN = "⚠️ Totalnya kurang yakin. Cocokkan dengan struk."

# suara
_KETIK_SUARA = "etik saja, misalnya *kopi 20rb gopay*."
SUARA_MATI = "Pesan suara sedang tidak dibaca. K" + _KETIK_SUARA
SUARA_PANJANG = "Pesan suaranya lebih dari 2 menit. Kirim yang lebih singkat, atau k" + _KETIK_SUARA
SUARA_BELUM_SAMPAI = "Pesan suaranya belum sampai ke Gufinn. Kirim ulang ya 🎙"
SUARA_BESAR = "Pesan suaranya terlalu besar. K" + _KETIK_SUARA
SUARA_GAGAL_AMBIL = "Pesan suaranya tidak bisa kuambil. Kirim ulang ya 🎙"
SUARA_SIBUK = "Sedang mendengarkan pesan suara lain. Kirim ulang sebentar lagi ya ⏳"
SUARA_LAMA = "Pesan suaranya kelamaan diproses. K" + _KETIK_SUARA
SUARA_LEBIH_2_MENIT = "Pesan suaranya lebih dari 2 menit. K" + _KETIK_SUARA
SUARA_RUSAK = "Suaranya tidak bisa kubaca. K" + _KETIK_SUARA
SUARA_BELUM_TERBACA = "Suaranya belum bisa kubaca. K" + _KETIK_SUARA
SUARA_HENING = "Suaranya tidak terdengar jelas 🙉 Coba ulangi di tempat yang lebih tenang, atau k" + _KETIK_SUARA


def suara_tanpa_nominal(dengar):
    return "\n".join([f"🎧 _\"{bersih(dengar)}\"_", "Aku belum menangkap nominalnya.",
                      "Ulangi dengan nominal, misalnya \"kopi dua puluh ribu pakai gopay\"."])


# ---------- orang ----------

KHUSUS_PEMILIK = "Perintah itu khusus pemilik Gufinn."


def sambutan(nama):
    return "\n".join([f"👋 *Halo {bersih(nama)}, selamat datang di Gufinn*",
                      "Aku bantu mencatat keuanganmu.", "Catatanmu hanya terlihat olehmu.", "",
                      "Coba kirim: *kopi 25rb gopay*", "Bisa juga foto struk atau pesan suara.", "",
                      "*menu* semua perintah", "*masuk web* buka di web"])


def orang_diundang(nama, nomor, sambutan_terkirim):
    lines = [f"✅ *{bersih(nama)} diundang*", nomor]
    lines.append("Sambutan sudah dikirim." if sambutan_terkirim
                 else "⚠️ Sambutan belum terkirim. Minta dia mengirim *menu* ke Gufinn.")
    return "\n".join(lines + ["Catatannya terpisah dari catatanmu."])


def orang_diubah(nama, nomor, aktif):
    if aktif:
        return "\n".join([f"✅ *{bersih(nama)} aktif lagi*", nomor, "Catatan lamanya masih ada."])
    return "\n".join([f"⏸ *{bersih(nama)} dinonaktifkan*", nomor, "Pesannya tidak dibalas lagi.",
                      "Catatannya tetap disimpan."])


def daftar_orang(orang):
    anggota = [o for o in orang if o["peran"] == "anggota"]
    lines = [f"👥 *{len(orang)} orang di Gufinn*"]
    for o in orang:
        status = "pemilik" if o["peran"] == "pemilik" else "aktif" if o["aktif"] else "nonaktif"
        lines.append(f"• {potong(bersih(o['nama']), 20)} {o['nomor']} · {status}".replace("  ", " "))
    if not anggota:
        lines += ["", "Belum ada anggota.", "Undang: *undang 0812 3456 7890 Budi*"]
    return "\n".join(lines)


# ---------- notifikasi ----------

ASAL = {"web": "lewat web", "hermes": "lewat Hermes", "aplikasi": "lewat aplikasi"}


def pemasukan_dicatat(tx, hari_ini, asal=""):
    """Pemasukan yang dicatat di luar chat (web, aplikasi, API). Catatan dari chat sudah dibalas "Tersimpan"."""
    d = date.fromisoformat(tx["tanggal"])
    rincian = [f"💳 {tx['dompet']}"] if tx["dompet"] else []
    rincian.append(f"🕙 {kapan(tx['tanggal'], tx['waktu'], hari_ini)}")
    lines = ["💰 *Pemasukan dicatat*" + (f" {ASAL[asal]}" if asal in ASAL else ""),
             f"*{rp(tx['jumlah'])}* · {label_kategori_pendek(tx['kategori'], tx['subkategori'])}",
             " · ".join(rincian)]
    if tx["catatan"] and tx["catatan"] != tx["subkategori"]:
        lines.append(f"🗒 {potong(bersih(tx['catatan']), 30)}")
    awal, akhir = _bulan_dari(d, hari_ini)
    masuk, keluar = report.sums(awal.isoformat(), akhir.isoformat())[:2]
    bulan = nama_bulan(d, hari_ini)
    lines += ["", f"{bulan} masuk *{rp(masuk)}*", f"{bulan} keluar {rp(keluar)}", _baris_sisa(masuk, keluar)]
    return "\n".join(lines + ["", "Salah? Ubah atau hapus di web."])


def draf_menunggu(n):
    return "\n".join([f"📥 *{n} draf belum disimpan*", "Balas *draf* untuk melihatnya,", "atau *ok semua* untuk menyimpan yang siap."])


# ---------- tautan dan pesan uji ----------

def tautan_masuk(tautan, sampai, kode=None):
    jam = sampai.strftime('%H.%M')
    if not kode:
        return "\n".join(["🔐 *Tautan masuk Gufinn*", tautan, "", "Buka, lalu tekan *Masuk ke Gufinn*.",
                          f"Berlaku 10 menit (sampai {jam}), sekali pakai.", "Kalau kamu tidak meminta, abaikan pesan ini."])
    # Aplikasi dari Layar Utama iPhone tidak ikut masuk lewat tautan (tautan terbuka di Safari), jadi kodenya diketik di sana.
    return "\n".join(["🔐 *Tautan masuk Gufinn*", tautan, "", "Buka, lalu tekan *Masuk ke Gufinn*.", "",
                      "Buka Gufinn dari ikon di Layar Utama? Ketik nomor WhatsApp ini dan kode berikut di layar masuk:", f"*{kode}*", "",
                      f"Berlaku 10 menit (sampai {jam}). Tautan dan kode masing-masing sekali pakai.",
                      "Kalau kamu tidak meminta, abaikan pesan ini."])


MASUK_TERLALU_SERING = "Kamu sudah minta masuk web 5 kali dalam 15 menit. Tunggu sebentar, lalu coba lagi ya."


def pesan_uji(laporan_harian, pengingat_piutang):
    nyala = lambda x: "nyala" if x else "mati"
    return "\n".join(["✅ *Pesan uji dari Gufinn*", "WhatsApp tersambung.",
                      f"Laporan harian 23.00: {nyala(laporan_harian)}",
                      f"Pengingat piutang: {nyala(pengingat_piutang)}"])


# ---------- laporan ----------

HARI_PANJANG = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]


def _besar_awal(s):
    return s[:1].upper() + s[1:]


def _pendek(n):
    """Label batang: 320rb, 1,2jt, 125jt, 1,3M (bukan 1250,8jt)."""
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.1f}".rstrip("0").rstrip(".").replace(".", ",") + "M"
    if n >= 100_000_000:
        return f"{round(n / 1_000_000)}jt"
    return report.short(n)


def _batang(judul, rows, lebar=3):
    """Blok monospace; [(label, nilai)] dengan nilai terbesar mendapat lima ▇."""
    top = max(v for _, v in rows)
    angka = [_pendek(v) for _, v in rows]
    w = max(map(len, angka))
    lines = [f"{label:<{lebar}} {'▇' * max(1, round(v * 5 / top)) if v else '':<5}  {a:>{w}}"
             for (label, v), a in zip(rows, angka)]
    return f"```{judul}\n" + "\n".join(lines) + "```"


def _per_kategori(cat):
    agg = {}
    for r in cat:
        agg[r["kategori"]] = agg.get(r["kategori"], 0) + r["total"]
    return agg


def _persen(v, total):
    """Bagian dari total; yang di bawah setengah persen ditulis <1%, bukan 0%."""
    p = round(v * 100 / total)
    return f"{p}%" if p or not v else "<1%"


def _baris_kategori(cat, keluar, top=None):
    urut = sorted(_per_kategori(cat).items(), key=lambda kv: -kv[1])[:top]
    return [f"{ikon(k)} {k} {rp(v)} ({_persen(v, keluar)})" for k, v in urut]


def _baris_sisa(masuk, keluar):
    persen = f" ({round((masuk - keluar) * 100 / masuk)}% dari masuk)" if masuk >= keluar else ""
    return f"Sisa {rp(masuk - keluar)}{persen}"


def harian(day, jam=None):
    """jam: jam WIB saat diminta lewat chat; laporan terjadwal (23.00) tanpa jam."""
    masuk, keluar, cat, _ = report.sums(day.isoformat(), day.isoformat())
    lines = [f"🌙 *Laporan {HARI_PANJANG[day.weekday()]}, {day.day} {BULAN[day.month - 1]}*"]
    if not masuk and not keluar:
        lines += ["Hari ini belum ada catatan.", "Ada yang terlewat? Ketik saja, misalnya *makan siang 25rb*."]
    else:
        lines.append(f"Keluar *{rp(keluar)}* · {sum(r['n'] for r in cat)} catatan")
        if masuk:
            lines.append(f"Masuk {rp(masuk)}")
        top = sorted((t for t in db.list_tx(day.isoformat(), day.isoformat()) if t["jenis"] == "keluar"),
                     key=lambda t: -t["jumlah"])[:3]
        if top:
            lines += ["", "*Terbesar hari ini*"]
            for t in top:
                catatan = t["catatan"] if t["catatan"] != t["subkategori"] else ""
                lines.append(f"• {rp(t['jumlah'])} {nama_leaf(t['kategori'], t['subkategori'])}"
                             + (f" · {potong(bersih(catatan), 30)}" if catatan else ""))

    awal = day.replace(day=1)
    bulan_keluar = report.sums(awal.isoformat(), day.isoformat())[1]
    lines += ["", f"*{BULAN_FULL[day.month - 1]} sejauh ini*", f"Keluar {rp(bulan_keluar)}"]
    banding_ = banding_bulan(day, bulan_keluar)
    if banding_:
        lines.append(_besar_awal(banding_))
    a = anggaran(day, jam)
    lines += _baris_anggaran(day, "Anggaran sisa")
    if a and a[2] > 0 and a[3]:
        lines.append(f"Kira-kira {rp(a[2] // a[3] // 1000 * 1000)} per hari, {a[3]} hari lagi"
                     + (" termasuk hari ini" if jam is not None and jam < HARI_INI_SAMPAI_JAM else ""))
    minggu = report.sums((day - timedelta(day.weekday())).isoformat(), day.isoformat())[1]
    lines.append(f"Minggu ini keluar {rp(minggu)}")
    n = len(db.list_drafts())
    if n:
        lines += ["", f"📥 {n} draf belum disimpan. Balas *draf*."]
    return "\n".join(lines)


def _rentang(a, b):
    if a == b:
        return f"{a.day} {BULAN[a.month - 1]}"
    kiri = str(a.day) if a.month == b.month else f"{a.day} {BULAN[a.month - 1]}"
    return f"{kiri}-{b.day} {BULAN[b.month - 1]}"


AJAKAN_CATAT = "Ketik saja pengeluaranmu, misalnya *makan siang 25rb*. Foto struk dan pesan suara juga bisa."


def _ringkas_lalu(frm, to, nama):
    """Ringkasan periode sebelumnya untuk laporan yang masih kosong, atau [] kalau periode itu juga kosong."""
    masuk, keluar, cat, _ = report.sums(frm.isoformat(), to.isoformat())
    if not masuk and not keluar:
        return []
    lines = ["", f"*{nama}*"]
    if masuk:
        lines.append(f"Masuk {rp(masuk)}")
    if keluar:
        lines.append(f"Keluar {rp(keluar)} · {sum(r['n'] for r in cat)} catatan")
        k, v = max(_per_kategori(cat).items(), key=lambda kv: kv[1])
        lines.append(f"Paling banyak {ikon(k)} {k} {rp(v)}")
    return lines


def mingguan(senin, sampai, terjadwal=False):
    """sampai = hari terakhir yang ditampilkan; hari yang belum terjadi tidak ikut."""
    masuk, keluar, cat, day = report.sums(senin.isoformat(), sampai.isoformat())
    judul = "Laporan mingguan" if terjadwal else "Minggu ini"
    if not masuk and not keluar:
        lalu = senin - timedelta(7)
        return "\n".join([f"📆 *{judul}, {_rentang(senin, sampai)}*", "Belum ada catatan minggu ini.",
                          *_ringkas_lalu(lalu, lalu + timedelta(6), f"Minggu lalu, {_rentang(lalu, lalu + timedelta(6))}"),
                          "", AJAKAN_CATAT])
    lines = [f"📆 *{judul}, {_rentang(senin, sampai)}*", f"Keluar *{rp(keluar)}*"]
    if masuk:
        lines.append(f"Masuk {rp(masuk)}")
    a, b = rentang_lalu(senin, sampai, "minggu")
    lalu, cat_lalu = report.sums(a.isoformat(), b.isoformat())[1:3]
    hari = HARI[0] if sampai == senin else f"{HARI[0]}-{HARI[sampai.weekday()]}"
    nama = "minggu sebelumnya" if terjadwal else f"{hari} minggu lalu"
    banding_ = kalimat_banding(keluar, lalu, nama, a, b)
    if banding_:
        lines.append(f"{_besar_awal(banding_)} ({rp(lalu)})")
    if keluar:
        hari_hari = [senin + timedelta(i) for i in range((sampai - senin).days + 1)]
        lines += ["", _batang("Keluar per hari", [(HARI[d.weekday()], day.get(d.isoformat(), 0)) for d in hari_hari]),
                  "", "*Per kategori*", *_baris_kategori(cat, keluar)]
    if lalu:
        sebelum = _per_kategori(cat_lalu)
        naik = max(((k, v - sebelum.get(k, 0)) for k, v in _per_kategori(cat).items()), key=lambda kv: kv[1], default=None)
        if naik and naik[1] > 0:
            lines += ["", f"📈 Naik paling banyak: {naik[0]}, +{rp(naik[1])} dari {nama}"]
    return "\n".join(lines)


def _per_dompet(frm, to):
    """Tiga dompet teratas plus "lainnya", dua per baris kalau muat."""
    isi = [(w["dompet"] or "tanpa dompet", w["total"]) for w in db.keluar_per_dompet(frm, to)]
    if len(isi) > 4:
        isi = isi[:3] + [("lainnya", sum(v for _, v in isi[3:]))]
    lines = []
    for i, (nama, total) in enumerate(isi):
        teks = f"{'💳 ' if not i else ''}{nama} {rp(total)}"
        if i % 2 and len(f"{lines[-1]} · {teks}") <= 38:
            lines[-1] += f" · {teks}"
        else:
            lines.append(teks)
    return lines


def _sisa_bersama(hari):
    """→ (label, nilai) sisa bulan ini dari definisi bersama, sama dengan Beranda web."""
    r = proyeksi.ringkasan(hari)
    if r["status"] == "selesai":
        return "Sisa akhir bulan", r
    return ("Sisa tercatat" if r["estimasi"] is None else "Perkiraan sisa"), r


def _baris_perkiraan(hari):
    """Bagian perkiraan akhir bulan untuk *bulan ini*: angka dan dasarnya sama dengan kartu proyeksi di web."""
    label, r = _sisa_bersama(hari)
    if not r["hari_data"]:
        return []
    lines = ["", "*Perkiraan akhir bulan*"]
    if r["masuk_rencana"]:
        lines.append(f"Rencana masuk +{rp(r['masuk_rencana'])}")
    if r["keluar_rencana"]:
        lines.append(f"Rencana keluar −{rp(r['keluar_rencana'])}")
    if r["status"] == "selesai":
        return lines + ["Bulan ini berakhir hari ini.", f"{label} *{rp(r['sisa'])}*"]
    if r["status"] == "kurang":
        n = r["hari_data"] if r["hari_data"] < proyeksi.MIN_HARI else r["hari_tercatat"]
        return lines + [f"Belum cukup data (baru {n} hari)", f"{label} {rp(r['sisa'])}",
                        f"belum dikurangi {r['sisa_hari']} hari lagi"]
    lines += [f"{label} *{rp(r['sisa'])}*", f"Dasar {rp(r['rata_harian'])}/hari x {r['sisa_hari']} hari",
              f"dari {r['hari_sampel']} hari, tanpa belanja besar"]
    if r["belanja_besar"]:
        lines.append(f"Belanja besar tidak dirata-rata: {len(r['belanja_besar'])}")
    if r["status"] == "kasar":
        lines.append("_perkiraan kasar_")
    return lines


def bulanan(year, month, hari_ini=None):
    """Tanpa hari_ini: laporan terjadwal satu bulan penuh. Dengan hari_ini: bulan berjalan sampai hari itu."""
    awal = date(year, month, 1)
    akhir = awal.replace(day=calendar.monthrange(year, month)[1])
    sampai = min(hari_ini, akhir) if hari_ini else akhir
    masuk, keluar, cat, day = report.sums(awal.isoformat(), sampai.isoformat())
    nama = BULAN_FULL[month - 1]
    lines = [f"🗓 *{nama} {year}, sampai tgl {sampai.day}*" if hari_ini else f"🗓 *Laporan bulanan, {nama} {year}*"]
    # bulan berjalan: sisa memakai definisi bersama (proyeksi.py), bukan masuk dikurangi keluar sampai hari ini
    berjalan = bool(hari_ini) and sampai == hari_ini
    if not masuk and not keluar:
        lalu = awal - timedelta(1)
        lines.append(f"Belum ada catatan {'bulan ini' if hari_ini else f'di {nama}'}.")
        lines += _ringkas_lalu(lalu.replace(day=1), lalu, f"{BULAN_FULL[lalu.month - 1]} {lalu.year}")
        lines += _baris_anggaran(sampai, "Anggaran") if hari_ini else []
        lines += _baris_perkiraan(sampai) if berjalan else []
        return "\n".join(lines + ["", AJAKAN_CATAT])
    if masuk:
        lines.append(f"Masuk {rp(masuk)}")
    lines.append(f"Keluar *{rp(keluar)}*")
    if masuk and not berjalan:
        lines.append(_baris_sisa(masuk, keluar))
    lines.append(f"Rata-rata keluar {rp(keluar // sampai.day)} per hari")
    a, b = rentang_lalu(awal, sampai, penuh=not hari_ini)
    if hari_ini:
        lalu_nama = f"1 {BULAN[a.month - 1]}" if b.day == 1 else f"1-{b.day} {BULAN[a.month - 1]}"
    else:
        lalu_nama = BULAN_FULL[a.month - 1]
    banding_ = kalimat_banding(keluar, report.sums(a.isoformat(), b.isoformat())[1], lalu_nama, a, b)
    if banding_:
        lines.append(_besar_awal(banding_))
    lines += _baris_anggaran(sampai, "Anggaran sisa")
    lines += _baris_perkiraan(sampai) if berjalan else []
    if not keluar:
        return "\n".join(lines)
    minggu = []
    for mulai in range(1, sampai.day + 1, 7):
        ujung = min(mulai + 6, sampai.day)
        total = sum(v for t, v in day.items() if mulai <= int(t[8:]) <= ujung)
        minggu.append((f"{mulai}-{ujung}" if ujung > mulai else str(mulai), total))
    lines += ["", _batang("Keluar per minggu", minggu, 6), "", "*5 terbesar*"]
    lines += [f"{i}. {label_kategori_pendek(r['kategori'], r['subkategori'])} {rp(r['total'])} "
              f"({_persen(r['total'], keluar)})" for i, r in enumerate(cat[:5], 1)]
    boros = max(day.items(), key=lambda kv: kv[1])
    d = date.fromisoformat(boros[0])
    lines.append(f"🔥 Hari paling boros: {HARI[d.weekday()]}, {d.day} {BULAN[d.month - 1]} ({rp(boros[1])})")
    lines += ["", "*Keluar per dompet*", *_per_dompet(awal.isoformat(), sampai.isoformat())]
    return "\n".join(lines)


def tahunan(year):
    masuk, keluar, cat, day = report.sums(f"{year}-01-01", f"{year}-12-31")
    bulan = [0] * 12
    for t, v in day.items():
        bulan[int(t[5:7]) - 1] += v
    rows = list(zip(BULAN, bulan))
    aktif = [r for r in rows if r[1]]
    lines = [f"🎉 *Ringkasan tahun {year}*"]
    if masuk:
        lines.append(f"Masuk {rp(masuk)}")
    lines.append(f"Keluar *{rp(keluar)}*")
    if masuk:
        lines.append(_baris_sisa(masuk, keluar))
    if aktif:
        lines.append(f"Rata-rata keluar {rp(keluar // len(aktif))} per bulan")
    banding_ = kalimat_periode_lalu(keluar, date(year, 1, 1), date(year, 12, 31), str(year - 1), "tahun")
    if banding_:
        lines.append(_besar_awal(banding_))
    if aktif:
        hemat, boros = min(aktif, key=lambda r: r[1]), max(aktif, key=lambda r: r[1])
        lines += ["", _batang("Keluar per bulan", rows), f"🌱 Paling hemat: {hemat[0]} ({rp(hemat[1])})",
                  f"🔥 Paling boros: {boros[0]} ({rp(boros[1])})", "", "*3 kategori terbesar*",
                  *_baris_kategori(cat, keluar, 3)]
    return "\n".join(lines + ["", "Selamat tahun baru! Tahun ini kita catat lebih rapi lagi 🌱"])


# ---------- pengingat dan peringatan sistem ----------

def piutang_jatuh_tempo(hari_ini_jatuh, lewat, tautan):
    """hari_ini_jatuh = piutang belum lunas yang jatuh tempo hari ini, lewat = jumlah yang sudah lewat tempo."""
    lines = ["🔔 *Piutang jatuh tempo hari ini*"]
    for r in hari_ini_jatuh[:5]:
        lines.append(f"• {potong(bersih(r['debtor']), 40)} · sisa {rp(r['amount'] - r['paid'])}")
        if r["note"]:
            lines.append(f"  _{potong(bersih(r['note']), 60)}_")
    if len(hari_ini_jatuh) > 5:
        lines.append(f"…dan {len(hari_ini_jatuh) - 5} lagi")
    if lewat:
        lines.append(f"Masih ada {lewat} piutang yang sudah lewat jatuh tempo.")
    return "\n".join(lines + [f"Lihat di web: {tautan}"])


TAUTAN_GAGAL = "⚠️ Tautan masuk web gagal dikirim. Minta lagi dari layar Masuk."


def pesan_gagal(jam, galat):
    """Isi pesan galat tidak pernah ikut, hanya nama jenisnya."""
    return f"⚠️ Pesanmu jam {jam.strftime('%H.%M')} belum bisa kuproses. Kirim ulang ya.\n_Kode: {galat}_"


def laporan_gagal(galat):
    return f"⚠️ Laporan otomatis gagal disiapkan ({galat}). Aku coba lagi nanti."
