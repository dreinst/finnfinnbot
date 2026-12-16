import re
from datetime import date, timedelta

# ---------- text (chat) ----------

AMOUNT_RE = re.compile(  # a space-grouped number followed by a suffix is "count price" ("beli 3 100rb"), not one number
    r"(\brp\.?\s*|\bidr\s*)?([+-]?)(\d{1,3}(?:[.,]\d{3})+|\d{1,3}(?:\s\d{3})+(?!\s*(?:rb|ribu|k|jt|juta|m)\b)|\d+)"
    r"(?:[.,](\d{1,2}))?\s*(rb|ribu|k|jt|juta|m)?\b", re.I)
MULT = {"rb": 1000, "ribu": 1000, "k": 1000, "jt": 1_000_000, "juta": 1_000_000, "m": 1_000_000}
DATE_RE = re.compile(r"(?<![\d/.\-])(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?(?![\d/.\-])")
TYPE_RE = re.compile(r"\b(pemasukan|pengeluaran|masuk|keluar)\b", re.I)
MASUK_RE = re.compile(
    r"\b(gaji|gajian|bonus|thr|masuk|pemasukan|terima|dapat|dividen|bunga|cashback|refund|jual|untung|honor|fee|komisi|hadiah)\b", re.I)

# prefix match only: "kopinya"/"bensinnya" still classify, "botol"/"kertas" do not hit tol/tas
KELUAR_MAP = [(re.compile(r"\b(?:%s)" % p, re.I), k, s) for p, k, s in (
    (r"kopi|makan|nasi|warung|warteg|resto|gofood|grabfood|shopeefood|mie|bakso|sate|ayam|snack|jajan|cafe|kfc|mcd|"
     r"starbucks|kopi kenangan|janji jiwa|mixue|hokben", "Makanan & Minuman", "Makan di luar"),
    (r"indomaret|alfamart|alfamidi|supermarket|superindo|hypermart|transmart|sayur|buah|beras|telur|belanja bulanan|pasar",
     "Makanan & Minuman", "Groceries"),
    (r"bensin|bbm|pertalite|pertamax|solar|shell|pertamina|spbu", "Transportasi", "BBM"),
    (r"gojek|grab|ojek|taxi|taksi|bluebird|maxim|angkot|busway|krl|mrt|kereta|bus|tol", "Transportasi", "Ojek-Taxi"),
    (r"parkir", "Transportasi", "Parkir"),
    (r"listrik|pln|token", "Tagihan", "Listrik"),
    (r"wifi|internet|indihome|biznet|first media|myrepublic", "Tagihan", "Internet"),
    (r"pulsa|kuota|paket data|telkomsel|xl|indosat|tri|by\.u", "Tagihan", "Pulsa"),
    (r"baju|celana|sepatu|kaos|jaket|tas|uniqlo|h&m", "Belanja", "Pakaian"),
    (r"hp|laptop|charger|headset|elektronik|kabel|mouse", "Belanja", "Elektronik"),
    (r"dokter|obat|apotek|klinik|rumah sakit|rs|vitamin|bpjs|kimia farma|guardian", "Kesehatan", "Umum"),
    (r"nonton|bioskop|netflix|spotify|game|steam|konser|wisata|tiket|hiburan", "Hiburan", "Umum"),
    (r"sekolah|kursus|buku|kuliah|spp|les|udemy|gramedia", "Pendidikan", "Umum"),
    (r"sabun|deterjen|gas|lpg|galon|tisu|perabot|pdam|kebersihan", "Rumah Tangga", "Umum"),
)]
MASUK_MAP = [(re.compile(r"\b(?:%s)" % p, re.I), k, "Umum") for p, k in (
    (r"gaji|gajian|honor|fee|komisi", "Gaji"),
    (r"bonus|thr|hadiah", "Bonus"),
    (r"dividen|bunga|saham|reksadana|crypto", "Investasi"),
)]


SAMBUNG_AKHIR = re.compile(r"(?:[\s,.;:]*\b(?:pakai|pake|via|lewat|bayar)\b[\s,.;:]*)+$", re.I)


