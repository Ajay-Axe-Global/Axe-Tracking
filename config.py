"""
Axe-Tracking settings: paths, date window, matching rules, clients.
Passwords live in .env (KEY=value per line), never in the code.
"""
import os
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))

# ─── folders ───────────────────────────────────────────────────────────────────
PROFILES_DIR  = os.path.join(ROOT, "profiles")
DATA_DIR      = os.path.join(ROOT, "data")
TERMINAL_DATA = os.path.join(DATA_DIR, "terminals")     # original terminal files, per day
CLIENT_DATA   = os.path.join(DATA_DIR, "clients")       # original client Excel files, per day
LOG_DIR       = os.path.join(ROOT, "logs")
DB_PATH       = os.path.join(ROOT, "database", "axe_tracking.db")
GMAIL_DIR     = os.path.join(ROOT, "Gmail")

PROFILE_SOURCE = os.path.join(PROFILES_DIR, "chrome_profile_source")     # Google account, client portals
PROFILE_ECT    = os.path.join(PROFILES_DIR, "chrome_profile_ect")
PROFILE_RWG    = os.path.join(PROFILES_DIR, "chrome_user_data_rwg")
# APM: the same browser profile apm2.py uses. APM trusts it as a known device,
# so no emailed login code is asked. Do not run apm2.py and the project at the same time.
# Dev PC: the prototype folder next to the project. Beta: profiles\ inside the project.
_APM_PROTOTYPE = os.path.join(os.path.dirname(ROOT), "chrome_profile_apm2_new")
PROFILE_APM    = (_APM_PROTOTYPE if os.path.isdir(_APM_PROTOTYPE)
                  else os.path.join(PROFILES_DIR, "chrome_profile_apm2_new"))
RWG_SESSION    = os.path.join(PROFILES_DIR, "rwg_session.json")

# ─── date window used by every portal filter ───────────────────────────────────
DAYS_BACK    = 2
DAYS_FORWARD = 15


def default_dates(today=None):
    today = today or date.today()
    return today - timedelta(days=DAYS_BACK), today + timedelta(days=DAYS_FORWARD)


# ─── comparison engine ─────────────────────────────────────────────────────────
MATCH_WINDOW_DAYS = 7        # terminal ETA within +/- this many days of the client ETA
FUZZY_MIN_RATIO   = 0.88     # vessel name similarity for a fuzzy match (0..1)

# ─── clients ───────────────────────────────────────────────────────────────────
# mail_keys: words in the export mail's download link or sender that identify the client
# (all exports arrive in one mailbox; each client is told apart by its own domain in the mail)
CLIENTS = {
    "kuhlman": {"name": "Kuhlman",           "module": "kuhlman", "portal": "portal.kuhlman-global.com",
                "mail_keys": ["kuhlman"]},
    "asia":    {"name": "Asia Express Food", "module": "asia",    "portal": "myfreight.asiaexpressfood.nl",
                "mail_keys": ["asiaexpressfood"]},
    "heumen":     {"name": "Heumen Logistics", "module": "heumen",     "portal": "portal.heumenlogistics.nl",
                   "mail_keys": ["heumenlogistics"]},
    "togetthere": {"name": "Toget There",      "module": "togetthere", "portal": "myfreight.toget-there.com",
                   "mail_keys": ["toget-there"]},
    "seashore":   {"name": "Sea and Shore",    "module": "seashore",   "portal": "myfreight.sea-and-shore.com",
                   "mail_keys": ["sea-and-shore"]},
}

# Portal update (Results -> Update portal): every client gets the arrival date updated;
# these clients get no chat message
CHAT_EXCLUDE = {"asia"}

# UI port: must stay 5001, Google sign-in returns to http://localhost:5001/gmail-fetch
UI_PORT = 5001

# Mailbox that receives the portal exports
EXPORT_MAILBOX     = "backoffice1@myfreight.nl"
EXPORT_MAIL_QUERY  = 'subject:(shipment export) "ready for download"'
EXPORT_WAIT_MIN    = 20      # how long to wait for the export mail after the trigger
EXPORT_POLL_SEC    = 30


# ─── .env ──────────────────────────────────────────────────────────────────────
def _load_env():
    path = os.path.join(ROOT, ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            os.environ.setdefault(key.strip(), val.strip())


_load_env()


def env(key, default=""):
    return os.environ.get(key, default)


for _d in (TERMINAL_DATA, CLIENT_DATA, LOG_DIR, os.path.dirname(DB_PATH), PROFILES_DIR,
           os.path.join(GMAIL_DIR, "tokens")):
    os.makedirs(_d, exist_ok=True)
