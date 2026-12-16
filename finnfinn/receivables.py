import re
from datetime import date, datetime

from . import config, db

SELECT = """
SELECT r.id, r.debtor, r.amount, r.due_date, r.note,
       COALESCE(SUM(p.amount), 0) AS paid
FROM receivables r LEFT JOIN receivable_payments p ON p.receivable_id=r.id
"""
MAX_AMOUNT = 100_000_000_000


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def valid_request(body):
    return (
        isinstance(body, dict)
        and isinstance(body.get("request_id"), str)
        and re.fullmatch(r"[0-9a-f-]{36}", body["request_id"]) is not None
        and type(body.get("amount")) is int
        and 0 < body["amount"] <= MAX_AMOUNT
    )


def list_all():
    return [dict(row) for row in db.connect().execute(
        SELECT + " WHERE r.user_id=? GROUP BY r.id ORDER BY r.due_date IS NULL, r.due_date, r.id DESC", (db.uid(),)
    )]


def get(row_id):
    row = db.connect().execute(SELECT + " WHERE r.id=? AND r.user_id=? GROUP BY r.id", (row_id, db.uid())).fetchone()
    return dict(row) if row else None


def jatuh_tempo(hari):
    """Ada piutang orang ini yang jatuh tempo pada tanggal itu dan belum lunas."""
    return db.connect().execute(
        "SELECT 1 FROM receivables r WHERE r.user_id=? AND r.due_date=? AND r.amount > "
        "(SELECT COALESCE(SUM(amount),0) FROM receivable_payments WHERE receivable_id=r.id)", (db.uid(), hari),
    ).fetchone() is not None


def add(body):
    debtor = body.get("debtor")
    note = body.get("note", "")
    due = body.get("due_date") or None
    if (
        not isinstance(debtor, str) or not 1 <= len(debtor.strip()) <= 80
        or not isinstance(note, str) or len(note) > 160
        or (due is not None and not _date(due))
    ):
        return 400, {"error": "Isi nama dan periksa tanggal jatuh tempo."}
    fields = (debtor.strip(), body["amount"], due, note.strip())
    con = db.connect()
    row = con.execute(
        "INSERT INTO receivables(debtor,amount,due_date,note,request_id,user_id) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(request_id) DO NOTHING RETURNING id",
        (*fields, body["request_id"], db.uid()),
    ).fetchone()
    if row:
        return 201, get(row["id"])
    # request_id unik untuk semua orang: milik orang lain dijawab sama seperti bentrok, tanpa isi.
    row = con.execute("SELECT id,debtor,amount,due_date,note FROM receivables WHERE request_id=? AND user_id=?",
                      (body["request_id"], db.uid())).fetchone()
    if row is None or tuple(row)[1:] != fields:
        return 409, {"error": "Permintaan ini sudah dipakai untuk piutang lain."}
    return 200, get(row["id"])


def pay(row_id, body):
    today = datetime.now(config.WIB).date().isoformat()
    paid_on = body.get("paid_on")
    if not _date(paid_on) or paid_on > today:
        return 400, {"error": "Periksa tanggal pembayaran."}
    con = db.connect()
    con.execute("BEGIN IMMEDIATE")
    try:
        row = get(row_id)
        seen = con.execute(
            "SELECT receivable_id,amount,paid_on FROM receivable_payments WHERE request_id=?",
            (body["request_id"],),
        ).fetchone()
        if not row:
            return 404, {"error": "Piutang tidak ditemukan."}
        if seen:
            if tuple(seen) == (row_id, body["amount"], paid_on):
                return 200, row
            return 409, {"error": "Permintaan ini sudah dipakai untuk pembayaran lain."}
        if body["amount"] > row["amount"] - row["paid"]:
            return 409, {"error": "Pembayaran melebihi sisa piutang."}
        con.execute("INSERT INTO receivable_payments VALUES (?,?,?,?)", (body["request_id"], row_id, body["amount"], paid_on))
        updated = get(row_id)
        con.commit()
        return 201, updated
    finally:
        if con.in_transaction:
            con.rollback()
