import contextvars
import os
import sqlite3
import time
import threading
from contextlib import contextmanager

_local = threading.local()
_path = None
PEMILIK = 1  # id pengguna pemilik; semua data dari sebelum ada banyak orang menjadi miliknya
_pengguna = contextvars.ContextVar("pengguna", default=None)


class TanpaPengguna(RuntimeError):
    """Fungsi data dipanggil tanpa pengguna aktif. Sengaja gagal, bukan jatuh ke pemilik."""


def uid():
    """Id pengguna aktif di konteks ini; galat kalau belum ditetapkan."""
    u = _pengguna.get()
    if u is None:
        raise TanpaPengguna("pengguna belum ditetapkan")
    return u


def pakai(u):
    """Tetapkan pengguna aktif untuk sisa konteks ini (handler web: satu thread per permintaan). None mengosongkan."""
    _pengguna.set(u)


@contextmanager
def sebagai(u):
    """Jalankan blok sebagai pengguna u, lalu kembalikan pengguna sebelumnya."""
    token = _pengguna.set(u)
    try:
        yield u
    finally:
        _pengguna.reset(token)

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
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  user_id     INTEGER NOT NULL DEFAULT 1
);
"""

# Tabel untuk banyak orang. Dijalankan per pernyataan di dalam transaksi migrasi (executescript selalu COMMIT dulu).
MULTI_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS users (
  id          INTEGER PRIMARY KEY,
  nama        TEXT NOT NULL,
  nomor       TEXT UNIQUE,
  peran       TEXT NOT NULL DEFAULT 'anggota' CHECK (peran IN ('pemilik','anggota')),
  aktif       INTEGER NOT NULL DEFAULT 1 CHECK (aktif IN (0,1)),
  diundang_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  nonaktif_at TEXT,
  CHECK ((peran = 'pemilik') = (nomor IS NULL))
)""",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_users_pemilik ON users (peran) WHERE peran = 'pemilik'",
    """CREATE TABLE IF NOT EXISTS user_meta (
  user_id INTEGER NOT NULL REFERENCES users(id),
  k       TEXT NOT NULL,
  v       TEXT,
  PRIMARY KEY (user_id, k)
)""",
    """CREATE TABLE IF NOT EXISTS sesi_web (
  token_hash TEXT PRIMARY KEY,
  user_id    INTEGER NOT NULL REFERENCES users(id),
  expires_at INTEGER NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS idx_sesi_web_user ON sesi_web (user_id)",
    # Kode masuk 8 angka (lihat kode_masuk.py). Hanya HMAC kodenya yang disimpan.
    """CREATE TABLE IF NOT EXISTS wa_login_kode (
  id         INTEGER PRIMARY KEY,
  user_id    INTEGER NOT NULL REFERENCES users(id),
  kode_hash  TEXT NOT NULL,
  dibuat_at  INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  used_at    INTEGER,
  gagal      INTEGER NOT NULL DEFAULT 0
)""",
    "CREATE INDEX IF NOT EXISTS idx_wa_login_kode_user ON wa_login_kode (user_id, dibuat_at)",
    """CREATE TABLE IF NOT EXISTS notifikasi (
  id           INTEGER PRIMARY KEY,
  user_id      INTEGER NOT NULL REFERENCES users(id),
  jenis        TEXT NOT NULL,
  kunci        TEXT NOT NULL,
  data         TEXT NOT NULL DEFAULT '{}',
  dibuat_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  diperluas_at TEXT,
  UNIQUE (user_id, jenis, kunci)
)""",
    """CREATE TABLE IF NOT EXISTS notifikasi_kirim (
  notifikasi_id INTEGER NOT NULL REFERENCES notifikasi(id),
  saluran       TEXT NOT NULL CHECK (saluran IN ('whatsapp','push','aplikasi')),
  status        TEXT NOT NULL DEFAULT 'antre' CHECK (status IN ('antre','terkirim','gagal','lewati')),
  percobaan     INTEGER NOT NULL DEFAULT 0,
  diproses_at   TEXT,
  PRIMARY KEY (notifikasi_id, saluran)
)""",
    "CREATE INDEX IF NOT EXISTS idx_notifikasi_kirim_antre ON notifikasi_kirim (status) WHERE status = 'antre'",
    """CREATE TABLE IF NOT EXISTS koreksi (
  id         INTEGER PRIMARY KEY,
  user_id    INTEGER NOT NULL REFERENCES users(id),
  sumber     TEXT NOT NULL CHECK (sumber IN ('suara','struk')),
  salah      TEXT NOT NULL,
  benar      TEXT NOT NULL,
  jumlah     INTEGER NOT NULL DEFAULT 1,
  dibuat_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  dipakai_at TEXT,
  UNIQUE (user_id, sumber, salah)
)""",
    """CREATE TABLE IF NOT EXISTS kebiasaan (
  id          INTEGER PRIMARY KEY,
  user_id     INTEGER NOT NULL REFERENCES users(id),
  jenis       TEXT NOT NULL CHECK (jenis IN ('masuk','keluar')),
  kunci       TEXT NOT NULL,
  kategori    TEXT NOT NULL DEFAULT '',
  subkategori TEXT NOT NULL DEFAULT '',
  dompet      TEXT NOT NULL DEFAULT '',
  dipakai_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  UNIQUE (user_id, jenis, kunci)
)""",
    # Bidang draf yang diganti pengguna lewat chat. Tabel terpisah supaya bentuk tabel drafts tidak berubah.
    """CREATE TABLE IF NOT EXISTS draf_ubahan (
  user_id  INTEGER NOT NULL REFERENCES users(id),
  draft_id INTEGER NOT NULL,
  bidang   TEXT NOT NULL,
  PRIMARY KEY (user_id, draft_id, bidang)
)""",
]
# Tabel lama yang mendapat pemilik baris. Bawaan 1 supaya kode HEAD (yang tidak mengenal kolom ini) tetap bisa menulis.
DIMILIKI = ("transactions", "drafts", "receivables", "push_devices", "wa_login_tokens")
CATEGORIES_SCHEMA = """CREATE TABLE categories (
  id          INTEGER PRIMARY KEY,
  jenis       TEXT NOT NULL CHECK (jenis IN ('masuk','keluar')),
  kategori    TEXT NOT NULL,
  subkategori TEXT NOT NULL,
  ikon        TEXT NOT NULL DEFAULT 'category',
  urutan      INTEGER NOT NULL DEFAULT 0,
  aktif       INTEGER NOT NULL DEFAULT 1,
  user_id     INTEGER REFERENCES users(id)
)"""
# Pengaturan pemilik yang sudah ada di HEAD tetap di tabel meta dengan nama lama (satu tempat, dan terbaca saat mundur).
META_PEMILIK = {
    "anggaran_bulanan": "budget_bulanan",
    "laporan_harian": "wa_laporan_harian",
    "pengingat_tagihan": "wa_pengingat_tagihan",
    "wa_pilih": "wa_pilih",
    "wa_petunjuk_at": "wa_petunjuk_at",
    "laporan_mulai": "wa_laporan_mulai",
}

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
            kolom = ",".join(_kolom(con, "drafts_lama"))
            con.execute(f"INSERT INTO drafts ({kolom}) SELECT {kolom} FROM drafts_lama")
            con.execute("DROP TABLE drafts_lama")
        else:
            con.execute(DRAFT_SCHEMA)
        _migrasi_banyak_orang(con)
        con.commit()
    except Exception:
        con.rollback()
        raise
    seed()
    con.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', '1')")


def _kolom(con, tabel):
    return [row["name"] for row in con.execute(f"PRAGMA table_info({tabel})")]


def _migrasi_banyak_orang(con):
    """Idempoten, di dalam transaksi init. Tidak menghapus data; kode HEAD tetap bisa membuka hasilnya."""
    for stmt in MULTI_SCHEMA:
        con.execute(stmt)
    if "gagal" not in _kolom(con, "wa_login_kode"):  # tebakan salah per kode, lihat kode_masuk.pakai
        con.execute("ALTER TABLE wa_login_kode ADD COLUMN gagal INTEGER NOT NULL DEFAULT 0")
    con.execute("INSERT OR IGNORE INTO users (id, nama, nomor, peran) VALUES (?, 'Pemilik', NULL, 'pemilik')", (PEMILIK,))
    for tabel in DIMILIKI:
        if "user_id" not in _kolom(con, tabel):
            con.execute(f"ALTER TABLE {tabel} ADD COLUMN user_id INTEGER NOT NULL DEFAULT {PEMILIK}")
    for stmt in ("CREATE INDEX IF NOT EXISTS idx_tx_user_tanggal ON transactions (user_id, tanggal, waktu)",
                 "CREATE INDEX IF NOT EXISTS idx_drafts_user ON drafts (user_id, id)",
                 "CREATE INDEX IF NOT EXISTS idx_receivables_user ON receivables (user_id)",
                 "CREATE INDEX IF NOT EXISTS idx_push_devices_user ON push_devices (user_id)"):
        con.execute(stmt)
    if "user_id" not in _kolom(con, "categories"):
        # Unik global diganti unik per pemilik (NULL = bawaan bersama). Id dipertahankan; semua baris lama jadi bawaan.
        con.execute(CATEGORIES_SCHEMA.replace("CREATE TABLE categories", "CREATE TABLE categories_baru"))
        con.execute("INSERT INTO categories_baru (id, jenis, kategori, subkategori, ikon, urutan, aktif) "
                    "SELECT id, jenis, kategori, subkategori, ikon, urutan, aktif FROM categories")
        con.execute("DROP TABLE categories")
        con.execute("ALTER TABLE categories_baru RENAME TO categories")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_kategori_milik "
                "ON categories (IFNULL(user_id, 0), jenis, kategori, subkategori)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_kategori_user ON categories (user_id)")
    # Sesi web lama milik pemilik disalin sekali. Tabel lama tidak diubah karena HEAD menulisnya tanpa nama kolom.
    if con.execute("INSERT OR IGNORE INTO meta (k, v) VALUES ('sesi_web_disalin', '1')").rowcount:
        con.execute("INSERT OR IGNORE INTO sesi_web (token_hash, user_id, expires_at) "
                    "SELECT token_hash, ?, expires_at FROM web_sessions WHERE expires_at > ?", (PEMILIK, int(time.time())))


def seed():
    """Insert the default categories (bawaan bersama); no-op when the table already has rows."""
    con = connect()
    if con.execute("SELECT 1 FROM categories LIMIT 1").fetchone():
        return
    con.executemany("INSERT INTO categories (jenis, kategori, subkategori, ikon, urutan) VALUES (?,?,?,?,?)",
                    [(j, k, s, i, n) for n, (j, k, s, i) in enumerate(SEED)])


def _insert_tx(con, tx):
    return con.execute(
        "INSERT INTO transactions (jenis,jumlah,kategori,subkategori,catatan,tanggal,waktu,sumber,dompet,asal,user_id) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (tx["jenis"], tx["jumlah"], tx["kategori"], tx["subkategori"], tx.get("catatan", ""),
         tx["tanggal"], tx.get("waktu", ""), tx.get("sumber", "teks"), tx.get("dompet", ""), tx.get("asal", ""),
         uid())).lastrowid


def add_tx(tx):
    return get_tx(_insert_tx(connect(), tx))


def get_tx(tx_id):
    row = connect().execute("SELECT * FROM transactions WHERE id=? AND user_id=? AND deleted_at IS NULL",
                            (tx_id, uid())).fetchone()
    return dict(row) if row else None


def update_tx(tx_id, patch):
    cols = [c for c in TX_COLS if c in patch]
    if cols:
        sets = ", ".join(c + "=?" for c in cols)
        connect().execute(
            f"UPDATE transactions SET {sets}, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') "
            "WHERE id=? AND user_id=? AND deleted_at IS NULL",
            [patch[c] for c in cols] + [tx_id, uid()])
    return get_tx(tx_id)


def delete_tx(tx_id):
    return connect().execute(
        "UPDATE transactions SET deleted_at=datetime('now') WHERE id=? AND user_id=? AND deleted_at IS NULL",
        (tx_id, uid())).rowcount == 1


def restore_tx(tx_id):
    return connect().execute(
        "UPDATE transactions SET deleted_at=NULL WHERE id=? AND user_id=? AND deleted_at >= datetime('now','-30 days')",
        (tx_id, uid())).rowcount == 1


def list_trash():
    return [dict(r) for r in connect().execute(
        "SELECT * FROM transactions WHERE user_id=? AND deleted_at >= datetime('now','-30 days') "
        "ORDER BY deleted_at DESC, id DESC", (uid(),))]


def clean_trash():
    """Semua orang sekaligus: hanya membuang catatan Sampah yang sudah lewat 30 hari."""
    connect().execute("DELETE FROM transactions WHERE deleted_at < datetime('now','-30 days')")


def wallet_totals(hari="9999-12-31"):
    """Per dompet: total bersih sampai `hari`, rencana = bersih transaksi bertanggal sesudahnya (tidak masuk total)."""
    bersih = "CASE WHEN jenis='masuk' THEN jumlah ELSE -jumlah END"
    return [dict(r) for r in connect().execute(
        f"SELECT dompet, SUM(CASE WHEN tanggal <= ? THEN {bersih} ELSE 0 END) AS total, COUNT(*) AS n, "
        f"SUM(CASE WHEN tanggal > ? THEN {bersih} ELSE 0 END) AS rencana "
        "FROM transactions WHERE user_id=? AND deleted_at IS NULL GROUP BY dompet ORDER BY dompet COLLATE NOCASE",
        (hari, hari, uid()))]


# ---------- sesi web dan tautan masuk (sebelum ada pengguna aktif, jadi id pengguna diberikan langsung) ----------

def save_web_session(token_hash, expires_at, user_id):
    con = connect()
    con.execute("DELETE FROM sesi_web WHERE expires_at <= ?", (int(time.time()),))
    con.execute("INSERT INTO sesi_web (token_hash, user_id, expires_at) VALUES (?,?,?)", (token_hash, user_id, expires_at))


def web_session_user(token_hash):
    """→ id pengguna pemilik sesi yang masih berlaku dan orangnya aktif, atau None."""
    row = connect().execute(
        "SELECT s.user_id FROM sesi_web s JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash=? AND s.expires_at>? AND u.aktif=1", (token_hash, int(time.time()))).fetchone()
    return row[0] if row else None


def web_session_valid(token_hash):
    return web_session_user(token_hash) is not None


def delete_web_session(token_hash):
    con = connect()
    con.execute("DELETE FROM sesi_web WHERE token_hash=?", (token_hash,))
    con.execute("DELETE FROM web_sessions WHERE token_hash=?", (token_hash,))  # salinan lama jangan bisa hidup lagi


def save_wa_login(token_hash, expires_at, user_id=None):
    """Simpan hash token tautan masuk (tokennya sendiri tidak pernah disimpan); token lama dibersihkan."""
    con = connect()
    con.execute("DELETE FROM wa_login_tokens WHERE expires_at <= ?", (int(time.time()) - 86400,))
    con.execute("INSERT INTO wa_login_tokens (token_hash, expires_at, user_id) VALUES (?,?,?)",
                (token_hash, expires_at, uid() if user_id is None else user_id))


def use_wa_login(token_hash):
    """Pakai token sekali → id pengguna (hanya pemakaian pertama sebelum kedaluwarsa, orangnya aktif), atau None."""
    now = int(time.time())
    row = connect().execute(
        "UPDATE wa_login_tokens SET used_at=? WHERE token_hash=? AND used_at IS NULL AND expires_at > ? "
        "AND user_id IN (SELECT id FROM users WHERE aktif=1) RETURNING user_id", (now, token_hash, now)).fetchone()
    return row[0] if row else None


# ---------- transaksi: daftar dan ringkasan ----------

def list_tx(frm, to):
    rows = connect().execute(
        "SELECT * FROM transactions WHERE user_id=? AND deleted_at IS NULL AND tanggal BETWEEN ? AND ? "
        "ORDER BY tanggal DESC, waktu DESC, id DESC", (uid(), frm, to))
    return [dict(r) for r in rows]


def tanggal_pertama(sampai):
    """→ tanggal catatan pertama pengguna aktif yang tidak lewat dari `sampai`, atau None."""
    return connect().execute(
        "SELECT MIN(tanggal) FROM transactions WHERE user_id=? AND deleted_at IS NULL AND tanggal <= ?",
        (uid(), sampai)).fetchone()[0]


def summary(frm, to):
    """→ (per (jenis,kategori,subkategori) rows, per (tanggal,jenis) rows) for the inclusive date range."""
    con, u = connect(), uid()
    by_cat = con.execute(
        "SELECT jenis, kategori, subkategori, SUM(jumlah) AS total, COUNT(*) AS n FROM transactions "
        "WHERE user_id=? AND deleted_at IS NULL AND tanggal BETWEEN ? AND ? GROUP BY 1,2,3 ORDER BY total DESC",
        (u, frm, to))
    by_day = con.execute(
        "SELECT tanggal, jenis, SUM(jumlah) AS total FROM transactions "
        "WHERE user_id=? AND deleted_at IS NULL AND tanggal BETWEEN ? AND ? GROUP BY 1,2 ORDER BY 1", (u, frm, to))
    return [dict(r) for r in by_cat], [dict(r) for r in by_day]


def keluar_per_dompet(frm, to):
    """→ [{dompet, total}] pengeluaran per dompet, terbesar dulu."""
    return [dict(r) for r in connect().execute(
        "SELECT dompet, SUM(jumlah) AS total FROM transactions WHERE user_id=? AND deleted_at IS NULL AND jenis='keluar' "
        "AND tanggal BETWEEN ? AND ? GROUP BY dompet ORDER BY total DESC, dompet", (uid(), frm, to))]


def jumlah_sejenis(jenis, kategori, sub, frm, to):
    """→ daftar nominal catatan sejenis, untuk median."""
    return [r[0] for r in connect().execute(
        "SELECT jumlah FROM transactions WHERE user_id=? AND deleted_at IS NULL AND jenis=? AND kategori=? "
        "AND subkategori=? AND tanggal BETWEEN ? AND ?", (uid(), jenis, kategori, sub, frm, to))]


# ---------- kategori: bawaan bersama (user_id NULL, dikelola pemilik) + tambahan milik sendiri ----------

def _kategori_dict(row):
    d = dict(row)
    d["milik"] = "sendiri" if d.pop("user_id") is not None else "bawaan"
    return d


def categories():
    return [_kategori_dict(r) for r in connect().execute(
        "SELECT * FROM categories WHERE user_id IS NULL OR user_id=? ORDER BY aktif DESC, jenis, urutan, id", (uid(),))]


def save_categories(items):
    """Full replace dari kategori yang boleh diubah orang ini: pemilik mengelola bawaan, anggota hanya tambahannya
    sendiri (kategori bawaan di daftar anggota dilewati). Ganti nama ikut mengubah transaksi yang memakainya.
    Raises IntegrityError on duplicates, ValueError when empty."""
    if not items:
        raise ValueError("kategori kosong")
    con, u = connect(), uid()
    pemilik = u == PEMILIK
    milik = "user_id IS NULL" if pemilik else "user_id = ?"
    arg = () if pemilik else (u,)
    old = {r["id"]: dict(r) for r in con.execute(f"SELECT * FROM categories WHERE {milik}", arg)}
    bawaan = {} if pemilik else {r["id"]: (r["jenis"], r["kategori"], r["subkategori"])
                                 for r in con.execute("SELECT * FROM categories WHERE user_id IS NULL")}
    con.execute("BEGIN")
    try:
        keep = []
        for n, c in enumerate(items):
            if c.get("id") in bawaan:
                continue
            vals = (c["kategori"], c["subkategori"], c.get("ikon", "category"), c.get("urutan", n), int(c.get("aktif", 1)))
            o = old.get(c.get("id"))
            jenis = o["jenis"] if o else c["jenis"]
            if (jenis,) + vals[:2] in bawaan.values():
                raise sqlite3.IntegrityError("kategori sudah ada di bawaan")
            if o:
                if (o["kategori"], o["subkategori"]) != vals[:2]:
                    con.execute("UPDATE transactions SET kategori=?, subkategori=? WHERE jenis=? AND kategori=? "
                                "AND subkategori=?" + ("" if pemilik else " AND user_id=?"),
                                vals[:2] + (o["jenis"], o["kategori"], o["subkategori"]) + arg)
                con.execute("UPDATE categories SET kategori=?, subkategori=?, ikon=?, urutan=?, aktif=? WHERE id=?",
                            vals + (o["id"],))
                keep.append(o["id"])
            else:
                keep.append(con.execute(
                    "INSERT INTO categories (jenis,kategori,subkategori,ikon,urutan,aktif,user_id) VALUES (?,?,?,?,?,?,?)",
                    (c["jenis"],) + vals + (None if pemilik else u,)).lastrowid)
        con.execute(f"DELETE FROM categories WHERE {milik} AND id NOT IN ({','.join('?' * len(keep))})", arg + tuple(keep))
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


# ---------- tamu Telegram (jalur lama, tanpa data keuangan) ----------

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
    cols = [c for c in DRAFT_COLS + ("asal", "pesan_id", "dikirim_at") if c in d] + ["user_id"]
    row = connect().execute(
        f"INSERT INTO drafts ({','.join(cols)}) VALUES ({','.join('?' * len(cols))}) RETURNING *",
        [d[c] for c in cols[:-1]] + [uid()],
    ).fetchone()
    return dict(row)


def get_draft(draft_id):
    row = connect().execute("SELECT * FROM drafts WHERE id=? AND user_id=?", (draft_id, uid())).fetchone()
    return dict(row) if row else None


def list_drafts():
    return [dict(r) for r in connect().execute("SELECT * FROM drafts WHERE user_id=? ORDER BY id DESC", (uid(),))]


def latest_draft():
    row = connect().execute("SELECT * FROM drafts WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid(),)).fetchone()
    return dict(row) if row else None


def draft_by_message(msg_id):
    """Draf yang lahir dari pesan itu, atau yang kartunya (balasan Gufinn) dikutip."""
    if not msg_id:
        return None
    row = connect().execute(
        "SELECT * FROM drafts WHERE user_id=? AND (pesan_id=? OR instr(',' || balasan_id || ',', ',' || ? || ',') > 0) "
        "ORDER BY id DESC LIMIT 1", (uid(), msg_id, msg_id)).fetchone()
    return dict(row) if row else None


def update_draft(draft_id, patch):
    cols = [c for c in DRAFT_COLS if c in patch]
    if not cols:
        return get_draft(draft_id)
    row = connect().execute(
        f"UPDATE drafts SET {', '.join(c + '=?' for c in cols)} WHERE id=? AND user_id=? RETURNING *",
        [patch[c] for c in cols] + [draft_id, uid()],
    ).fetchone()
    return dict(row) if row else None


def add_draft_card(draft_id, msg_id):
    """Ingat id kartu draf yang dikirim Gufinn (lima terakhir) supaya kutipan kartu lama tetap menunjuk draf yang sama."""
    d = get_draft(draft_id)
    if d and msg_id and "," not in msg_id:
        ids = [x for x in d["balasan_id"].split(",") if x][-4:] + [msg_id]
        connect().execute("UPDATE drafts SET balasan_id=? WHERE id=? AND user_id=?", (",".join(ids), draft_id, uid()))


def jumlah_draf_lama(detik):
    """Jumlah draf orang ini yang sudah menunggu lebih dari `detik` detik."""
    return connect().execute(
        "SELECT COUNT(*) FROM drafts WHERE user_id=? AND created_at <= strftime('%Y-%m-%dT%H:%M:%SZ','now',?)",
        (uid(), f"-{int(detik)} seconds")).fetchone()[0]


def delete_draft(draft_id):
    hapus_ubahan(draft_id)
    return connect().execute("DELETE FROM drafts WHERE id=? AND user_id=?", (draft_id, uid())).rowcount == 1


def tandai_ubahan(draft_id, bidang):
    connect().execute("INSERT OR IGNORE INTO draf_ubahan (user_id, draft_id, bidang) VALUES (?,?,?)",
                      (uid(), draft_id, bidang))


def ubahan(draft_id):
    return {r[0] for r in connect().execute("SELECT bidang FROM draf_ubahan WHERE user_id=? AND draft_id=?",
                                            (uid(), draft_id))}


def hapus_ubahan(draft_id, bidang=None):
    connect().execute("DELETE FROM draf_ubahan WHERE user_id=? AND draft_id=? AND bidang=IFNULL(?, bidang)",
                      (uid(), draft_id, bidang))


def commit_draft(draft_id, tx):
    """Hapus draf dan simpan transaksinya dalam satu transaksi database → transaksi tersimpan, atau None kalau drafnya
    sudah disimpan atau dibuang dari tempat lain (WhatsApp dan web tidak bisa menyimpan draf yang sama dua kali)."""
    con = connect()
    con.execute("SAVEPOINT simpan_draf")
    try:
        if con.execute("DELETE FROM drafts WHERE id=? AND user_id=?", (draft_id, uid())).rowcount != 1:
            return None
        hapus_ubahan(draft_id)
        tx_id = _insert_tx(con, tx)
    except BaseException:
        con.execute("ROLLBACK TO simpan_draf")
        raise
    finally:
        con.execute("RELEASE simpan_draf")
    return get_tx(tx_id)


# ---------- orang ----------

def pengguna(user_id):
    row = connect().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return dict(row) if row else None


def pengguna_nomor(nomor):
    """Anggota dengan nomor itu (aktif atau tidak), atau None. Nomor pemilik tidak disimpan di sini."""
    row = connect().execute("SELECT * FROM users WHERE nomor=?", (nomor,)).fetchone() if nomor else None
    return dict(row) if row else None


def daftar_pengguna():
    return [dict(r) for r in connect().execute("SELECT * FROM users ORDER BY id")]


def tambah_pengguna(nama, nomor, diundang_at):
    row = connect().execute("INSERT INTO users (nama, nomor, peran, diundang_at) VALUES (?,?,'anggota',?) RETURNING *",
                            (nama, nomor, diundang_at)).fetchone()
    return dict(row)


def set_aktif_pengguna(user_id, aktif):
    """Aktifkan atau nonaktifkan anggota. Menonaktifkan mencabut sesi web dan tautan masuk; data tidak disentuh."""
    con = connect()
    con.execute("SAVEPOINT aktif_pengguna")  # bisa dipanggil di dalam transaksi kotak masuk WhatsApp
    try:
        n = con.execute("UPDATE users SET aktif=?, nonaktif_at=CASE WHEN ? THEN NULL ELSE "
                        "strftime('%Y-%m-%dT%H:%M:%SZ','now') END WHERE id=? AND peran='anggota'",
                        (1 if aktif else 0, 1 if aktif else 0, user_id)).rowcount
        if n and not aktif:
            con.execute("DELETE FROM sesi_web WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM wa_login_tokens WHERE user_id=? AND used_at IS NULL", (user_id,))
            con.execute("DELETE FROM wa_login_kode WHERE user_id=? AND used_at IS NULL", (user_id,))
    except BaseException:
        con.execute("ROLLBACK TO aktif_pengguna")
        raise
    finally:
        con.execute("RELEASE aktif_pengguna")
    return n == 1


# ---------- pengaturan dan keadaan per orang ----------

def setelan(k, default=None, user_id=None):
    u = uid() if user_id is None else user_id
    if u == PEMILIK and k in META_PEMILIK:
        return meta_get(META_PEMILIK[k], default)
    row = connect().execute("SELECT v FROM user_meta WHERE user_id=? AND k=?", (u, k)).fetchone()
    return row[0] if row else default


def setelan_set(k, v, user_id=None):
    u = uid() if user_id is None else user_id
    if u == PEMILIK and k in META_PEMILIK:
        return meta_set(META_PEMILIK[k], v)
    connect().execute("INSERT OR REPLACE INTO user_meta (user_id, k, v) VALUES (?,?,?)", (u, k, v))


# ---------- koreksi belajar: kata yang salah dengar atau salah baca (aturannya di belajar.py) ----------

def tambah_koreksi(sumber, salah, benar):
    connect().execute(
        "INSERT INTO koreksi (user_id, sumber, salah, benar) VALUES (?,?,?,?) ON CONFLICT (user_id, sumber, salah) "
        "DO UPDATE SET benar=excluded.benar, jumlah=jumlah + 1", (uid(), sumber, salah.strip().lower(), benar.strip()))


def daftar_koreksi(sumber):
    return [dict(r) for r in connect().execute(
        "SELECT salah, benar, jumlah FROM koreksi WHERE user_id=? AND sumber=? ORDER BY jumlah DESC, id",
        (uid(), sumber))]


def pakai_koreksi(sumber, salah):
    connect().execute("UPDATE koreksi SET dipakai_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') "
                      "WHERE user_id=? AND sumber=? AND salah=?", (uid(), sumber, salah))


def alihkan_koreksi(sumber, lama, baru):
    connect().execute("UPDATE koreksi SET benar=? WHERE user_id=? AND sumber=? AND benar=?", (baru, uid(), sumber, lama))


def hapus_koreksi_salah(sumber, salah):
    connect().execute("DELETE FROM koreksi WHERE user_id=? AND sumber=? AND salah=?", (uid(), sumber, salah))


def hapus_koreksi_pasangan(sumber, salah, benar):
    return connect().execute("DELETE FROM koreksi WHERE user_id=? AND sumber=? AND salah=? AND benar=?",
                             (uid(), sumber, salah, benar)).rowcount > 0


def hapus_koreksi(kata):
    """Hapus koreksi yang kata salah atau benarnya `kata` → [(salah, benar)] yang hilang."""
    return [(r["salah"], r["benar"]) for r in connect().execute(
        "DELETE FROM koreksi WHERE user_id=? AND (salah=? OR lower(benar)=?) RETURNING salah, benar",
        (uid(), kata, kata)).fetchall()]


def pangkas_koreksi(sumber, maks):
    """Sisakan `maks` koreksi yang paling baru dipakai."""
    connect().execute(
        "DELETE FROM koreksi WHERE id IN (SELECT id FROM koreksi WHERE user_id=? AND sumber=? "
        "ORDER BY COALESCE(dipakai_at, dibuat_at) DESC, id DESC LIMIT -1 OFFSET ?)", (uid(), sumber, maks))


# ---------- kebiasaan: kategori dan dompet menurut kata kunci catatan ----------

def simpan_kebiasaan(jenis, kunci, kategori=None, subkategori=None, dompet=None):
    """Simpan atau perbarui; None berarti bidang itu tidak diubah. Baris yang jadi kosong dibuang."""
    con = connect()
    con.execute(
        "INSERT INTO kebiasaan (user_id, jenis, kunci, kategori, subkategori, dompet) "
        "VALUES (?1, ?2, ?3, IFNULL(?4, ''), IFNULL(?5, ''), IFNULL(?6, '')) ON CONFLICT (user_id, jenis, kunci) "
        "DO UPDATE SET kategori=IFNULL(?4, kategori), subkategori=IFNULL(?5, subkategori), dompet=IFNULL(?6, dompet), "
        "dipakai_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')", (uid(), jenis, kunci, kategori, subkategori, dompet))
    con.execute("DELETE FROM kebiasaan WHERE user_id=? AND kategori='' AND dompet=''", (uid(),))


def daftar_kebiasaan(jenis=None):
    return [dict(r) for r in connect().execute(
        "SELECT * FROM kebiasaan WHERE user_id=? AND jenis=IFNULL(?, jenis) ORDER BY id", (uid(), jenis))]


def pakai_kebiasaan(kebiasaan_id):
    connect().execute("UPDATE kebiasaan SET dipakai_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=? AND user_id=?",
                      (kebiasaan_id, uid()))


def hapus_kebiasaan(kebiasaan_id):
    connect().execute("DELETE FROM kebiasaan WHERE id=? AND user_id=?", (kebiasaan_id, uid()))


def pangkas_kebiasaan(maks):
    connect().execute(
        "DELETE FROM kebiasaan WHERE id IN (SELECT id FROM kebiasaan WHERE user_id=? "
        "ORDER BY dipakai_at DESC, id DESC LIMIT -1 OFFSET ?)", (uid(), maks))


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