def potong(teks, n):
    """Potong di batas kata, tambah … kalau terpotong. Hasilnya tidak lebih dari n karakter."""
    s = " ".join(str(teks or "").split())
    if len(s) <= n:
        return s
    kepala = s[:n].rsplit(" ", 1)[0] if " " in s[:n] else s[:n - 1]
    return kepala.rstrip(" ,.;:-") + "…"


def rapikan_catatan(teks, n=80):
    """Catatan tanpa kata sambung yang tertinggal di akhir, paling panjang n karakter, huruf pertama besar."""
    s = SAMBUNG_AKHIR.sub("", " ".join(teks.split())).strip(" +-–—,.:;|")
    s = potong(s, n)
    if s.endswith("…"):
        s = SAMBUNG_AKHIR.sub("", s[:-1]).rstrip(" ,.;:-") + "…"
    return s[:1].upper() + s[1:]


def _value(num, dec, suf):
    n = int(re.sub(r"\D", "", num))
    mult = MULT.get((suf or "").lower(), 1)
    if dec and mult > 1:
        return n * mult + int(dec) * mult // 10 ** len(dec)
    return n * mult


def _weak(m, val):
    """A plain number that reads more like a recent year or a phone number than an amount (Rp 2.000 stays an amount)."""
    rp, _sign, num, dec, suf = m.groups()
    return not (rp or suf or dec) and num.isdigit() and (num.startswith("0") or (len(num) == 4 and 2015 <= val <= 2040))


def _cocok_angka(text):
    """AMOUNT_RE matches → (match, value, span); "1 juta 200 ribu" is one amount (1.200.000)."""
    found = list(AMOUNT_RE.finditer(text))
    i = 0
    while i < len(found):
        m = found[i]
        _rp, _sign, num, dec, suf = m.groups()
        val, end = _value(num, dec, suf), m.end()
        if i + 1 < len(found) and not dec and (suf or "").lower() in ("juta", "jt"):
            n = found[i + 1]
            rp2, sign2, num2, dec2, suf2 = n.groups()
            if (not (rp2 or sign2 or dec2) and (suf2 or "").lower() in ("ribu", "rb") and num2.isdigit()
                    and len(num2) <= 3 and not text[end:n.start()].strip()):
                val, end = val + _value(num2, None, suf2), n.end()
                i += 1
        yield m, val, (m.start(), end)
        i += 1


def bernominal(text):
    """True for a real amount (rp, a suffix, or >= 1000 that is not a year or phone number), not a count like "2 gelas"."""
    return any((m[1] or m[5] or val >= 1000) and not _weak(m, val) for m, val, _span in _cocok_angka(text))


def parse_amount(text):
    """First amount token → {jumlah, ambiguous, multiple, error, span}; None when no number at all.

    A bare number < 1000 (no rp/suffix/separator) only counts when nothing stronger exists → ambiguous.
    """
    strong, bare, weak = [], [], []
    for m, val, span in _cocok_angka(text):
        rp, _sign, num, _dec, suf = m.groups()
        is_strong = rp or suf or not num.isdigit() or val >= 1000
        (strong if is_strong else bare).append((val, span))
        if is_strong and _weak(m, val):
            weak.append((val, span))
    strong = [x for x in strong if x not in weak] or strong  # "iuran 2026 150rb", "pulsa 0812... 50rb"
    if strong:
        val, span = strong[0]
        return {"jumlah": val, "ambiguous": False, "multiple": len(strong) > 1,
                "error": None if 100 <= val <= 100_000_000_000 else "range", "span": span}
    if bare:
        val, span = bare[0]
        return {"jumlah": val, "ambiguous": val >= 10, "multiple": False, "error": None if val >= 10 else "range", "span": span}
    return None


