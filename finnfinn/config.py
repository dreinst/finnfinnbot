import os
from zoneinfo import ZoneInfo

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
# Gufinn berjalan lewat web dan WhatsApp. Jalur Telegram (bot, Mini App, laporan) mati kecuali dinyalakan sengaja.
TELEGRAM_ENABLED = os.environ.get("TELEGRAM_ENABLED", "0") == "1"
_owners = [int(x) for x in os.environ.get("OWNER_IDS", "").split(",") if x.strip()]
OWNER_IDS = set(_owners)
FIRST_OWNER = _owners[0] if _owners else None
WEBAPP_URL = os.environ.get("WEBAPP_URL", "http://localhost:8080")
DB_PATH = os.environ.get("DB_PATH", "/data/finnfinn.db")
PORT = int(os.environ.get("PORT", "8080"))
OCR_ENABLED = os.environ.get("OCR", "on").lower() not in ("off", "0", "false", "no")
BACKUP_TO_TELEGRAM = os.environ.get("BACKUP_TO_TELEGRAM", "0") == "1"
DEV_NO_AUTH = os.environ.get("DEV_NO_AUTH", "0") == "1"
GUFINN_ACCESS_HASH = os.environ.get("GUFINN_ACCESS_HASH", "")
GUFINN_ORIGIN = os.environ.get("GUFINN_ORIGIN", WEBAPP_URL).rstrip("/")
GUFINN_TEST_UNTIL = int(os.environ.get("GUFINN_TEST_UNTIL") or "0")
GUFINN_PUSH_PUBLIC_KEY = os.environ.get("GUFINN_PUSH_PUBLIC_KEY", "")
GUFINN_PUSH_PRIVATE_KEY = os.environ.get("GUFINN_PUSH_PRIVATE_KEY", "")
GUFINN_PUSH_CONTACT = os.environ.get("GUFINN_PUSH_CONTACT", "").strip()  # email kontak VAPID (opsional)
GUFINN_OWNER_NAME = os.environ.get("GUFINN_OWNER_NAME", "Pemilik")
GUFINN_AI_BASE_URL = os.environ.get("GUFINN_AI_BASE_URL", "").rstrip("/")
GUFINN_AI_API_KEY = os.environ.get("GUFINN_AI_API_KEY", "")
GUFINN_AI_MODEL = os.environ.get("GUFINN_AI_MODEL", "")
GUFINN_AI_TIMEOUT = max(5, min(int(os.environ.get("GUFINN_AI_TIMEOUT") or "45"), 120))
WIB = ZoneInfo("Asia/Jakarta")


def nomor_wa(s):
    """Nomor WhatsApp apa pun bentuknya (08…, +62…, 62…, 8…) jadi digit berawalan 62; '' kalau tidak masuk akal."""
    s = str(s or "").strip()
    d = "".join(c for c in s if c.isdigit())
    if s.startswith("+") or d.startswith("00"):
        d = d[2:] if d.startswith("00") else d  # kode negara sudah ditulis: +81…, 0081…
    elif d.startswith("0"):
        d = "62" + d[1:]
    elif d.startswith("8"):
        d = "62" + d
    if d.startswith("620"):
        d = "62" + d[3:]  # +62 0812… atau 62 0812…
    return d if 9 <= len(d) <= 15 else ""


# WhatsApp lewat WAHA. Jalur ini hanya hidup kalau URL, kunci API, kunci HMAC, dan nomor pemilik terisi semua.
WAHA_URL = os.environ.get("WAHA_URL", "").rstrip("/")
WAHA_API_KEY = os.environ.get("WAHA_API_KEY", "")
WAHA_SESSION = os.environ.get("WAHA_SESSION", "") or "gufinn"
WA_HMAC = os.environ.get("WA_HMAC", "")
WA_OWNERS = [n for n in (nomor_wa(x) for x in os.environ.get("WA_OWNERS", "").split(",")) if n]
WA_STT = os.environ.get("WA_STT", "on").lower() not in ("off", "0", "false", "no")
# Folder stiker WebP (01.webp sampai 36.webp) di volume data. Tidak ada folder atau berkas: stiker dilewati.
GUFINN_STIKER_DIR = os.environ.get("GUFINN_STIKER_DIR", "/data/stiker")
