"""WhatsApp lewat WAHA (engine GOWS): penerima webhook, antrean berurutan, dan klien kirim.

Log di modul ini hanya berisi id pesan dan jenis kejadian. Isi pesan, nominal, nomor lengkap, token, dan kunci API
tidak pernah ditulis ke log.
"""
import collections
import hashlib
import html
import hmac
import http.client
import json
import logging
import queue
import re
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

from . import config, db, orang

log = logging.getLogger("finnfinn.wa")
BODY_MAX = 1024 * 1024  # isi webhook paling besar 1 MB
MEDIA_MAX = 5 * 1024 * 1024  # foto dan suara paling besar 5 MB
STALE = 86400  # pesan yang lebih tua dari 24 jam diabaikan (misalnya kiriman ulang sesudah server lama mati)
SEND_PER_MIN = 20  # batas kiriman keluar
LID_RETRY = 300  # LID yang gagal diterjemahkan tidak ditanyakan lagi ke WAHA selama 5 menit
WRAP = ("ephemeralMessage", "viewOnceMessage", "viewOnceMessageV2", "viewOnceMessageV2Extension", "documentWithCaptionMessage")
PENGATURAN = ("laporan_harian", "pengingat_tagihan")

_inbox_wake = queue.Queue(maxsize=1)
_jobs = queue.Queue(maxsize=500)
_workers = {}
_worker_lock = threading.Lock()
_sent = collections.deque()
_send_lock = threading.Lock()
_send_error_lock = threading.Lock()
_send_error_at = None
_lid_fail = {}


class WahaError(RuntimeError):
    """WAHA menjawab dengan kode galat atau tidak terjangkau. Pesannya tidak pernah memuat kunci atau isi pesan."""


class WahaBelumTerkirim(WahaError):
    """WAHA menolak permintaan atau koneksi belum terbuka."""


class WaNonaktif(WahaBelumTerkirim):
    """Pengiriman wajib tertunda karena WhatsApp sedang dijeda."""


def configured():
    """Semua env WhatsApp terisi. Tanpa itu aplikasi berjalan seperti sebelum ada WhatsApp."""
    return bool(config.WAHA_URL and config.WAHA_API_KEY and config.WA_HMAC and config.WA_OWNERS)


def active():
    """Terkonfigurasi dan tidak sedang diputus dari web (Putuskan menghentikan baca dan kirim, sesi WAHA tetap)."""
    return configured() and db.meta_get("wa_putus") != "1"


def pengaturan(nama):
    """Sakelar WhatsApp milik pengguna aktif (laporan_harian, pengingat_tagihan)."""
    return db.setelan(nama) == "1"


def verify(raw, signature):
    """HMAC sha512 heksadesimal atas isi mentah; kunci atau tanda tangan kosong selalu ditolak."""
    if not config.WA_HMAC or not signature:
        return False
    want = hmac.new(config.WA_HMAC.encode(), raw, hashlib.sha512).hexdigest().encode()
    return hmac.compare_digest(want, signature.strip().lower().encode())


# ---------- antrean ----------

def _ensure_worker(name, target):
    with _worker_lock:
        worker = _workers.get(name)
        if worker is None or not worker.is_alive():
            worker = threading.Thread(target=target, daemon=True, name=name)
            _workers[name] = worker
            worker.start()


def start_inbox():
    _ensure_worker("wa-inbox", _run_inbox)
    try:
        _inbox_wake.put_nowait(None)
    except queue.Full:
        pass


def enqueue_event(ev):
    """Simpan event sebelum webhook mengakui penerimaan."""
    p = ev.get("payload")
    if ev.get("event") != "message" or ev.get("session") not in (None, config.WAHA_SESSION):
        return True
    if not isinstance(p, dict) or p.get("fromMe") or skip_jid(_bersih(p.get("from"))):
        return True
    mid = short_id(p.get("id"))
    if not mid:
        return True
    try:
        if not active():
            log.info("WhatsApp diputus dari web, event diabaikan")
            return True
        db.inbox_add(mid, json.dumps(ev), time.time())
    except sqlite3.Error as e:
        log.error("simpan kotak masuk WhatsApp gagal (%s)", type(e).__name__)
        return False
    start_inbox()
    return True


