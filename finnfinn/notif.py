"""Satu titik kejadian notifikasi untuk semua saluran.

catat() mencatat kejadian sekali per (orang, jenis, kunci) lalu membuat satu baris kirim untuk tiap saluran yang
dinyalakan orang itu. proses() (dipanggil loop push tiap 15 detik) mengirim baris yang masih antre. Aplikasi iPhone
nanti cukup ditambahkan sebagai saluran "aplikasi" di SALURAN, JENIS, dan _KIRIM.

Log hanya berisi id kejadian, jenis, dan saluran. Nominal dan isi pesan tidak pernah ditulis ke log.
"""
import json
import logging
from datetime import datetime

from . import config, db, push, receivables, teks_wa, wa

log = logging.getLogger("finnfinn.notif")
SALURAN = ("whatsapp", "push")
# Saluran yang tersedia per jenis dan nilai bawaannya.
JENIS = {
    "pemasukan": {"whatsapp": True, "push": True},
    "pengeluaran": {"push": True},
    "piutang": {"whatsapp": False, "push": True},
    "draf": {"whatsapp": False, "push": True},
}
PUSH_KIND = {"pemasukan": "income", "pengeluaran": "expense", "piutang": "due", "draf": "draft"}
PERCOBAAN_MAKS = 3
WA_PER_HARI = 30  # per orang, di luar balasan chat; menjaga nomor Gufinn dari pola kirim massal
BASI = "-1 day"  # yang belum terkirim lewat dari sehari tidak dikirim lagi


def _kunci_setelan(jenis, saluran):
    if (jenis, saluran) == ("piutang", "whatsapp"):
        return "pengingat_tagihan"  # sakelar lama di panel WhatsApp, tetap satu tempat
    return f"notif_{jenis}_{saluran}"


def ada(jenis, saluran):
    return isinstance(jenis, str) and isinstance(saluran, str) and saluran in SALURAN and saluran in JENIS.get(jenis, {})


def nyala(jenis, saluran, user_id=None):
    if not ada(jenis, saluran):
        return False
    v = db.setelan(_kunci_setelan(jenis, saluran), None, user_id)
    return JENIS[jenis][saluran] if v is None else v == "1"


def set_nyala(jenis, saluran, on):
    db.setelan_set(_kunci_setelan(jenis, saluran), "1" if on else "0")


def pengaturan():
    return {jenis: {s: nyala(jenis, s) for s in SALURAN if s in saluran} for jenis, saluran in JENIS.items()}


def _saluran(user_id, jenis, kecuali=()):
    return [s for s in SALURAN if s not in kecuali and nyala(jenis, s, user_id)
            and not (s == "whatsapp" and not wa.configured()) and not (s == "push" and not push.enabled())]


def _perluas(con, nid, user_id, jenis, kecuali=()):
    for s in _saluran(user_id, jenis, kecuali):
        con.execute("INSERT OR IGNORE INTO notifikasi_kirim (notifikasi_id, saluran) VALUES (?,?)", (nid, s))
    con.execute("UPDATE notifikasi SET diperluas_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id=?", (nid,))


def catat(jenis, kunci, data=None, *, kecuali=(), sekali=False):
    """Kejadian untuk pengguna aktif. Memanggil lagi dengan kunci sama tidak membuat kejadian baru, hanya menambah
    saluran yang baru dinyalakan (dan tidak mengirim ulang saluran yang sudah ada). sekali=True (kejadian transaksi):
    tidak dicatat kalau tidak ada saluran yang nyala. → id kejadian atau None."""
    u = db.uid()
    if sekali and not _saluran(u, jenis, kecuali):
        return None
    con = db.connect()
    con.execute("SAVEPOINT notif")
    try:
        nid = con.execute(
            "INSERT INTO notifikasi (user_id, jenis, kunci, data) VALUES (?,?,?,?) "
            "ON CONFLICT (user_id, jenis, kunci) DO UPDATE SET kunci=excluded.kunci RETURNING id",
            (u, jenis, kunci, json.dumps(data or {}))).fetchone()[0]
        _perluas(con, nid, u, jenis, kecuali)
    except BaseException:
        con.execute("ROLLBACK TO notif")
        raise
    finally:
        con.execute("RELEASE notif")
    return nid


# ---------- pengirim per saluran (dijalankan sebagai pemilik kejadian) ----------

def _teks_wa(r, data, hari_ini):
    """→ teks WhatsApp, atau None kalau kejadiannya sudah tidak relevan."""
    if r["jenis"] == "pemasukan":
        tx = db.get_tx(data.get("tx"))
        return teks_wa.pemasukan_dicatat(tx, hari_ini, data.get("asal", "")) if tx and tx["jenis"] == "masuk" else None
    if r["jenis"] == "piutang":
        tanggal = r["kunci"]
        semua = [x for x in receivables.list_all() if x["due_date"] and x["amount"] > x["paid"]]
        jatuh = [x for x in semua if x["due_date"] == tanggal]
        if not jatuh:
            return None
        return teks_wa.piutang_jatuh_tempo(jatuh, sum(x["due_date"] < tanggal for x in semua),
                                           f"{config.GUFINN_ORIGIN}{push.PAYLOADS['due'][2]}")
    if r["jenis"] == "draf":
        n = len(db.list_drafts())
        return teks_wa.draf_menunggu(n) if n else None
    return None