def semua_angka(text, pecahan=False):
    """Nominal yang tertulis, urut kemunculan, tanpa tanggal.

    Kalau ada nominal sungguhan, angka polos di bawah 1000 (jumlah barang, jam) dan angka mirip tahun atau nomor HP
    tidak dihitung: "beli 2 kopi 50rb" hanya punya satu nominal. Untuk suara (pecahan=True), angka polos yang langsung
    menempel di depan angka berikutnya tetap dihitung, karena "30 8 ribu" bisa berarti tiga puluh delapan ribu.
    """
    s = " ".join(text.split())
    s = _blank(s, [m.span() for m in DATE_RE.finditer(s) if 1 <= int(m[1]) <= 31 and 1 <= int(m[2]) <= 12])
    found = list(_cocok_angka(s))
    items = []
    for i, (m, val, span) in enumerate(found):
        rp, _sign, num, _dec, suf = m.groups()
        kecil = not (rp or suf) and num.isdigit() and val < 1000
        nempel = i + 1 < len(found) and not s[span[1]:found[i + 1][2][0]].strip()
        items.append((val, _weak(m, val), kecil, nempel))
    if not any(not lemah and not kecil for _v, lemah, kecil, _n in items):
        return [v for v, *_ in items]
    return [v for v, lemah, kecil, nempel in items if not lemah and (not kecil or (pecahan and nempel))]


def guess_jenis(text):
    return "masuk" if re.search(r"^\s*\+\s*\d", text) or MASUK_RE.search(text) else "keluar"


def _cocok_kategori(text, jenis):
    return next(((k, s) for rx, k, s in (MASUK_MAP if jenis == "masuk" else KELUAR_MAP) if rx.search(text)), None)


def guess_kategori(text, jenis="keluar"):
    """→ (kategori, subkategori); keluar without a hit → (None, None), masuk → Lainnya."""
    return _cocok_kategori(text, jenis) or (("Lainnya", "Umum") if jenis == "masuk" else (None, None))


def _blank(s, spans):
    for a, b in spans:
        s = s[:a] + " " * (b - a) + s[b:]
    return s


def _mk_date(d, m, y, today):
    y = today.year if y is None else (2000 + y if y < 100 else y)
    try:
        dt = date(y, m, d)
    except ValueError:
        return None
    return dt if dt <= today + timedelta(1) else today


def parse_text(text, today):
    """Chat line → {jumlah, ambiguous, multiple, error ('kosong'|'range'|None), catatan, jenis, tanggal, kategori, subkategori}."""
    s = " ".join(text.split())
    cuts, tanggal = [], today
    m = re.search(r"\bkemarin\b", s, re.I)
    if m:
        tanggal = today - timedelta(1)
        cuts.append(m.span())
    for m in DATE_RE.finditer(s):
        d = _mk_date(int(m[1]), int(m[2]), int(m[3]) if m[3] else None, today)
        if d:
            tanggal = d
            cuts.append(m.span())
            break
    rest = _blank(s, cuts)
    amt = parse_amount(rest) or {"jumlah": None, "ambiguous": False, "multiple": False, "error": "kosong", "span": None}
    if amt["span"]:
        cuts.append(amt["span"])
    jenis = guess_jenis(rest)
    cuts += [m.span() for m in TYPE_RE.finditer(rest)]
    segmen = ""
    if amt["span"]:  # kategori dicari dulu di potongan milik nominal terpilih, sesudah angka sebelumnya
        a, b = amt["span"]
        awal = max((m.end() for m in AMOUNT_RE.finditer(rest) if m.end() <= a), default=0)
        segmen = _blank(s, cuts)[awal:b]
    rest = _blank(s, cuts)
    kategori, sub = _cocok_kategori(segmen, jenis) or guess_kategori(rest, jenis)
    return {"jumlah": amt["jumlah"], "ambiguous": amt["ambiguous"], "multiple": amt["multiple"], "error": amt["error"],
            "catatan": rapikan_catatan(rest), "jenis": jenis, "tanggal": tanggal.isoformat(),
            "kategori": kategori, "subkategori": sub}


# ---------- receipt (OCR lines) ----------