def enqueue_job(fn, label):
    """Kirim tautan masuk web tanpa menunggu unduhan, OCR, atau transkripsi dari kotak masuk."""
    try:
        _jobs.put_nowait((fn, label))
    except queue.Full:
        log.error("antrean WhatsApp penuh, %s dilewati", label)
        return False
    _ensure_worker("wa-kirim", _run_jobs)
    return True


def wait_idle():
    """Tunggu sampai antrean kosong (untuk tes)."""
    _inbox_wake.join()
    _jobs.join()


def _worker_error(label, e, diterima_at=None, user_id=db.PEMILIK):
    """diterima_at = detik unix pesan masuk; peringatannya menyebut jam itu, bukan id WAHA. Pesan anggota yang gagal
    diberitahukan ke anggota itu sendiri, bukan ke pemilik."""
    log.error("%s gagal: %s", label, type(e).__name__)
    if not isinstance(e, WahaError):
        from . import report, teks_wa
        nama = type(e).__name__
        if diterima_at and user_id is not None and user_id != db.PEMILIK:
            try:
                if user_id:
                    send_user(user_id, teks_wa.pesan_gagal(datetime.fromtimestamp(diterima_at, config.WIB), nama))
            except (WahaError, ValueError):  # ValueError: baru saja dinonaktifkan
                pass
            return
        if diterima_at:
            teks = teks_wa.pesan_gagal(datetime.fromtimestamp(diterima_at, config.WIB), nama)
        elif label == "tautan masuk web":
            teks = teks_wa.TAUTAN_GAGAL
        else:
            teks = None
        report.alert(f"⚠️ Gufinn: {label} gagal diproses ({nama}).", teks_wa=teks)


def _run_jobs():
    while True:
        fn, label = _jobs.get()
        try:
            fn()
        except Exception as e:
            _worker_error(label, e)
        finally:
            db.close()
            _jobs.task_done()


def _run_inbox():
    while True:
        _inbox_wake.get()
        try:
            _drain_inbox()
        except sqlite3.Error as e:
            log.error("kotak masuk WhatsApp gagal (%s), akan dicoba lagi", type(e).__name__)
            time.sleep(5)
            start_inbox()
        finally:
            db.close()
            _inbox_wake.task_done()


def _drain_inbox():
    con = db.connect()
    con.execute("PRAGMA synchronous=FULL")
    con.execute("PRAGMA secure_delete=ON")
    while row := con.execute("SELECT * FROM wa_inbox ORDER BY id LIMIT 1").fetchone():
        try:
            handle_event(json.loads(row["event"]), row["id"], row["diterima_at"])
        except sqlite3.OperationalError:
            raise
        except Exception as e:
            # Pesan yang gagal ditafsirkan tidak boleh menghalangi pesan sesudahnya.
            con.execute("DELETE FROM wa_inbox WHERE id=?", (row["id"],))
            _worker_error("pesan WhatsApp " + row["pesan_id"], e, row["diterima_at"], _pengirim(row["event"]))


# ---------- membaca payload GOWS ----------

def short_id(value):
    """Id WAHA "true_628xx@c.us_3EB0ABC" (atau di grup "..._3EB0ABC_628yy@lid") → "3EB0ABC"; id polos tetap."""
    if isinstance(value, dict):
        value = value.get("_serialized") or value.get("id") or value.get("ID") or ""
    parts = str(value or "").split("_")
    i = next((n for n, part in enumerate(parts) if "@" in part), -1)
    if i >= 0 and i + 1 < len(parts):
        return parts[i + 1]
    return parts[-1] if parts else ""