def _kirim_wa(con, r, data, hari_ini):
    if not wa.active():
        return "antre"  # dijeda: tunggu, dan kedaluwarsa sendiri sesudah sehari
    terkirim = con.execute(
        "SELECT COUNT(*) FROM notifikasi_kirim k JOIN notifikasi n ON n.id = k.notifikasi_id WHERE n.user_id=? "
        "AND k.saluran='whatsapp' AND k.status='terkirim' AND k.diproses_at >= datetime('now','-1 day')",
        (r["user_id"],)).fetchone()[0]
    if terkirim >= WA_PER_HARI:
        return "lewati"
    teks = _teks_wa(r, data, hari_ini)
    if teks is None:
        return "lewati"
    try:
        wa.send_user(r["user_id"], teks)
    except wa.WaNonaktif:
        return "antre"
    except wa.WahaBelumTerkirim:
        return "gagal" if r["percobaan"] + 1 >= PERCOBAAN_MAKS else "antre"
    except wa.WahaError:
        return "gagal"  # mungkin sudah terkirim: jangan diulang supaya tidak dobel
    return "terkirim"


def _kirim_push(con, r, data, hari_ini):
    if not push.enabled():
        return "lewati"
    devices = list(con.execute("SELECT * FROM push_devices WHERE user_id=? ORDER BY created_at LIMIT ?",
                               (r["user_id"], push.PERANGKAT_MAKS)))
    if not devices:
        return "lewati"
    hasil = [push.send(d, PUSH_KIND[r["jenis"]]) for d in devices]
    return "terkirim" if any(hasil) else "gagal"


_KIRIM = {"whatsapp": _kirim_wa, "push": _kirim_push}


def bersihkan():
    """Kejadian lebih dari 30 hari dibuang bersama baris kirimnya (semua orang)."""
    con = db.connect()
    lama = "SELECT id FROM notifikasi WHERE dibuat_at < strftime('%Y-%m-%dT%H:%M:%SZ','now','-30 days')"
    con.execute(f"DELETE FROM notifikasi_kirim WHERE notifikasi_id IN ({lama})")
    con.execute(f"DELETE FROM notifikasi WHERE id IN ({lama})")


def proses(sekarang=None, batas=20):
    """Kirim baris yang antre, paling banyak `batas` per panggilan."""
    hari_ini = (sekarang or datetime.now(config.WIB)).date()
    con = db.connect()
    aktif = {r["id"] for r in db.daftar_pengguna() if r["aktif"]}
    # Kejadian dari proses lain (plugin Hermes) belum punya baris kirim.
    for r in list(con.execute("SELECT id, user_id, jenis FROM notifikasi WHERE diperluas_at IS NULL LIMIT 50")):
        if r["jenis"] in JENIS and r["user_id"] in aktif:
            _perluas(con, r["id"], r["user_id"], r["jenis"])
        else:
            con.execute("UPDATE notifikasi SET diperluas_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id=?", (r["id"],))
    con.execute("UPDATE notifikasi_kirim SET status='lewati', diproses_at=datetime('now') WHERE status='antre' AND "
                f"notifikasi_id IN (SELECT id FROM notifikasi WHERE dibuat_at < strftime('%Y-%m-%dT%H:%M:%SZ','now','{BASI}'))")
    antre = list(con.execute(
        "SELECT k.notifikasi_id, k.saluran, k.percobaan, n.user_id, n.jenis, n.kunci, n.data FROM notifikasi_kirim k "
        "JOIN notifikasi n ON n.id = k.notifikasi_id WHERE k.status='antre' ORDER BY n.id, k.saluran LIMIT ?", (batas,)))
    for r in antre:
        if r["user_id"] not in aktif:
            status = "lewati"
        elif not con.execute("UPDATE notifikasi_kirim SET status='gagal', diproses_at=datetime('now') "
                             "WHERE notifikasi_id=? AND saluran=? AND status='antre'",
                             (r["notifikasi_id"], r["saluran"])).rowcount:
            continue  # sudah diambil pemroses lain
        else:
            # Ditandai gagal SEBELUM dikirim: kalau proses mati di tengah kiriman, sesudah restart baris ini tidak
            # dikirim ulang (lebih baik satu kabar hilang daripada dobel). Status akhirnya ditulis di bawah.
            try:
                data = json.loads(r["data"]) if r["data"] else {}
            except ValueError:
                data = {}
            try:
                with db.sebagai(r["user_id"]):
                    status = _KIRIM[r["saluran"]](con, r, data, hari_ini)
            except Exception as e:  # satu baris rusak tidak boleh menahan kiriman orang lain
                log.error("notifikasi %s lewat %s gagal: %s", r["notifikasi_id"], r["saluran"], type(e).__name__)
                status = "gagal"
        con.execute("UPDATE notifikasi_kirim SET status=?, percobaan=percobaan + ?, diproses_at=datetime('now') "
                    "WHERE notifikasi_id=? AND saluran=?",
                    (status, 0 if status == "antre" and r["saluran"] == "whatsapp" and not wa.active() else 1,
                     r["notifikasi_id"], r["saluran"]))
        if status != "antre":
            log.info("notifikasi %s %s lewat %s: %s", r["notifikasi_id"], r["jenis"], r["saluran"], status)
