"""Pesan suara jadi teks di server lewat faster-whisper, di proses anak sekali jalan (seperti ocr.py).

faster_whisper, ctranslate2, dan av hanya boleh diimpor di dalam _child, supaya proses utama tetap ringan dan
memori model langsung kembali begitu transkripsi selesai.
"""
import multiprocessing
import os
import re
import threading

LOCK = threading.Lock()
DEADLINE = 240  # detik; proses anak dimatikan sesudahnya
MAX_SECONDS = 120  # pesan suara paling panjang 2 menit
MODEL = os.environ.get("WA_STT_MODEL", "small")  # model lain harus ikut diunduh di Dockerfile
THREADS = int(os.environ.get("WA_STT_THREADS", "2"))
# Kosakata keuangan sebagai petunjuk. Jangan diganti initial_prompt: dari suara hening ia bisa mengarang nominal.
HOTWORDS = "bensin pertalite parkir pulsa galon kopi nasi goreng gopay ovo dana shopeepay bca ribu juta"


class Busy(Exception):
    """Pesan suara lain sedang diubah jadi teks."""


def run(audio_bytes, tambahan=()):
    """Bytes audio (ogg/opus dari WhatsApp) → {"teks", "detik"}; tambahan = kata milik pengguna untuk hotwords.
    Melempar Busy, TimeoutError, ValueError
    (bukan audio atau lebih dari 2 menit), atau RuntimeError."""
    if not LOCK.acquire(blocking=False):
        raise Busy
    try:
        ctx = multiprocessing.get_context("spawn")
        r, w = ctx.Pipe(duplex=False)
        with r, w:
            p = ctx.Process(target=_child, args=(w, audio_bytes, MODEL, THREADS, " ".join((HOTWORDS, *tambahan))),
                            daemon=True)
            p.start()
            w.close()
            res = None
            ok = r.poll(DEADLINE)
            if ok:
                try:
                    res = r.recv()
                except EOFError:
                    pass
                p.join(5)
        if p.is_alive():
            p.kill()
            p.join()
        if not ok:
            raise TimeoutError("transkripsi lebih dari %d detik" % DEADLINE)
        if res is None:
            raise RuntimeError("proses suara berhenti (kode %s)" % p.exitcode)
        if isinstance(res, Exception):
            raise res
        return res
    finally:
        LOCK.release()


def _child(conn, audio_bytes, model_name, threads, hotwords=HOTWORDS):
    try:
        from io import BytesIO
        from faster_whisper import WhisperModel, decode_audio
        try:
            audio = decode_audio(BytesIO(audio_bytes), sampling_rate=16000)
        except Exception:
            raise ValueError("bukan audio")
        seconds = len(audio) / 16000
        if seconds > MAX_SECONDS:
            raise ValueError("pesan suara lebih dari 2 menit")
        model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=threads, local_files_only=True)
        segments, _info = model.transcribe(audio, language="id", beam_size=1, vad_filter=True,
                                           condition_on_previous_text=False, hotwords=hotwords)
        conn.send({"teks": " ".join(s.text.strip() for s in segments).strip(), "detik": round(seconds, 1)})
    except Exception as e:
        conn.send(e if isinstance(e, ValueError) else RuntimeError((str(e) or type(e).__name__)[:200]))
    finally:
        conn.close()


# ---------- koreksi sesudah transkripsi (hanya pesan suara) ----------

# (pola, ganti). Hanya bentuk yang bukan kata lain dalam catatan belanja. Sumber: eksperimen dengan suara buatan.
EJAAN = [(re.compile(p, re.I), g) for p, g in (
    (r"\b(?:benzen|benzin|bensen|bengsin|bengzin|bensim|ben ?sin)\b", "bensin"),
    (r"\b(?:pertalitet|pertalitnya|pertalit|pertalait|pertalight)\b", "pertalite"),
    (r"\b(?:fatai|patai|fakai)\b", "pakai"),
    (r"\b(pakai|pake|via) (?:deena|deina|dna)\b", r"\1 dana"),
    (r"\b(pakai|pake|via) (?:oval|oful|opo)\b", r"\1 ovo"),
    (r"\b(pakai|pake|via) (?:gopai|go ?fay|go ?fai|gofei)\b", r"\1 gopay"),
    (r"\bsh?ope[ -]?(?:epai|e ?pay|pai|pe)\b", "shopeepay"),
    (r"\b(dari|lewat|via|pakai|pake) (?:bta|bja|bcha|bch a|b\.c\.a\.?)(?!\w)", r"\1 bca"),
    (r"\blist(?:ip|ik|ek)\b", "listrik"),
    (r"\bpaka[i]?[ -]?i(?:dana|dena)\b", "pakai dana"),
    (r"\b(pakai|pake|via) (?:dena|denah|idena|idana)\b", r"\1 dana"),
    (r"\b(pakai|pake|via) (?:ozo|otur)\b", r"\1 ovo"),
    (r"\b(?:sope ?pay|sopee ?pay|shope ?pay|shopepeay)\b", "shopeepay"),
    (r"\b(dari|lewat|via|ke) (?:pca|dta)\b", r"\1 bca"),
    (r"\b(dua|tiga|empat|lima|enam|tujuh|delapan|sembilan) pulut\b", r"\1 puluh"),
)]