def skip_jid(jid):
    """Grup, status, saluran, dan broadcast tidak pernah dilayani."""
    return (not jid or jid.endswith("@g.us") or jid.endswith("@broadcast") or jid.endswith("@newsletter")
            or jid == "status@broadcast")


def msg_time(p):
    """Detik unix dari payload (WAHA kadang memberi milidetik); None kalau tidak ada."""
    try:
        t = float(p.get("timestamp"))
    except (TypeError, ValueError):
        return None
    return t / 1000 if t > 1e12 else t


def _bersih(jid):
    return re.sub(r":\d+@", "@", str(jid or ""))  # SenderAlt bisa membawa kode perangkat: "62xx:12@s.whatsapp.net"


def _digits(jid):
    match = re.fullmatch(r"([0-9]+)@(?:c\.us|s\.whatsapp\.net)", jid)
    return match.group(1) if match else ""


def sender_number(jid, alt=""):
    """Nomor pengirim (digit berawalan kode negara) atau '' kalau belum bisa diketahui."""
    jid = _bersih(jid)
    if jid.endswith("@c.us") or jid.endswith("@s.whatsapp.net"):
        return _digits(jid)
    if not re.fullmatch(r"[0-9]+@lid", jid):
        return ""
    alt = _bersih(alt)
    if alt.endswith("@c.us") or alt.endswith("@s.whatsapp.net"):
        return _digits(alt)
    return lid_number(jid)


def lid_number(lid):
    """Terjemahkan LID lewat cache di meta, lalu GET /api/{session}/lids/{lid}."""
    key = "wa_lid:" + lid
    cached = db.meta_get(key)
    if cached:
        return cached
    if time.monotonic() - _lid_fail.get(lid, -LID_RETRY) < LID_RETRY:
        return ""
    try:
        res = _request("GET", f"/api/{urllib.parse.quote(config.WAHA_SESSION)}/lids/{urllib.parse.quote(lid, safe='')}")
        nomor = _digits(_bersih((res or {}).get("pn") or "")) if isinstance(res, dict) else ""
    except WahaError as e:
        log.warning("terjemah LID gagal: %s", e)
        nomor = ""
    if not nomor:
        _lid_fail[lid] = time.monotonic()
        return ""
    db.meta_set(key, nomor)
    return nomor


def _proto(p):
    m = (p.get("_data") or {}).get("Message") if isinstance(p.get("_data"), dict) else None
    for _ in range(5):
        if not isinstance(m, dict):
            break
        k = next((x for x in WRAP if isinstance(m.get(x), dict) and isinstance(m[x].get("message"), dict)), None)
        if not k:
            break
        m = m[k]["message"]
    return m if isinstance(m, dict) else None


def _ctx(x):
    ci = x.get("contextInfo") if isinstance(x, dict) else None
    ci = ci if isinstance(ci, dict) else {}
    return str(ci.get("stanzaID") or ci.get("stanzaId") or "")


def content(p):
    """Payload → {jenis: teks|gambar|suara|lain, teks, kutip (id pesan yang dibalas), media, detik}."""
    media = p.get("media") if isinstance(p.get("media"), dict) else {}
    mime = str(media.get("mimetype") or "").lower()
    reply = p.get("replyTo") if isinstance(p.get("replyTo"), dict) else {}
    kutip = short_id(reply.get("id")) if reply.get("id") else ""
    body = p.get("body") if isinstance(p.get("body"), str) else ""
    out = {"jenis": "lain", "teks": "", "kutip": kutip, "media": media, "detik": 0}
    m = _proto(p)
    if m:
        if isinstance(m.get("conversation"), str):
            return {**out, "jenis": "teks", "teks": m["conversation"]}
        if isinstance(m.get("extendedTextMessage"), dict):
            x = m["extendedTextMessage"]
            return {**out, "jenis": "teks", "teks": x.get("text") or body, "kutip": _ctx(x) or kutip}
        if isinstance(m.get("imageMessage"), dict):
            x = m["imageMessage"]
            return {**out, "jenis": "gambar", "teks": x.get("caption") or "", "kutip": _ctx(x) or kutip}
        if isinstance(m.get("audioMessage"), dict):
            x = m["audioMessage"]
            return {**out, "jenis": "suara", "kutip": _ctx(x) or kutip, "detik": int(x.get("seconds") or 0)}
        doc = m.get("documentMessage")
        if isinstance(doc, dict) and str(doc.get("mimetype") or mime).startswith("image/") and "webp" not in mime:
            return {**out, "jenis": "gambar", "teks": doc.get("caption") or "", "kutip": _ctx(doc) or kutip}
        return out
    if p.get("hasMedia"):
        if mime.startswith("image/") and "webp" not in mime:
            return {**out, "jenis": "gambar", "teks": body}
        if mime.startswith("audio/"):
            return {**out, "jenis": "suara"}
        return out
    return {**out, "jenis": "teks", "teks": body} if body else out


