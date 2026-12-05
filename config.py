import os

API_ID         = int(os.environ["API_ID"])
API_HASH       = os.environ["API_HASH"]
BOT_TOKEN      = os.environ["BOT_TOKEN"]
MONGO_URI      = os.environ["MONGO_URI"]
OWNER_ID       = int(os.environ.get("OWNER_ID", "0"))
OWNER_USERNAME = os.environ.get("OWNER_USERNAME", "").strip()
BOT_DOMAIN     = os.environ.get("BOT_DOMAIN", "")

# ── QR Mini App ───────────────────────────────────────────────────────────────
# Full HTTPS URL of your GitHub Pages mini app, no trailing slash.
# e.g. https://yourusername.github.io/tg-miniapp
MINIAPP_WEB_URL = os.environ.get("MINIAPP_WEB_URL", "").strip().rstrip("/")

# Origin header value that the GitHub Pages site sends.
# Used for CORS on /api/qr-login.  Set to the same value as MINIAPP_WEB_URL.
ALLOWED_ORIGIN  = os.environ.get("ALLOWED_ORIGIN", MINIAPP_WEB_URL).strip().rstrip("/")
