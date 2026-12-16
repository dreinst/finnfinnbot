"""Semua teks chat WhatsApp Gufinn, langsung dalam format WhatsApp. Modul ini hanya menyusun teks, tidak mengirim
dan tidak mengubah data.

Aturan teks: satu informasi per baris, sasaran paling banyak 34 karakter terlihat, perintah ditulis *tebal*.
"""
import calendar
import itertools
import re
import statistics
from datetime import date, timedelta

from . import db, parse, report, stt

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


def kalimat_banding(keluar, lalu, nama):
    """"" kalau tidak ada pembanding."""
    if not lalu:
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
    return kalimat_banding(keluar, banding(frm, hari), nama)


def anggaran(hari):
    """→ (anggaran, terpakai, sisa, hari_tersisa termasuk hari ini), atau None kalau anggaran belum diatur."""
    total = report.budget_bulanan()
    if not total:
        return None
    terpakai = report.sums(hari.replace(day=1).isoformat(), hari.isoformat())[1]
    return total, terpakai, total - terpakai, calendar.monthrange(hari.year, hari.month)[1] - hari.day + 1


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

GABUNGAN = re.compile(r"\b\d{4,}\s*(?:ribu|rb|juta|jt)\b", re.I)  # "3088 ribu": dua angka yang terdengar jadi satu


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
    angka = parse.semua_angka(teks_angka or "")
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
    suara = d["sumber"] == "suara"
    gabungan = suara and bool(GABUNGAN.search(transkrip or ""))
    if median:
        # nominal jauh di bawah kebiasaan hanya dicurigai dari suara ("tiga ribu delapan puluh delapan")
        if n >= 10 * median or (suara and n * 10 <= median) or gabungan:
            lines.append(f"⚠️ *{rp(n)}* untuk {nama_leaf(d['kategori'], d['subkategori'])}? Biasanya sekitar {rp(biasa)}.")
    elif suara and (n >= 1_000_000 or gabungan):
        lines.append("⚠️ Nominal dari suara cukup besar. Cek lagi sebelum *ok*.")
    if lines:
        lines.append(saran or (f"Kalau salah, balas *ubah {_untuk_ubah(biasa)}*." if biasa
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
    """baru = baris yang baru diubah: "nominal" | "jenis" | "kategori" | "dompet"."""
    def tanda(*nama):
        return " (baru)" if baru in nama else ""

    nominal = f"*{rp(d['jumlah'])}* {d['jenis']}" if d["jumlah"] else "*Nominal belum ada*"
    lines = [judul or JUDUL.get(d["sumber"], JUDUL["teks"]), nominal + tanda("nominal", "jenis"), *peringatan]
    if dengar:
        lines.append(f"🎧 _\"{bersih(dengar)}\"_")
    lines.append(label_kategori(d["kategori"], d["subkategori"]) + tanda("kategori") if d["kategori"]
                 else "🏷 Kategori belum ketemu")
    if d["catatan"]:
        lines.append(f"🗒 {bersih(d['catatan'])}")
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
        lines += [f"{bulan} masuk *{rp(masuk_bulan)}*", f"{bulan} keluar {rp(keluar_bulan)}",
                  f"Sisa {rp(masuk_bulan - keluar_bulan)}"]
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
*masuk* / *keluar* balik jenis
Balas kartu draf tertentu untuk mengubah draf itu saja.

*Lainnya*
*draf* lihat draf yang menunggu
*ok semua* simpan semua yang siap
*hapus terakhir* catatan terakhir ke Sampah
*urungkan* kembalikan dari Sampah
*laporan* · *minggu ini* · *bulan ini*
*masuk web* tautan masuk ke web"""
PETUNJUK = """Aku belum menemukan nominalnya 🙈
Contoh: *kopi 38rb gopay*
atau kirim foto struk.
Ketik *menu* untuk semua perintah."""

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


# ---------- tautan dan pesan uji ----------

def tautan_masuk(tautan, sampai):
    return "\n".join(["🔐 *Tautan masuk Gufinn*", tautan, "", "Buka, lalu tekan *Masuk ke Gufinn*.",
                      f"Berlaku 10 menit (sampai {sampai.strftime('%H.%M')}), sekali pakai.",
                      "Kalau kamu tidak meminta, abaikan pesan ini."])


def pesan_uji(laporan_harian, pengingat_piutang):
    nyala = lambda x: "nyala" if x else "mati"
    return "\n".join(["✅ *Pesan uji dari Gufinn*", "WhatsApp tersambung.",
                      f"Laporan harian 23.00: {nyala(laporan_harian)}",
                      f"Pengingat piutang: {nyala(pengingat_piutang)}"])