def _tanpa_handler(pesan):
    log.info("pesan %s diterima, belum ada pengolah", pesan["id"])


handler = _tanpa_handler  # diganti oleh modul chat; dipisah supaya transport bisa diuji sendiri


def _pesan_event(ev, diterima_at):
    if not active():
        log.info("WhatsApp diputus dari web, event diabaikan")
        return
    if ev.get("session") not in (None, config.WAHA_SESSION):
        log.info("event dari sesi lain diabaikan")
        return
    p = ev.get("payload")
    if not isinstance(p, dict) or p.get("fromMe"):
        return
    mid = short_id(p.get("id"))
    jid = str(p.get("from") or "")
    if not mid or skip_jid(_bersih(jid)):
        return
    ts = msg_time(p)
    if ts is None or diterima_at - ts > STALE:
        log.info("pesan %s basi, diabaikan", mid)
        return
    info = (p.get("_data") or {}).get("Info") if isinstance(p.get("_data"), dict) else None
    alt = str(info.get("SenderAlt") or "") if isinstance(info, dict) else ""
    nomor = sender_number(jid, alt)
    user_id = orang.uid_nomor(nomor)
    if user_id is None:  # nomor tak dikenal atau anggota nonaktif: diam
        log.info("pesan %s bukan dari pengguna terdaftar, diabaikan", mid)
        return
    return {"id": mid, "reply_id": str(p.get("id") or ""), "nomor": nomor, "uid": user_id,
            "waktu": datetime.fromtimestamp(min(ts, diterima_at), config.WIB), **content(p)}


def _pengirim(event_json):
    """Id pengguna pengirim event mentah dari kotak masuk, untuk memberi tahu orang yang tepat saat gagal. 0 = nomornya
    terbaca tapi bukan pemilik dan bukan anggota aktif (misalnya baru dinonaktifkan): pemilik tidak diberi tahu.
    None = pengirim tidak terbaca."""
    try:
        p = json.loads(event_json).get("payload") or {}
        info = (p.get("_data") or {}).get("Info") or {}
        nomor = sender_number(str(p.get("from") or ""), str(info.get("SenderAlt") or ""))
        return orang.uid_nomor(nomor) or (0 if nomor else None)
    except Exception:
        return None


def handle_event(ev, inbox_id, diterima_at):
    """Siapkan media di luar transaksi, lalu simpan hasil, klaim, dan hapus isi kotak masuk sekaligus. Semua kerja
    untuk satu pesan berjalan sebagai pengirimnya."""
    pesan = _pesan_event(ev, diterima_at)
    with db.sebagai(pesan["uid"] if pesan else None):
        balasan = []
        apply = None
        if pesan:
            log.info("pesan %s (%s) diproses", pesan["id"], pesan["jenis"])
            pesan["balasan"] = balasan
            apply = handler(pesan)
        with db.write_transaction() as con:
            if not con.execute("DELETE FROM wa_inbox WHERE id=?", (inbox_id,)).rowcount:
                return
            if not pesan or not active() or not db.claim("wa", pesan["id"]):
                return
            if apply:
                apply()
        for kirim in balasan:
            kirim()