REPAIR = str.maketrans("OolI|SBZ", "00111582")
MONEY = re.compile(r"(?<![\d/.])(?:rp\.?\s*)?(?!0)(\d{1,3}(?:[.,]\d{3})+|\d{4,})(?:[.,]\d{2})?(?:,-)?(?!\d)", re.I)
IGNORE = re.compile(r"qty|pcs|[x×]\s?\d|\d\s?[x×](?!\w)|@|no\.|telp|tel\b|npwp|kasir|trx|ref|struk|nota|layanan|\d{2}:\d{2}", re.I)  # OCR reads "2 x" as "2 ×"
HI = re.compile(r"grand\s*total|total\s*(bayar|pembayaran|belanja|tagihan|akhir|pesanan|harga)|jumlah\s*(bayar|tagihan)|amount\s*due|net\s*total", re.I)
TOTAL = re.compile(r"\btotal\b|\bjumlah\b", re.I)
SUB = re.compile(r"sub\s*total|subtotal|total\s*(item|qty|disc|diskon|promo|hemat)", re.I)
KEMBALI = re.compile(r"kembali|kembalian|change", re.I)
BAYAR = re.compile(r"tunai|cash|debit|kredit|kartu|qris|dibayar", re.I)
PAJAK = re.compile(r"ppn|pajak|tax|dpp|disc|diskon|potongan|voucher|poin", re.I)
FALLBACK_SKIP = re.compile(r"kembali|change|tunai|cash", re.I)
R_DATE = re.compile(r"(?<!\d)(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})(?!\d)")
R_DATE_NAME = re.compile(r"(?<!\d)(\d{1,2})\s*(jan|feb|mar|apr|mei|may|jun|jul|agu|aug|sep|okt|oct|nov|des|dec)[a-z]*\.?\s*(\d{2,4})(?!\d)", re.I)
R_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
R_TIME = re.compile(r"(?<!\d)(\d{1,2})[:.](\d{2})(?!\d)")
MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "mei": 5, "may": 5, "jun": 6, "jul": 7, "agu": 8, "aug": 8,
          "sep": 9, "okt": 10, "oct": 10, "nov": 11, "des": 12, "dec": 12}
BRANDS = [(re.compile(r"\b(?:%s)" % p, re.I), n) for p, n in (
    ("indomaret", "Indomaret"), ("alfamart", "Alfamart"), ("alfamidi", "Alfamidi"), ("superindo", "Superindo"),
    ("hypermart", "Hypermart"), ("transmart", "Transmart"), (r"kfc\b", "KFC"), (r"mcd\b|mcdonald", "McD"),
    ("starbucks", "Starbucks"), ("kopi kenangan", "Kopi Kenangan"), ("janji jiwa", "Janji Jiwa"), ("mixue", "Mixue"),
    ("hokben", "HokBen"), ("gofood|gojek", "GoFood"), ("grabfood", "GrabFood"), (r"grab\b", "Grab"), ("shopee", "Shopee"),
    ("tokopedia", "Tokopedia"), ("pertamina", "Pertamina"), (r"shell\b", "Shell"), (r"pln\b", "PLN"),
    ("indihome", "IndiHome"), ("apotek", "Apotek"), ("kimia farma", "Kimia Farma"), ("guardian", "Guardian"),
    ("gramedia", "Gramedia"))]
NOT_MERCHANT = re.compile(r"jl\.|jalan|telp|tel\.|npwp|no\.|struk|receipt|nota|faktur|kasir|tanggal|date", re.I)
# Strong income-only phrases — NOT the generic guess_jenis()/MASUK_RE, whose "terima" would false-positive on
# every purchase receipt's "Terima Kasih" footer.
MASUK_STRUK = re.compile(
    r"transfer\s*masuk|dana\s*masuk|uang\s*masuk|saldo\s*(bertambah|masuk)|pembayaran\s*diterima|"
    r"diterima\s*dari|menerima\s*transfer|terima\s*transfer|slip\s*gaji|struk\s*gaji|bukti\s*(setor|terima)|"
    # NOT a bare "invoice...lunas": an INVOICE line plus a LUNAS paid-stamp is normal on ordinary purchase
    # receipts too, so that pairing alone must never flip a real expense to income.
    r"payment\s*received|received\s*from|top\s*up\s*berhasil|dana\s*diterima|"
    r"gaji\s*(bulan|diterima)|honorarium|pencairan\s*dana", re.I)


