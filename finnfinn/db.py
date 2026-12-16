import os
import sqlite3
import time
import threading
from contextlib import contextmanager

_local = threading.local()
_path = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS categories (
  id          INTEGER PRIMARY KEY,
  jenis       TEXT NOT NULL CHECK (jenis IN ('masuk','keluar')),
  kategori    TEXT NOT NULL,
  subkategori TEXT NOT NULL,
  ikon        TEXT NOT NULL DEFAULT 'category',
  urutan      INTEGER NOT NULL DEFAULT 0,
  aktif       INTEGER NOT NULL DEFAULT 1,
  UNIQUE (jenis, kategori, subkategori)
);
CREATE TABLE IF NOT EXISTS transactions (
  id          INTEGER PRIMARY KEY,
  jenis       TEXT NOT NULL CHECK (jenis IN ('masuk','keluar')),
  jumlah      INTEGER NOT NULL CHECK (jumlah > 0),
  kategori    TEXT NOT NULL,
  subkategori TEXT NOT NULL,
  catatan     TEXT NOT NULL DEFAULT '',
  tanggal     TEXT NOT NULL,
  waktu       TEXT NOT NULL DEFAULT '',
  sumber      TEXT NOT NULL DEFAULT 'teks' CHECK (sumber IN ('teks','struk','app')),
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  updated_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_tx_tanggal       ON transactions (tanggal, waktu);
CREATE INDEX IF NOT EXISTS idx_tx_jenis_tanggal ON transactions (jenis, tanggal);
CREATE TABLE IF NOT EXISTS guests (
  tg_id       INTEGER PRIMARY KEY,
  remind      INTEGER NOT NULL DEFAULT 0,
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE TABLE IF NOT EXISTS sent_reports (
  kind        TEXT NOT NULL,
  period_key  TEXT NOT NULL,
  sent_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  PRIMARY KEY (kind, period_key)
);
CREATE TABLE IF NOT EXISTS receivables (
  id INTEGER PRIMARY KEY,
  request_id TEXT NOT NULL UNIQUE,
  debtor TEXT NOT NULL,
  amount INTEGER NOT NULL CHECK(amount > 0),
  due_date TEXT,
  note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS receivable_payments (
  request_id TEXT PRIMARY KEY,
  receivable_id INTEGER NOT NULL REFERENCES receivables(id),
  amount INTEGER NOT NULL CHECK(amount > 0),
  paid_on TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_receivable_payment ON receivable_payments(receivable_id);
CREATE TABLE IF NOT EXISTS push_devices (
  endpoint TEXT PRIMARY KEY,
  p256dh TEXT NOT NULL,
  auth TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS push_pending (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS web_sessions (
  token_hash  TEXT PRIMARY KEY,
  expires_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS wa_login_tokens (
  token_hash  TEXT PRIMARY KEY,
  expires_at  INTEGER NOT NULL,
  used_at     INTEGER
);
CREATE TABLE IF NOT EXISTS wa_inbox (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  pesan_id    TEXT NOT NULL UNIQUE,
  event       TEXT NOT NULL,
  diterima_at REAL NOT NULL
);
"""

DRAFT_SCHEMA = """
CREATE TABLE IF NOT EXISTS drafts (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  jenis       TEXT NOT NULL CHECK (jenis IN ('masuk','keluar')),
  jumlah      INTEGER CHECK (jumlah IS NULL OR jumlah > 0),
  kategori    TEXT NOT NULL DEFAULT '',
  subkategori TEXT NOT NULL DEFAULT '',
  catatan     TEXT NOT NULL DEFAULT '',
  tanggal     TEXT NOT NULL,
  waktu       TEXT NOT NULL DEFAULT '',
  dompet      TEXT NOT NULL DEFAULT '',
  sumber      TEXT NOT NULL DEFAULT 'teks' CHECK (sumber IN ('teks','struk','suara')),
  asal        TEXT NOT NULL DEFAULT 'whatsapp',
  bukti       TEXT NOT NULL DEFAULT '',
  pesan_id    TEXT NOT NULL DEFAULT '',
  balasan_id  TEXT NOT NULL DEFAULT '',
  dikirim_at  TEXT NOT NULL,
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
"""

SEED = [
    ("masuk", "Gaji", "Umum", "payments"),
    ("masuk", "Bonus", "Umum", "redeem"),
    ("masuk", "Investasi", "Umum", "trending_up"),
    ("masuk", "Lainnya", "Umum", "add_circle"),
    ("keluar", "Makanan & Minuman", "Makan di luar", "restaurant"),
    ("keluar", "Makanan & Minuman", "Groceries", "shopping_cart"),
    ("keluar", "Transportasi", "BBM", "local_gas_station"),
    ("keluar", "Transportasi", "Ojek-Taxi", "two_wheeler"),
    ("keluar", "Transportasi", "Parkir", "local_parking"),
    ("keluar", "Tagihan", "Listrik", "bolt"),
    ("keluar", "Tagihan", "Internet", "wifi"),
    ("keluar", "Tagihan", "Pulsa", "smartphone"),
    ("keluar", "Belanja", "Pakaian", "checkroom"),
    ("keluar", "Belanja", "Elektronik", "devices"),
    ("keluar", "Kesehatan", "Umum", "medical_services"),
    ("keluar", "Hiburan", "Umum", "movie"),
    ("keluar", "Pendidikan", "Umum", "school"),
    ("keluar", "Rumah Tangga", "Umum", "home"),
    ("keluar", "Lainnya", "Umum", "more_horiz"),
]

TX_COLS = ("jenis", "jumlah", "kategori", "subkategori", "catatan", "tanggal", "waktu", "sumber", "dompet")


def connect():
    """Per-thread autocommit connection with the WAL pragmas applied."""
    con = getattr(_local, "con", None)
    if con is None:
        con = sqlite3.connect(_path, timeout=5, isolation_level=None)
        con.row_factory = sqlite3.Row
        for p in ("journal_mode=WAL", "busy_timeout=5000", "synchronous=NORMAL", "foreign_keys=ON"):
            con.execute("PRAGMA " + p)
        _local.con = con
    return con


def close():
    con = getattr(_local, "con", None)
    if con:
        con.close()
        _local.con = None


@contextmanager
def write_transaction():
    con = connect()
    with con:
        con.execute("BEGIN IMMEDIATE")
        yield con


def init(path):
    global _path
    close()
    _path = path
    if os.path.dirname(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
    con = connect()
    con.executescript(SCHEMA)
    con.execute("BEGIN IMMEDIATE")
    try:
        columns = {row["name"] for row in con.execute("PRAGMA table_info(transactions)")}
        if "dompet" not in columns:
            con.execute("ALTER TABLE transactions ADD COLUMN dompet TEXT NOT NULL DEFAULT ''")
        if "deleted_at" not in columns:
            con.execute("ALTER TABLE transactions ADD COLUMN deleted_at TEXT")
        if "asal" not in columns:  # '' = web atau Telegram, 'whatsapp' = disimpan dari draf WhatsApp
            con.execute("ALTER TABLE transactions ADD COLUMN asal TEXT NOT NULL DEFAULT ''")
        draft_table = con.execute("SELECT sql FROM sqlite_master WHERE name='drafts' AND type='table'").fetchone()
        if draft_table and "AUTOINCREMENT" not in draft_table["sql"].upper():
            # Tautan editor lama tidak boleh menunjuk ke draf baru setelah draf sebelumnya dihapus.
            con.execute("ALTER TABLE drafts RENAME TO drafts_lama")
            con.execute(DRAFT_SCHEMA)
            con.execute("INSERT INTO drafts SELECT * FROM drafts_lama")
            con.execute("DROP TABLE drafts_lama")
        else:
            con.execute(DRAFT_SCHEMA)
        con.commit()
    except Exception:
        con.rollback()
        raise
    seed()
    con.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', '1')")


def seed():
    """Insert the default categories; no-op when the table already has rows."""
    con = connect()
    if con.execute("SELECT 1 FROM categories LIMIT 1").fetchone():
        return
    con.executemany("INSERT INTO categories (jenis, kategori, subkategori, ikon, urutan) VALUES (?,?,?,?,?)",
                    [(j, k, s, i, n) for n, (j, k, s, i) in enumerate(SEED)])


def _insert_tx(con, tx):
    return con.execute(
        "INSERT INTO transactions (jenis,jumlah,kategori,subkategori,catatan,tanggal,waktu,sumber,dompet,asal) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (tx["jenis"], tx["jumlah"], tx["kategori"], tx["subkategori"], tx.get("catatan", ""),
         tx["tanggal"], tx.get("waktu", ""), tx.get("sumber", "teks"), tx.get("dompet", ""), tx.get("asal", ""))).lastrowid


def add_tx(tx):
    return get_tx(_insert_tx(connect(), tx))


def get_tx(tx_id):
    row = connect().execute("SELECT * FROM transactions WHERE id=? AND deleted_at IS NULL", (tx_id,)).fetchone()
    return dict(row) if row else None


def update_tx(tx_id, patch):
    cols = [c for c in TX_COLS if c in patch]
    if cols:
        sets = ", ".join(c + "=?" for c in cols)
        connect().execute(
            f"UPDATE transactions SET {sets}, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=? AND deleted_at IS NULL",
            [patch[c] for c in cols] + [tx_id])
    return get_tx(tx_id)


def delete_tx(tx_id):
    return connect().execute(
        "UPDATE transactions SET deleted_at=datetime('now') WHERE id=? AND deleted_at IS NULL",
        (tx_id,)).rowcount == 1


def restore_tx(tx_id):
    return connect().execute(
        "UPDATE transactions SET deleted_at=NULL WHERE id=? AND deleted_at >= datetime('now','-30 days')",
        (tx_id,)).rowcount == 1


def list_trash():
    return [dict(r) for r in connect().execute(
        "SELECT * FROM transactions WHERE deleted_at >= datetime('now','-30 days') ORDER BY deleted_at DESC, id DESC")]


def clean_trash():
    connect().execute("DELETE FROM transactions WHERE deleted_at < datetime('now','-30 days')")


def wallet_totals():
    return [dict(r) for r in connect().execute(
        "SELECT dompet, SUM(CASE WHEN jenis='masuk' THEN jumlah ELSE -jumlah END) AS total, COUNT(*) AS n "
        "FROM transactions WHERE deleted_at IS NULL GROUP BY dompet ORDER BY dompet COLLATE NOCASE")]


def save_web_session(token_hash, expires_at):
    con = connect()
    con.execute("DELETE FROM web_sessions WHERE expires_at <= ?", (int(time.time()),))
    con.execute("INSERT INTO web_sessions VALUES (?,?)", (token_hash, expires_at))


def web_session_valid(token_hash):
    return connect().execute("SELECT 1 FROM web_sessions WHERE token_hash=? AND expires_at>?",
                             (token_hash, int(time.time()))).fetchone() is not None


def delete_web_session(token_hash):
    connect().execute("DELETE FROM web_sessions WHERE token_hash=?", (token_hash,))


def save_wa_login(token_hash, expires_at):
    """Simpan hash token tautan masuk (tokennya sendiri tidak pernah disimpan); token lama dibersihkan."""
    con = connect()
    con.execute("DELETE FROM wa_login_tokens WHERE expires_at <= ?", (int(time.time()) - 86400,))
    con.execute("INSERT INTO wa_login_tokens (token_hash, expires_at) VALUES (?,?)", (token_hash, expires_at))


def use_wa_login(token_hash):
    """Pakai token sekali: True hanya untuk pemakaian pertama sebelum kedaluwarsa."""
    now = int(time.time())
    return connect().execute(
        "UPDATE wa_login_tokens SET used_at=? WHERE token_hash=? AND used_at IS NULL AND expires_at > ?",
        (now, token_hash, now)).rowcount == 1


def list_tx(frm, to):
    rows = connect().execute(
        "SELECT * FROM transactions WHERE deleted_at IS NULL AND tanggal BETWEEN ? AND ? ORDER BY tanggal DESC, waktu DESC, id DESC", (frm, to))
    return [dict(r) for r in rows]


def summary(frm, to):
    """→ (per (jenis,kategori,subkategori) rows, per (tanggal,jenis) rows) for the inclusive date range."""
    con = connect()
    by_cat = con.execute(
        "SELECT jenis, kategori, subkategori, SUM(jumlah) AS total, COUNT(*) AS n FROM transactions "
        "WHERE deleted_at IS NULL AND tanggal BETWEEN ? AND ? GROUP BY 1,2,3 ORDER BY total DESC", (frm, to))
    by_day = con.execute(
        "SELECT tanggal, jenis, SUM(jumlah) AS total FROM transactions "
        "WHERE deleted_at IS NULL AND tanggal BETWEEN ? AND ? GROUP BY 1,2 ORDER BY 1", (frm, to))
    return [dict(r) for r in by_cat], [dict(r) for r in by_day]


def keluar_per_dompet(frm, to):
    """→ [{dompet, total}] pengeluaran per dompet, terbesar dulu."""
    return [dict(r) for r in connect().execute(
        "SELECT dompet, SUM(jumlah) AS total FROM transactions "
        "WHERE deleted_at IS NULL AND jenis='keluar' AND tanggal BETWEEN ? AND ? GROUP BY dompet ORDER BY total DESC, dompet",
        (frm, to))]


def jumlah_sejenis(jenis, kategori, sub, frm, to):
    """→ daftar nominal catatan sejenis, untuk median."""
    return [r[0] for r in connect().execute(
        "SELECT jumlah FROM transactions WHERE deleted_at IS NULL AND jenis=? AND kategori=? AND subkategori=? "
        "AND tanggal BETWEEN ? AND ?", (jenis, kategori, sub, frm, to))]


def categories():
    return [dict(r) for r in connect().execute("SELECT * FROM categories ORDER BY aktif DESC, jenis, urutan, id")]


def save_categories(items):
    """Full replace; a renamed leaf cascades to its transactions. Raises IntegrityError on duplicates, ValueError when empty."""
    if not items:
        raise ValueError("kategori kosong")
    con = connect()
    old = {c["id"]: c for c in categories()}
    con.execute("BEGIN")
    try:
        keep = []
        for n, c in enumerate(items):
            vals = (c["kategori"], c["subkategori"], c.get("ikon", "category"), c.get("urutan", n), int(c.get("aktif", 1)))
            o = old.get(c.get("id"))
            if o:
                if (o["kategori"], o["subkategori"]) != vals[:2]:
                    con.execute("UPDATE transactions SET kategori=?, subkategori=? WHERE jenis=? AND kategori=? AND subkategori=?",
                                vals[:2] + (o["jenis"], o["kategori"], o["subkategori"]))
                con.execute("UPDATE categories SET kategori=?, subkategori=?, ikon=?, urutan=?, aktif=? WHERE id=?", vals + (o["id"],))
                keep.append(o["id"])
            else:
                keep.append(con.execute("INSERT INTO categories (jenis,kategori,subkategori,ikon,urutan,aktif) VALUES (?,?,?,?,?,?)",
                                        (c["jenis"],) + vals).lastrowid)
        con.execute(f"DELETE FROM categories WHERE id NOT IN ({','.join('?' * len(keep))})", keep)
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def guest_upsert(tg_id):
    connect().execute("INSERT OR IGNORE INTO guests (tg_id) VALUES (?)", (tg_id,))


def guest_known(tg_id):
    return connect().execute("SELECT 1 FROM guests WHERE tg_id=?", (tg_id,)).fetchone() is not None


def guest_set_remind(tg_id, on):
    """→ rowcount (0 when the guest never opened the chat); never inserts."""
    return connect().execute("UPDATE guests SET remind=? WHERE tg_id=?", (1 if on else 0, tg_id)).rowcount


def guest_delete(tg_id):
    connect().execute("DELETE FROM guests WHERE tg_id=?", (tg_id,))


def guests_to_remind():
    return [r[0] for r in connect().execute("SELECT tg_id FROM guests WHERE remind=1 ORDER BY tg_id")]


# ---------- draf (dari WhatsApp, disimpan atau dibuang dari WhatsApp maupun web) ----------

DRAFT_COLS = ("jenis", "jumlah", "kategori", "subkategori", "catatan", "tanggal", "waktu", "dompet", "sumber", "bukti")


def add_draft(d):
    cols = [c for c in DRAFT_COLS + ("asal", "pesan_id", "dikirim_at") if c in d]
    row = connect().execute(
        f"INSERT INTO drafts ({','.join(cols)}) VALUES ({','.join('?' * len(cols))}) RETURNING *",
        [d[c] for c in cols],
    ).fetchone()
    return dict(row)


def get_draft(draft_id):
    row = connect().execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
    return dict(row) if row else None


def list_drafts():
    return [dict(r) for r in connect().execute("SELECT * FROM drafts ORDER BY id DESC")]


def latest_draft():
    row = connect().execute("SELECT * FROM drafts ORDER BY id DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def draft_by_message(msg_id):
    """Draf yang lahir dari pesan itu, atau yang kartunya (balasan Gufinn) dikutip."""
    if not msg_id:
        return None
    row = connect().execute(
        "SELECT * FROM drafts WHERE pesan_id=? OR instr(',' || balasan_id || ',', ',' || ? || ',') > 0 ORDER BY id DESC LIMIT 1",
        (msg_id, msg_id)).fetchone()
    return dict(row) if row else None


def update_draft(draft_id, patch):
    cols = [c for c in DRAFT_COLS if c in patch]
    if not cols:
        return get_draft(draft_id)
    row = connect().execute(
        f"UPDATE drafts SET {', '.join(c + '=?' for c in cols)} WHERE id=? RETURNING *",
        [patch[c] for c in cols] + [draft_id],
    ).fetchone()
    return dict(row) if row else None


def add_draft_card(draft_id, msg_id):
    """Ingat id kartu draf yang dikirim Gufinn (lima terakhir) supaya kutipan kartu lama tetap menunjuk draf yang sama."""
    d = get_draft(draft_id)
    if d and msg_id and "," not in msg_id:
        ids = [x for x in d["balasan_id"].split(",") if x][-4:] + [msg_id]
        connect().execute("UPDATE drafts SET balasan_id=? WHERE id=?", (",".join(ids), draft_id))


def delete_draft(draft_id):
    return connect().execute("DELETE FROM drafts WHERE id=?", (draft_id,)).rowcount == 1


def commit_draft(draft_id, tx):
    """Hapus draf dan simpan transaksinya dalam satu transaksi database → transaksi tersimpan, atau None kalau drafnya
    sudah disimpan atau dibuang dari tempat lain (WhatsApp dan web tidak bisa menyimpan draf yang sama dua kali)."""
    con = connect()
    con.execute("SAVEPOINT simpan_draf")
    try:
        if con.execute("DELETE FROM drafts WHERE id=?", (draft_id,)).rowcount != 1:
            return None
        tx_id = _insert_tx(con, tx)
    except BaseException:
        con.execute("ROLLBACK TO simpan_draf")
        raise
    finally:
        con.execute("RELEASE simpan_draf")
    return get_tx(tx_id)


def claim(kind, key):
    return connect().execute("INSERT OR IGNORE INTO sent_reports (kind, period_key) VALUES (?,?)", (kind, key)).rowcount == 1


def inbox_add(mid, event, diterima_at):
    con = connect()
    con.execute("PRAGMA synchronous=FULL")
    con.execute(
        "INSERT OR IGNORE INTO wa_inbox (pesan_id, event, diterima_at) "
        "SELECT ?, ?, ? WHERE NOT EXISTS "
        "(SELECT 1 FROM sent_reports WHERE kind='wa' AND period_key=?)",
        (mid, event, diterima_at, mid),
    )


def clean_claims():
    """Tanda id pesan WhatsApp yang sudah diproses cukup disimpan seminggu (WAHA tidak mengirim ulang selama itu)."""
    connect().execute("DELETE FROM sent_reports WHERE kind='wa' AND sent_at < strftime('%Y-%m-%dT%H:%M:%SZ','now','-7 days')")


def unclaim(kind, key):
    connect().execute("DELETE FROM sent_reports WHERE kind=? AND period_key=?", (kind, key))


def meta_get(k, default=None):
    row = connect().execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return row[0] if row else default


def meta_set(k, v):
    connect().execute("INSERT OR REPLACE INTO meta (k, v) VALUES (?,?)", (k, v))


def snapshot(dest):
    """VACUUM INTO dest, then quick_check the copy (deleted + RuntimeError on failure)."""
    if os.path.dirname(dest):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.exists(dest):
        os.remove(dest)
    connect().execute("VACUUM INTO ?", (dest,))
    chk = sqlite3.connect(dest)
    try:
        # Kotak masuk bersifat sementara. Jangan simpan isi webhook dalam cadangan harian.
        chk.execute("PRAGMA secure_delete=ON")
        chk.execute("DELETE FROM wa_inbox")
        chk.commit()
        ok = chk.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    finally:
        chk.close()
    if not ok:
        os.remove(dest)
        raise RuntimeError("quick_check gagal: " + dest)
    return dest