def html_ke_wa(text):
    """Teks laporan ber-HTML (gaya Telegram) → format WhatsApp: <b> jadi *, <i> jadi _, <pre> jadi blok ```, tag lain
    dibuang, entitas dikembalikan. Tanda pisah panjang jadi titik dua, rentang angka memakai tanda hubung biasa, dan
    baris perintah khusus Telegram dibuang."""
    s = re.sub(r"<pre>(.*?)</pre>", lambda m: "```" + m.group(1) + "```", text, flags=re.S)
    s = re.sub(r"</?b>", "*", s)
    s = re.sub(r"</?i>", "_", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    s = re.sub(r"(?<=\d)\s*[–—]\s*(?=\d)", "-", s)
    s = re.sub(r"\s*[—–]\s*", ": ", s)
    s = "\n".join(line for line in s.split("\n") if "/budgetbaru" not in line)
    return s.replace("Finn Finn", "Gufinn").strip()


# ---------- klien WAHA ----------

def _request(method, path, body=None, timeout=15):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"X-Api-Key": config.WAHA_API_KEY, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(config.WAHA_URL + path, data=data, method=method, headers=headers)
    try:
        response = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        e.close()
        error = WahaBelumTerkirim if 400 <= e.code < 600 else WahaError
        raise error(f"WAHA HTTP {e.code}") from None
    except (OSError, http.client.HTTPException) as e:
        sebab = e.reason if isinstance(e, urllib.error.URLError) else e
        error = WahaBelumTerkirim if isinstance(sebab, (ConnectionRefusedError, socket.gaierror)) else WahaError
        raise error(f"WAHA tidak terjangkau ({type(sebab).__name__})") from None
    try:
        with response as r:
            raw = r.read(BODY_MAX)
    except (OSError, http.client.HTTPException) as e:
        raise WahaError(f"jawaban WAHA gagal dibaca ({type(e).__name__})") from None
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


def _throttle():
    """Paling banyak SEND_PER_MIN kiriman per 60 detik; kiriman berikutnya menunggu giliran."""
    with _send_lock:
        now = time.monotonic()
        while _sent and now - _sent[0] >= 60:
            _sent.popleft()
        if len(_sent) >= SEND_PER_MIN:
            wait = 60 - (now - _sent[0])
            log.warning("batas kirim WhatsApp tercapai, menunggu %.0f detik", wait)
            time.sleep(max(0, wait))
            _sent.popleft()
        _sent.append(time.monotonic())


def _sent_id(res):
    if not isinstance(res, dict):
        return ""
    value = res.get("id")
    if not value and isinstance(res.get("key"), dict):
        value = res["key"].get("id") or res["key"].get("ID")
    return short_id(value) if value else ""


def send_text(nomor, text, reply_to=None, *, wajib=False):
    """Kirim teks; → id pendek pesan terkirim ('' kalau WAHA tidak menyebutnya). Hanya ke pemilik dan anggota aktif."""
    if not orang.boleh_dikirimi(nomor):
        raise ValueError("kirim WhatsApp hanya ke nomor pemilik atau anggota aktif")
    siap = active()
    if siap:
        _throttle()
    if not siap or not active():
        if wajib:
            raise WaNonaktif("WhatsApp sedang dijeda.")
        log.info("WhatsApp diputus, kiriman dilewati")
        return ""
    body = {"session": config.WAHA_SESSION, "chatId": f"{nomor}@c.us", "text": text, "linkPreview": False}
    if reply_to:
        try:
            return _sent_id(_request("POST", "/api/sendText", {**body, "reply_to": reply_to}))
        except WahaBelumTerkirim as e:  # kutipan bisa ditolak engine; coba tanpa kutipan kalau pasti gagal
            log.warning("kirim dengan kutipan gagal (%s), kirim tanpa kutipan", e)
            if not active():
                if wajib:
                    raise WaNonaktif("WhatsApp sedang dijeda.")
                return ""
    return _sent_id(_request("POST", "/api/sendText", body))


def send_owners(text):
    """Kirim ke tiap pemilik. Ulangan hanya aman kalau semua kiriman pasti gagal."""
    global _send_error_at
    errs = []
    db.setelan_set("wa_pilih", "", db.PEMILIK)  # laporan atau pengingat: daftar kategori tidak lagi jadi pesan terakhir
    owners = dict.fromkeys(config.WA_OWNERS)
    for nomor in owners:
        try:
            send_text(nomor, text, wajib=True)
        except WahaError as e:
            errs.append(e)
    error = next((e for e in errs if not isinstance(e, WaNonaktif)), None)
    if error:
        with _send_error_lock:
            now = time.monotonic()
            if _send_error_at is None or now - _send_error_at >= 600:
                log.error("kirim WhatsApp ke pemilik gagal (%s)", error)
                _send_error_at = now
    if errs and len(errs) == len(owners):
        raise next((e for e in errs if not isinstance(e, WahaBelumTerkirim)), errs[0])


def send_user(user_id, text):
    """Kirim ke satu orang (pemilik: semua nomornya). Galat sama seperti send_owners."""
    if user_id == db.PEMILIK:
        return send_owners(text)
    nomor = orang.nomor_pengguna(user_id)
    if not nomor:
        raise WaNonaktif("orang ini tidak aktif")
    db.setelan_set("wa_pilih", "", user_id)
    send_text(nomor[0], text, wajib=True)


def download_media(url, max_bytes=None):
    """Unduh berkas media WAHA. Host diganti WAHA_URL (URL bawaan WAHA berisi localhost), hanya jalur /api/files/."""
    max_bytes = max_bytes or MEDIA_MAX
    parts = urllib.parse.urlsplit(str(url or ""))
    if not parts.path.startswith("/api/files/") or ".." in parts.path:
        raise ValueError("alamat media tidak dikenal")
    base = urllib.parse.urlsplit(config.WAHA_URL)
    target = urllib.parse.urlunsplit((base.scheme, base.netloc, base.path.rstrip("/") + parts.path, parts.query, ""))
    req = urllib.request.Request(target, headers={"X-Api-Key": config.WAHA_API_KEY})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            size = r.headers.get("Content-Length")
            if size and size.isdigit() and int(size) > max_bytes:
                raise ValueError("media terlalu besar")
            data = r.read(max_bytes + 1)
    except urllib.error.HTTPError as e:
        e.close()
        raise WahaError(f"WAHA HTTP {e.code}") from None
    except (urllib.error.URLError, OSError) as e:
        raise WahaError(f"media tidak terjangkau ({type(e).__name__})") from None
    if len(data) > max_bytes:
        raise ValueError("media terlalu besar")
    return data


def session_status():
    """Status sesi WAHA untuk panel web → {status, nomor} (nomor Gufinn utuh, disamarkan oleh pemanggil)."""
    try:
        res = _request("GET", "/api/sessions/" + urllib.parse.quote(config.WAHA_SESSION), timeout=4)
    except WahaError as e:
        log.warning("status sesi WhatsApp: %s", e)
        return {"status": "TIDAK_TERJANGKAU", "nomor": ""}
    me = res.get("me") if isinstance(res, dict) and isinstance(res.get("me"), dict) else {}
    return {"status": str(res.get("status") or "") if isinstance(res, dict) else "", "nomor": _digits(_bersih(me.get("id") or ""))}


def panel():
    siap = configured()
    sesi = session_status() if siap else {"status": "", "nomor": ""}
    nomor = sesi["nomor"]
    return {
        "tersedia": siap,
        "aktif": active(),
        "status": sesi["status"],
        "nomor": "•••• " + nomor[-4:] if len(nomor) > 4 else "",
        **{nama: pengaturan(nama) for nama in PENGATURAN},
    }