def kata(t):
    """Sebelum angka_dari_kata: ejaan salah dan angka campuran digit dengan kata."""
    for p, g in EJAAN:
        t = p.sub(g, t)
    # "rebu" dan kawan-kawan hanya berarti ribu sesudah bilangan ("bengkel ribo" dibiarkan)
    t = re.sub(r"\b(\d+(?:[.,]\d+)*|(?:%s)\b)([ -]?)(?:ribule|ribuh|rebu|ribo)\b" % "|".join(KATA), r"\1\2ribu", t,
               flags=re.I)
    # "40-lima ribu" = 45 ribu. Bentuk berspasi ("30 delapan ribu") sengaja dibiarkan: kartu draf sudah memperingatkan
    # "Ada 2 angka", dan pengguna yang memutuskan.
    t = re.sub(r"\b([2-9])0-(satu|dua|tiga|empat|lima|enam|tujuh|delapan|sembilan) (ribu|juta)\b",
               lambda m: f"{int(m[1]) * 10 + SATUAN[m[2].lower()]} {m[3]}", t, flags=re.I)
    # "30-8 ribu" dan "30-88 ribu" (artefak "delapan") = 38 ribu; hanya bentuk bertanda hubung
    return re.sub(r"(?<![\d.,])([2-9])0-([1-9])\2? (ribu|juta)\b", r"\1\2 \3", t, flags=re.I)


def angka(t):
    """Sesudah angka_dari_kata: "1 juta 200 ribu" dan "1 juta 500000" jadi satu nominal. Tanpa kata "ribu", hanya enam
    angka kelipatan seribu yang digabung: "10 juta 2025" atau "2 juta 15000 parkir" tetap dua angka."""
    t = re.sub(r"(?<![\d.,])(\d{1,3}) juta (\d{1,3}) ribu\b", lambda m: f"{int(m[1]) * 1000 + int(m[2])} ribu", t,
               flags=re.I)
    return re.sub(r"(?<![\d.,])(\d{1,3}) juta ([1-9]\d{2}000)(?![\d.,])(?! ?(?:ribu|rb))",
                  lambda m: str(int(m[1]) * 1_000_000 + int(m[2])), t, flags=re.I)


# ---------- angka yang diucapkan ----------

SATUAN = {"nol": 0, "satu": 1, "dua": 2, "tiga": 3, "empat": 4, "lima": 5, "enam": 6, "tujuh": 7, "delapan": 8,
          "sembilan": 9, "sepuluh": 10, "sebelas": 11}
KATA = set(SATUAN) | {"belas", "puluh", "ratus", "seratus", "ribu", "seribu", "juta", "sejuta", "miliar", "koma"}
WORD = re.compile(r"[A-Za-z]+|[^A-Za-z]+")


def _nilai(words):
    """Satu rangkaian kata bilangan ("dua puluh lima ribu") → angka, atau None kalau rangkaiannya tidak masuk akal."""
    total, group, cur, frac = 0, 0, 0, None
    for i, w in enumerate(words):
        if w == "koma":
            if i + 1 >= len(words) or words[i + 1] not in SATUAN or SATUAN[words[i + 1]] > 9:
                return None
            continue
        if i and words[i - 1] == "koma":
            frac = SATUAN[w]
            continue
        if w in SATUAN:
            cur += SATUAN[w]
        elif w == "belas":
            cur += 10
        elif w == "puluh":
            cur *= 10
        elif w == "seratus":
            group += 100
        elif w == "ratus":
            group += cur * 100
            cur = 0
        elif w in ("seribu", "sejuta"):
            total += 1000 if w == "seribu" else 1_000_000
        elif w in ("ribu", "juta", "miliar"):
            mult = {"ribu": 1000, "juta": 1_000_000, "miliar": 1_000_000_000}[w]
            base = group + cur
            total += int((base + (frac or 0) / 10) * mult) if base or frac else mult
            group = cur = 0
            frac = None
    return total + group + cur


PENGALI = {"ribu": 1000, "seribu": 1000, "juta": 1_000_000, "sejuta": 1_000_000, "miliar": 1_000_000_000}


def _pisah(run):
    """Pengali di satu bilangan selalu mengecil. "... ribu dua ribu" berarti dua angka, dipecah sesudah pengali pertama."""
    bagian, awal, akhir, nilai = [], 0, 0, None
    i = 0
    while i < len(run):
        n = PENGALI.get(run[i].lower())
        if n:
            if nilai and n >= nilai:
                bagian.append(run[awal:akhir])
                awal, nilai = akhir, None
                i = akhir
                continue
            akhir, nilai = i + 1, n
        i += 1
    return bagian + [run[awal:]]


def angka_dari_kata(text):
    """"kopi dua puluh lima ribu" → "kopi 25000". Kata bilangan di luar rangkaian dibiarkan."""
    parts = WORD.findall(text)
    out, run = [], []

    def flush():
        for bagian in _pisah(run) if run else ():
            words = [p.lower() for p in bagian if p.strip() and p.isalpha()]
            numeral = any(w in SATUAN or w in ("seratus", "seribu", "sejuta") for w in words)
            value = _nilai(words) if numeral else None  # "20 ribu" sudah dibaca parse; "ribu" sendirian dibiarkan
            spasi = "".join(bagian[:next((i for i, p in enumerate(bagian) if p.strip()), 0)])
            out.append(spasi + str(value) if value is not None else "".join(bagian))
        run.clear()

    for part in parts:
        if part.isalpha() and part.lower() in KATA:
            run.append(part)
        elif run and part.isspace():
            run.append(part)
        else:
            trailing = []
            while run and run[-1].isspace():
                trailing.insert(0, run.pop())
            flush()
            out.extend(trailing)
            out.append(part)
    trailing = []
    while run and run[-1].isspace():
        trailing.insert(0, run.pop())
    flush()
    out.extend(trailing)
    return "".join(out)