def _repair(line):
    def fix(m):
        t = m.group(0)
        return t.translate(REPAIR) if re.search(r"\d", t) and re.search(r"[OolI|SBZ]", t) else t
    line = re.sub(r"[0-9OolI|SBZ.,]{3,}", fix, line)
    line = re.sub(r"(\d)\s*([.,])\s*(\d{3})(?!\d)", r"\1\2\3", line)
    return re.sub(r"\b[Rr][Pp]\.?\s*", "Rp ", line)


def _amounts(line):
    if IGNORE.search(line) and not (HI.search(line) or TOTAL.search(line)):
        return []
    vals = [int(re.sub(r"\D", "", m.group(1))) for m in MONEY.finditer(line)]
    return [v for v in vals if 100 <= v <= 1_000_000_000]


def _score(line):
    return (3 * bool(HI.search(line)) + 2 * bool(TOTAL.search(line)) - 3 * bool(SUB.search(line))
            - 5 * bool(KEMBALI.search(line)) - 3 * bool(BAYAR.search(line)) - 3 * bool(PAJAK.search(line)))


def _find_date(lines, today):
    lo, hi = today - timedelta(400), today + timedelta(1)
    for i, line in enumerate(lines):
        for rx in (R_DATE, R_DATE_NAME, R_ISO):
            m = rx.search(line)
            if not m:
                continue
            a, b, c = m.groups()
            if rx is R_ISO:
                y, mo, d = int(a), int(b), int(c)
            elif rx is R_DATE_NAME:
                d, mo, y = int(a), MONTHS[b.lower()[:3]], int(c)
            else:
                d, mo, y = int(a), int(b), int(c)
                if mo > 12 and d <= 12:
                    d, mo = mo, d
            y = 2000 + y if y < 100 else y
            try:
                dt = date(y, mo, d)
            except ValueError:
                continue
            if not lo <= dt <= hi:
                continue
            for j in (i, i + 1, i - 1):
                if 0 <= j < len(lines):
                    t = R_TIME.search(_blank(lines[j], [m.span()]) if j == i else lines[j])
                    if t and (j == i or ":" in t[0]) and int(t[1]) < 24 and int(t[2]) < 60:  # "12.50" off the date line is a price
                        return dt, f"{int(t[1]):02d}:{t[2]}"
            return dt, ""
    return today, ""


def _merchant(lines):
    for line in lines:
        for rx, name in BRANDS:
            if rx.search(line):
                return name
    for line in lines[:4]:
        if len(re.findall(r"[A-Za-z]", line)) >= 3 and not NOT_MERCHANT.search(line):
            return line.title()[:40]
    return "Struk"


def guess_jenis_struk(text):
    """Receipt text → 'masuk' only on a strong income-proof phrase; default 'keluar' (most nota are purchases)."""
    return "masuk" if MASUK_STRUK.search(text) else "keluar"


def parse_receipt(lines, today):
    """OCR lines top→bottom → {jumlah, confidence ('high'|'low'), tanggal, waktu, catatan, jenis, kategori, subkategori}."""
    lines = [_repair(l.strip()) for l in lines if l.strip()]
    amounts = [_amounts(l) for l in lines]
    best = None
    for i, line in enumerate(lines):
        sc = _score(line)
        if amounts[i]:
            val = amounts[i][-1]
        elif sc > 0 and i + 1 < len(lines) and amounts[i + 1]:
            val = amounts[i + 1][0]
        else:
            continue
        if best is None or sc >= best[0]:
            best = (sc, val)
    if best and best[0] > 0:
        jumlah, confidence = best[1], "high"
    else:
        cands = [v for i in range(int(len(lines) * 0.4), len(lines)) if not FALLBACK_SKIP.search(lines[i]) for v in amounts[i]]
        jumlah, confidence = (max(cands), "low") if cands else (None, "low")
    tanggal, waktu = _find_date(lines, today)
    merchant = _merchant(lines)
    full = " ".join(lines)
    jenis = guess_jenis_struk(full)
    kategori, sub = guess_kategori(merchant, jenis)
    if not kategori:
        kategori, sub = guess_kategori(full, jenis)
    return {"jumlah": jumlah, "confidence": confidence, "tanggal": tanggal.isoformat(), "waktu": waktu,
            "catatan": merchant, "jenis": jenis, "kategori": kategori, "subkategori": sub}
