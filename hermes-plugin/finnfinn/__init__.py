"""Gufinn tools for Hermes: owner-only (locked in the gatekeeper, not by role).

Gufinn serves several people; this plugin only ever reads and writes the owner's rows (users.peran = 'pemilik').

Reads/writes the same SQLite file Gufinn uses. Kept intentionally
separate from the finnfinn/ package (different Python version, different
process) — plain sqlite3, mirroring its schema rather than importing it.
"""
import datetime as dt
import json
import os
import sqlite3
import zoneinfo

DB = os.environ.get("FINNFINN_DB", "/var/lib/docker/volumes/ovs1vlewapmz89nwkxiaismb-finnfinn-data/_data/finnfinn.db")
WIB = zoneinfo.ZoneInfo("Asia/Jakarta")
PERIODE = ("hari_ini", "kemarin", "minggu_ini", "bulan_ini", "bulan_lalu", "tahun_ini")


def _connect():
    con = sqlite3.connect(DB, timeout=5, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=5000")
    return con


def _kolom(con):
    return {r["name"] for r in con.execute("PRAGMA table_info(transactions)")}


def _hidup(con):
    """Saringan baris Sampah dan pemilik. Bagian yang kolomnya belum ada (database lama) dilewati."""
    return (" AND deleted_at IS NULL" if "deleted_at" in _kolom(con) else "") + _milik(con)


def _pemilik(con):
    """Id pengguna pemilik, atau None untuk database dari sebelum ada banyak orang (semua barisnya milik pemilik)."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone():
        return None
    row = con.execute("SELECT id FROM users WHERE peran='pemilik'").fetchone()
    return int(row["id"]) if row else -1  # tabel ada tanpa pemilik: jangan cocokkan baris siapa pun


def _milik(con):
    owner = _pemilik(con)
    return "" if owner is None or "user_id" not in _kolom(con) else f" AND user_id = {owner}"


def _kategori_pemilik(con):
    """Kategori bawaan (dikelola pemilik). Kategori tambahan anggota tidak pernah terlihat."""
    kolom = {r["name"] for r in con.execute("PRAGMA table_info(categories)")}
    return " AND user_id IS NULL" if "user_id" in kolom else ""


def _range(periode):
    t = dt.datetime.now(WIB).date()
    if periode == "hari_ini":
        return t, t
    if periode == "kemarin":
        y = t - dt.timedelta(1)
        return y, y
    if periode == "minggu_ini":
        return t - dt.timedelta(t.weekday()), t
    if periode == "bulan_ini":
        return t.replace(day=1), t
    if periode == "bulan_lalu":
        akhir_lalu = t.replace(day=1) - dt.timedelta(1)
        return akhir_lalu.replace(day=1), akhir_lalu
    return t.replace(month=1, day=1), t  # tahun_ini (default)


def finnfinn_ringkasan(args, **_):
    a, b = _range(args.get("periode", "minggu_ini"))
    kat = (args.get("kategori") or "").strip()
    con = _connect()
    try:
        hidup = _hidup(con)
        q = "SELECT jenis,kategori,subkategori,SUM(jumlah) jumlah,COUNT(*) n FROM transactions WHERE tanggal BETWEEN ? AND ?" + hidup
        p = [a.isoformat(), b.isoformat()]
        if kat:
            q += " AND kategori LIKE ?"
            p.append(f"%{kat}%")
        rows = [dict(r) for r in con.execute(q + " GROUP BY 1,2,3 ORDER BY jumlah DESC", p)]
        tx = []
        if args.get("detail"):
            tq = ("SELECT id,tanggal,waktu,jenis,jumlah,kategori,subkategori,catatan FROM transactions "
                  "WHERE tanggal BETWEEN ? AND ?" + hidup)
            tp = [a.isoformat(), b.isoformat()]
            if kat:
                tq += " AND kategori LIKE ?"
                tp.append(f"%{kat}%")
            tx = [dict(r) for r in con.execute(tq + " ORDER BY tanggal DESC, waktu DESC, id DESC LIMIT 50", tp)]
    finally:
        con.close()
    masuk = sum(r["jumlah"] for r in rows if r["jenis"] == "masuk")
    keluar = sum(r["jumlah"] for r in rows if r["jenis"] == "keluar")
    out = {"periode": [a.isoformat(), b.isoformat()], "masuk": masuk, "keluar": keluar, "sisa": masuk - keluar, "rincian": rows}
    if tx:
        out["transaksi"] = tx
    return json.dumps(out, ensure_ascii=False)


def finnfinn_daftar_transaksi(args, **_):
    kat = (args.get("kategori") or "").strip()
    jenis = args.get("jenis")
    periode = args.get("periode")
    limit = max(1, min(int(args.get("limit") or 20), 200))
    q, p = "", []
    if periode in PERIODE:
        a, b = _range(periode)
        q += " AND tanggal BETWEEN ? AND ?"
        p += [a.isoformat(), b.isoformat()]
    if kat:
        q += " AND kategori LIKE ?"
        p.append(f"%{kat}%")
    if jenis in ("masuk", "keluar"):
        q += " AND jenis = ?"
        p.append(jenis)
    con = _connect()
    try:
        q = ("SELECT id,tanggal,waktu,jenis,jumlah,kategori,subkategori,catatan,sumber FROM transactions WHERE 1=1"
             + _hidup(con) + q)
        rows = [dict(r) for r in con.execute(q + " ORDER BY tanggal DESC, waktu DESC, id DESC LIMIT ?", p + [limit])]
    finally:
        con.close()
    return json.dumps({"n": len(rows), "transaksi": rows}, ensure_ascii=False)


def finnfinn_ubah_kategori(args, **_):
    tx_id = args.get("transaksi_id")
    kategori, sub = (args.get("kategori") or "").strip(), (args.get("subkategori") or "").strip()
    if not isinstance(tx_id, int) or not kategori or not sub:
        return json.dumps({"ok": False, "error": "transaksi_id, kategori, subkategori wajib diisi"})
    con = _connect()
    try:
        hidup = _hidup(con)
        tx = con.execute("SELECT * FROM transactions WHERE id=?" + hidup, (tx_id,)).fetchone()
        if not tx:
            ada = con.execute("SELECT 1 FROM transactions WHERE id=?" + _milik(con), (tx_id,)).fetchone()
            return json.dumps({"ok": False, "error": "transaksi ada di Sampah, pulihkan dulu di web" if ada
                               else "transaksi tidak ditemukan"})
        leaf = con.execute("SELECT 1 FROM categories WHERE jenis=? AND kategori=? AND subkategori=? AND aktif=1"
                           + _kategori_pemilik(con), (tx["jenis"], kategori, sub)).fetchone()
        if not leaf:
            return json.dumps({"ok": False, "error": f"kategori '{kategori} › {sub}' tidak ada untuk jenis {tx['jenis']}"})
        con.execute("UPDATE transactions SET kategori=?, subkategori=?, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') "
                    "WHERE id=?" + hidup, (kategori, sub, tx_id))
        row = dict(con.execute("SELECT * FROM transactions WHERE id=?", (tx_id,)).fetchone())
    finally:
        con.close()
    return json.dumps({"ok": True, "transaksi": row}, ensure_ascii=False)


def finnfinn_kategori(args, **_):
    """Valid (jenis, kategori, subkategori) leaves — call before finnfinn_catat_transaksi/finnfinn_ubah_kategori
    if unsure, rather than guessing a category name."""
    jenis = args.get("jenis")
    q = "SELECT jenis,kategori,subkategori FROM categories WHERE aktif=1"
    p = []
    if jenis in ("masuk", "keluar"):
        q += " AND jenis=?"
        p.append(jenis)
    con = _connect()
    try:
        q += _kategori_pemilik(con)
        rows = [dict(r) for r in con.execute(q + " ORDER BY jenis, urutan", p)]
    finally:
        con.close()
    return json.dumps({"kategori": rows}, ensure_ascii=False)


def finnfinn_catat_transaksi(args, **_):
    """Record a new transaction directly — the primary path when Hermes reads a receipt photo itself."""
    jenis = args.get("jenis")
    jumlah = args.get("jumlah")
    kategori, sub = (args.get("kategori") or "").strip(), (args.get("subkategori") or "").strip()
    catatan = (args.get("catatan") or "").strip()[:80]
    sekarang = dt.datetime.now(WIB)
    tanggal = args.get("tanggal") or sekarang.date().isoformat()
    # tanggal lampau tanpa jam: jangan diisi jam sekarang
    waktu = args.get("waktu") or (sekarang.strftime("%H:%M") if tanggal == sekarang.date().isoformat() else "")
    if jenis not in ("masuk", "keluar"):
        return json.dumps({"ok": False, "error": "jenis harus 'masuk' atau 'keluar'"})
    if not isinstance(jumlah, int) or not 1 <= jumlah <= 100_000_000_000:
        return json.dumps({"ok": False, "error": "jumlah harus bilangan bulat rupiah, 1 - 100.000.000.000"})
    if not kategori or not sub:
        return json.dumps({"ok": False, "error": "kategori dan subkategori wajib diisi (cek finnfinn_kategori)"})
    try:
        dt.date.fromisoformat(tanggal)
    except ValueError:
        return json.dumps({"ok": False, "error": "tanggal harus format YYYY-MM-DD"})
    con = _connect()
    try:
        leaf = con.execute("SELECT 1 FROM categories WHERE jenis=? AND kategori=? AND subkategori=? AND aktif=1"
                           + _kategori_pemilik(con), (jenis, kategori, sub)).fetchone()
        if not leaf:
            return json.dumps({"ok": False, "error": f"kategori '{kategori} › {sub}' tidak ada untuk jenis {jenis}. "
                                                       "Cek daftar valid dengan finnfinn_kategori."})
        owner = _pemilik(con)
        kolom = ["jenis", "jumlah", "kategori", "subkategori", "catatan", "tanggal", "waktu", "sumber"]
        nilai = [jenis, jumlah, kategori, sub, catatan, tanggal, waktu, "struk"]
        if owner is not None and "user_id" in _kolom(con):
            kolom.append("user_id")
            nilai.append(owner)
        con.execute("BEGIN IMMEDIATE")
        cur = con.execute(f"INSERT INTO transactions ({','.join(kolom)}) VALUES ({','.join('?' * len(kolom))})", nilai)
        if jenis == "masuk" and owner is not None and con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='notifikasi'").fetchone():
            # Gufinn mengirim kabar pemasukan ini ke WhatsApp dan push pemilik (sekali), sesuai sakelarnya.
            con.execute("INSERT OR IGNORE INTO notifikasi (user_id, jenis, kunci, data) VALUES (?, 'pemasukan', ?, ?)",
                        (owner, f"tx:{cur.lastrowid}", json.dumps({"tx": cur.lastrowid, "asal": "hermes"})))
        con.execute("COMMIT")
        row = dict(con.execute("SELECT * FROM transactions WHERE id=?", (cur.lastrowid,)).fetchone())
    finally:
        con.close()
    return json.dumps({"ok": True, "transaksi": row}, ensure_ascii=False)


def finnfinn_hapus_transaksi(args, **_):
    tx_id = args.get("transaksi_id")
    if not isinstance(tx_id, int):
        return json.dumps({"ok": False, "error": "transaksi_id wajib diisi"})
    con = _connect()
    try:
        if "deleted_at" not in _kolom(con):
            return json.dumps({"ok": False, "error": "database Gufinn belum diperbarui, hapus lewat web"})
        # format waktu sama dengan db.delete_tx supaya pulihkan, daftar, dan bersihkan Sampah tetap benar
        cur = con.execute("UPDATE transactions SET deleted_at=datetime('now') WHERE id=? AND deleted_at IS NULL"
                          + _milik(con), (tx_id,))
        if cur.rowcount != 1:
            return json.dumps({"ok": False, "error": "transaksi tidak ditemukan atau sudah di Sampah"})
        row = dict(con.execute("SELECT * FROM transactions WHERE id=?", (tx_id,)).fetchone())
    finally:
        con.close()
    return json.dumps({"ok": True, "dipindah_ke_sampah": row, "catatan": "bisa dipulihkan 30 hari dari Sampah di web"},
                      ensure_ascii=False)


_PERIODE_PROP = {"type": "string", "enum": list(PERIODE)}

RINGKASAN_SCHEMA = {
    "name": "finnfinn_ringkasan",
    "description": ("Ringkasan pemasukan/pengeluaran pribadi Owner dari Gufinn (rupiah), opsional difilter per "
                     "kategori. Untuk pertanyaan seperti 'berapa pengeluaran minggu ini' atau 'pengeluaran kategori "
                     "makanan bulan ini'. Hanya membaca."),
    "parameters": {"type": "object", "properties": {
        "periode": _PERIODE_PROP,
        "kategori": {"type": "string", "description": "filter nama kategori (opsional, partial match)"},
        "detail": {"type": "boolean", "description": "sertakan sampai 50 transaksi terakhir yang cocok"}}, "required": []}}

DAFTAR_SCHEMA = {
    "name": "finnfinn_daftar_transaksi",
    "description": ("Daftar/index transaksi Gufinn, bisa difilter kategori/jenis/periode. Untuk 'tampilkan "
                     "transaksi kategori X', 'cari transaksi Y minggu ini'. Hanya membaca."),
    "parameters": {"type": "object", "properties": {
        "kategori": {"type": "string", "description": "filter nama kategori (partial match, opsional)"},
        "jenis": {"type": "string", "enum": ["masuk", "keluar"]},
        "periode": {**_PERIODE_PROP, "description": "opsional, kosongkan untuk semua waktu"},
        "limit": {"type": "integer", "description": "maks jumlah baris, default 20, maks 200"}}, "required": []}}

UBAH_SCHEMA = {
    "name": "finnfinn_ubah_kategori",
    "description": ("Ubah kategori/subkategori satu transaksi Gufinn yang salah catat. Perlu transaksi_id "
                     "(dari finnfinn_daftar_transaksi atau finnfinn_ringkasan dengan detail=true)."),
    "parameters": {"type": "object", "properties": {
        "transaksi_id": {"type": "integer"},
        "kategori": {"type": "string"},
        "subkategori": {"type": "string"}}, "required": ["transaksi_id", "kategori", "subkategori"]}}

HAPUS_SCHEMA = {
    "name": "finnfinn_hapus_transaksi",
    "description": "Pindahkan satu transaksi ke Sampah (bisa dipulihkan 30 hari dari web). Perlu transaksi_id.",
    "parameters": {"type": "object", "properties": {"transaksi_id": {"type": "integer"}}, "required": ["transaksi_id"]}}

KATEGORI_SCHEMA = {
    "name": "finnfinn_kategori",
    "description": "Daftar kategori/subkategori Gufinn yang valid. Panggil ini dulu kalau ragu sebelum "
                    "finnfinn_catat_transaksi/finnfinn_ubah_kategori, jangan menebak nama kategori.",
    "parameters": {"type": "object", "properties": {"jenis": {"type": "string", "enum": ["masuk", "keluar"]}}, "required": []}}

CATAT_SCHEMA = {
    "name": "finnfinn_catat_transaksi",
    "description": ("Catat transaksi baru di Gufinn, dipakai terutama saat Owner mengirim foto struk langsung ke "
                     "Hermes: baca strukanya sendiri (jenis pemasukan/pengeluaran, nominal, tanggal kalau kelihatan), "
                     "cek kategori valid dengan finnfinn_kategori kalau ragu, lalu panggil tool ini. Juga bisa dipakai "
                     "untuk transaksi yang disebutkan lewat teks biasa."),
    "parameters": {"type": "object", "properties": {
        "jenis": {"type": "string", "enum": ["masuk", "keluar"]},
        "jumlah": {"type": "integer", "description": "nominal rupiah, bilangan bulat positif"},
        "kategori": {"type": "string"},
        "subkategori": {"type": "string"},
        "catatan": {"type": "string", "description": "nama toko/keterangan singkat, maks 80 karakter"},
        "tanggal": {"type": "string", "description": "YYYY-MM-DD, opsional (default hari ini WIB)"},
        "waktu": {"type": "string", "description": "HH:MM, opsional (default sekarang WIB)"}},
        "required": ["jenis", "jumlah", "kategori", "subkategori"]}}

_TOOLS = (
    ("finnfinn_ringkasan", RINGKASAN_SCHEMA, finnfinn_ringkasan, "💸"),
    ("finnfinn_daftar_transaksi", DAFTAR_SCHEMA, finnfinn_daftar_transaksi, "📋"),
    ("finnfinn_ubah_kategori", UBAH_SCHEMA, finnfinn_ubah_kategori, "✏️"),
    ("finnfinn_hapus_transaksi", HAPUS_SCHEMA, finnfinn_hapus_transaksi, "🗑️"),
    ("finnfinn_kategori", KATEGORI_SCHEMA, finnfinn_kategori, "🏷️"),
    ("finnfinn_catat_transaksi", CATAT_SCHEMA, finnfinn_catat_transaksi, "📸"),
)


def register(ctx):
    for name, schema, handler, emoji in _TOOLS:
        ctx.register_tool(name=name, toolset="finnfinn", schema=schema, handler=handler,
                          check_fn=lambda: os.path.exists(DB), description=schema["description"], emoji=emoji)
