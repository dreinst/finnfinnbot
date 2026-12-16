import json
import logging
import re
from datetime import datetime
from urllib.parse import urlsplit

from . import config, db, receivables, teks_wa, wa

log = logging.getLogger("finnfinn.push")
PAYLOADS = {
    "test": ("Notifikasi uji", "Notifikasi Gufinn aktif di perangkat ini.", "/gufinn"),
    "income": ("Pemasukan dicatat", "Buka Gufinn untuk melihat transaksi.", "/gufinn#arus-kas"),
    "expense": ("Pengeluaran dicatat", "Buka Gufinn untuk melihat transaksi.", "/gufinn#arus-kas"),
    "due": ("Piutang jatuh tempo", "Buka Gufinn untuk melihat piutang.", "/gufinn#piutang"),
}


def enabled():
    return bool(config.GUFINN_PUSH_PUBLIC_KEY and config.GUFINN_PUSH_PRIVATE_KEY)


def valid_endpoint(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 2048 or re.search(r"[\x00-\x20\\]", value):
        return False
    try:
        url = urlsplit(value)
        return (
            url.scheme == "https" and url.netloc == url.hostname and url.path.startswith("/") and not url.fragment
            and (url.hostname in {"fcm.googleapis.com", "updates.push.services.mozilla.com"}
                 or url.hostname.endswith(".push.apple.com"))
        )
    except (ValueError, AttributeError):
        return False


def subscription(body):
    keys = body.get("keys") if isinstance(body, dict) else None
    endpoint = body.get("endpoint") if isinstance(body, dict) else None
    if not valid_endpoint(endpoint) or not isinstance(keys, dict):
        return None
    p256dh, auth = keys.get("p256dh"), keys.get("auth")
    if not isinstance(p256dh, str) or not re.fullmatch(r"[A-Za-z0-9_-]{87}", p256dh):
        return None
    if not isinstance(auth, str) or not re.fullmatch(r"[A-Za-z0-9_-]{22}", auth):
        return None
    return endpoint, p256dh, auth


def remove(endpoint):
    db.connect().execute("DELETE FROM push_devices WHERE endpoint=?", (endpoint,))


def send(row, kind):
    from pywebpush import WebPushException, webpush
    from requests import RequestException, Session

    class PushSession(Session):
        def request(self, method, url, **kwargs):
            return super().request(method, url, **{**kwargs, "allow_redirects": False})

    endpoint = row["endpoint"]
    if not valid_endpoint(endpoint):
        return False
    title, body, target = PAYLOADS[kind]
    try:
        with PushSession() as transport:
            response = webpush(
                subscription_info={"endpoint": endpoint, "keys": {"p256dh": row["p256dh"], "auth": row["auth"]}},
                data=json.dumps({"title": title, "body": body, "target": target}),
                vapid_private_key=config.GUFINN_PUSH_PRIVATE_KEY,
                vapid_claims={"sub": config.GUFINN_ORIGIN},
                timeout=5, ttl=1800, requests_session=transport,
            )
        return 200 <= response.status_code < 300
    except WebPushException as error:
        code = error.response.status_code if error.response is not None else None
        if code in (404, 410):
            remove(endpoint)
        else:
            log.warning("Pengiriman push gagal (%s)", code)
    except (RequestException, ValueError):
        log.warning("Pengiriman push gagal")
    return False


def enqueue(kind):
    if enabled():
        db.connect().execute(
            "INSERT INTO push_pending(kind) SELECT ? WHERE EXISTS (SELECT 1 FROM push_devices)", (kind,)
        )


def tick(now):
    ingat_wa = wa.active() and wa.pengaturan("pengingat_tagihan")
    if not enabled() and not ingat_wa:
        return
    con = db.connect()
    devices = list(con.execute("SELECT * FROM push_devices ORDER BY created_at LIMIT 20")) if enabled() else []
    if not devices and not ingat_wa:
        return
    today = now.date().isoformat()
    if now.hour >= 9 and con.execute(
        "SELECT 1 FROM receivables r WHERE r.due_date=? AND r.amount > "
        "(SELECT COALESCE(SUM(amount),0) FROM receivable_payments WHERE receivable_id=r.id)",
        (today,),
    ).fetchone():
        if devices and db.claim("push_piutang", today):
            enqueue("due")
        if ingat_wa and db.claim("wa_piutang", today):
            semua = [r for r in receivables.list_all() if r["due_date"] and r["amount"] > r["paid"]]
            teks = teks_wa.piutang_jatuh_tempo([r for r in semua if r["due_date"] == today],
                                               sum(r["due_date"] < today for r in semua),
                                               f"{config.GUFINN_ORIGIN}{PAYLOADS['due'][2]}")
            try:
                wa.send_owners(teks)
            except wa.WahaBelumTerkirim:
                db.unclaim("wa_piutang", today)
            except wa.WahaError:
                pass  # Tahan klaim jika pesan mungkin sudah terkirim.
    if not devices:
        return
    con.execute("DELETE FROM push_pending WHERE created_at < datetime('now','-1 day')")
    for _ in range(10):
        event = con.execute(
            "DELETE FROM push_pending WHERE id=(SELECT MIN(id) FROM push_pending) RETURNING kind"
        ).fetchone()
        if not event:
            break
        for device in devices:
            if con.execute("SELECT 1 FROM push_devices WHERE endpoint=?", (device["endpoint"],)).fetchone():
                send(device, event["kind"])


def loop(stop):
    try:
        while not stop.is_set():
            try:
                tick(datetime.now(config.WIB))
            except Exception:
                log.exception("Pemrosesan push gagal")
            stop.wait(15)
    finally:
        db.close()
