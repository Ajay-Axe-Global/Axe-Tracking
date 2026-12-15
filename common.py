"""
Shared helpers: vessel / terminal / operator normalisation and date parsing.
Used by the terminal normalisers, the client parsers and the engine.
"""
import re
from datetime import datetime

# ─── vessel names ──────────────────────────────────────────────────────────────

_PREFIX = re.compile(r"^(M/?V|MV|MS|M/S)\s+")


def norm_vessel(name):
    """'Cma Cgm Rio-Grande ' -> 'CMA CGM RIO GRANDE'. '' for blank / '-'."""
    if not name:
        return ""
    s = str(name).upper().replace(" ", " ").replace("\xa0", " ")
    s = re.sub(r"[^A-Z0-9]+", " ", s).strip()
    s = _PREFIX.sub("", s)
    return re.sub(r"\s+", " ", s)


def blank(v):
    return v is None or str(v).strip() in ("", "-", "--", "n/a", "N/A", "None")


# ─── terminals ─────────────────────────────────────────────────────────────────
# Canonical terminal labels used in master_visits.terminal and input dest_terminal.

def norm_terminal(text):
    """Client 'Dest terminal pick-up' (multi-line address) or terminal name -> label.
    Returns 'Delta II', 'Delta', 'Euromax', 'RWG', 'APM' or None."""
    if blank(text):
        return None
    t = str(text).split("\n")[0].upper()
    if "EUROMAX" in t:
        return "Euromax"
    if "DELTA II" in t or "DELTA 2" in t or "DDE" in t.split():
        return "Delta II"
    if "DELTA" in t or t.strip() in ("ECT", "ECT DELTA"):
        return "Delta"
    if "WORLD GATEWAY" in t or "RWG" in t:
        return "RWG"
    if "APM" in t or "MAASVLAKTE II" in t or "MVII" in t:
        return "APM"
    return None


# ─── operators / carriers ──────────────────────────────────────────────────────
# Family codes so a client carrier ("Maersk Line Netherlands B.V.") and a terminal
# operator code ("MAE", "HLC - MAE") can be compared for the fuzzy match.

_FAMILIES = {
    "MAERSK": "MAERSK", "MAE": "MAERSK", "MSK": "MAERSK", "SEALAND": "MAERSK",
    "HAPAG": "HAPAG", "HLC": "HAPAG", "HLAG": "HAPAG",
    "CMA": "CMA", "CGM": "CMA", "ANL": "CMA", "APL": "CMA",
    "COSCO": "COSCO", "COS": "COSCO", "OOCL": "COSCO", "OOL": "COSCO",
    "ONE": "ONE", "OCEAN NETWORK": "ONE",
    "MSC": "MSC", "MEDITERRANEAN": "MSC",
    "EVERGREEN": "EVERGREEN", "EMC": "EVERGREEN", "EVG": "EVERGREEN",
    "YANG MING": "YANGMING", "YML": "YANGMING", "YMG": "YANGMING",
    "HMM": "HMM", "HYUNDAI": "HMM",
    "ZIM": "ZIM",
}


def operator_families(text):
    """Set of carrier families named in text ('HLC - MAE' -> {'HAPAG','MAERSK'})."""
    if blank(text):
        return set()
    t = " " + re.sub(r"[^A-Z0-9]+", " ", str(text).upper()) + " "
    return {fam for key, fam in _FAMILIES.items() if f" {key} " in t}


# ─── dates ─────────────────────────────────────────────────────────────────────

_FORMATS = (
    "%d-%m-%Y %H:%M", "%d-%m-%Y", "%d/%m/%Y %H:%M", "%d/%m/%Y",
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
    "%d %b %Y - %I:%M %p", "%d %b %Y %I:%M %p", "%d %b %Y %H:%M", "%d %b %Y",
    "%d-%m-%Y %H:%M:%S",
)


def parse_dt(value):
    """Any date value -> datetime, or None. Handles '18 Dec 2026 - 03:00  PM'."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    s = str(value).replace(" ", " ").replace("\xa0", " ").strip()
    s = re.sub(r"\s+", " ", s)
    if blank(s):
        return None
    if " - " in s and re.search(r"\d{2}-\d{2}-\d{4} \d{2}:\d{2} - ", s):
        s = s.split(" - ")[0]          # time slot '17-12-2026 08:30 - 17-12-2026 16:00'
    for fmt in _FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def parse_ect_dt(value, ref):
    """ECT shows 'Thu 10/12 08:25' (no year). Pick the year that puts the date
    closest to ref (the extraction time)."""
    if blank(value):
        return None
    m = re.search(r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\s+(\d{1,2}):(\d{2})", str(value))
    if not m:
        return None
    d, mo, y, hh, mm = m.groups()
    if y:
        y = int(y) + (2000 if len(y) == 2 else 0)
        return datetime(y, int(mo), int(d), int(hh), int(mm))
    best = None
    for year in (ref.year - 1, ref.year, ref.year + 1):
        try:
            cand = datetime(year, int(mo), int(d), int(hh), int(mm))
        except ValueError:
            continue
        if best is None or abs(cand - ref) < abs(best - ref):
            best = cand
    return best


def iso(dt):
    return dt.isoformat(timespec="minutes") if dt else None


# ─── MFA / authenticator codes ─────────────────────────────────────────────────
# A terminal script that needs a code calls ask_code(). Started from the UI (env
# AXE_UI=1) the request goes to the UI as a popup; run by hand in a terminal it
# asks with input(). The answer comes back through logs/_mfa_response.json.

import json as _json
import os as _os
import sys as _sys
import time as _time
import uuid as _uuid


def _mfa_files():
    import config
    return (_os.path.join(config.LOG_DIR, "_mfa_request.json"),
            _os.path.join(config.LOG_DIR, "_mfa_response.json"))


CODE_TIMEOUT_S = 300


def clear_code_request():
    """Remove any request/response left over from an earlier run."""
    for path in _mfa_files():
        try:
            _os.remove(path)
        except OSError:
            pass


def pending_code_request():
    """The open code request (for the UI), or None. A request older than the
    wait time is stale (its run ended without cleaning up) and is removed."""
    req, _ = _mfa_files()
    try:
        with open(req, encoding="utf-8") as f:
            data = _json.load(f)
    except Exception:
        return None
    try:
        asked = _time.mktime(_time.strptime(data.get("asked_at", ""), "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        asked = 0
    if _time.time() - asked > CODE_TIMEOUT_S + 60:
        clear_code_request()
        return None
    return data


def answer_code_request(request_id, code):
    """Called by the UI. code '' means 'entered in the browser instead'."""
    req, resp = _mfa_files()
    cur = pending_code_request()
    if not cur or cur.get("id") != request_id:
        return False
    with open(resp, "w", encoding="utf-8") as f:
        _json.dump({"id": request_id, "code": (code or "").strip()}, f)
    return True


def ask_code(source, prompt, timeout_s=CODE_TIMEOUT_S):
    """Ask for an authenticator code. Returns the code, or '' (enter it in the browser)."""
    if _os.environ.get("AXE_UI") != "1":
        # note: on Windows the NUL device also reports isatty(); input() then hits EOF
        if _sys.stdin and _sys.stdin.isatty():
            try:
                return input(prompt).strip()
            except EOFError:
                return ""
        return ""

    req, resp = _mfa_files()
    rid = _uuid.uuid4().hex
    if _os.path.exists(resp):
        _os.remove(resp)
    with open(req, "w", encoding="utf-8") as f:
        _json.dump({"id": rid, "source": source, "prompt": prompt.strip(),
                    "asked_at": _time.strftime("%Y-%m-%dT%H:%M:%S")}, f)
    print(f"  Waiting for the {source} code in the Axe-Tracking UI (popup)...", flush=True)
    end = _time.time() + timeout_s
    try:
        while _time.time() < end:
            try:
                with open(resp, encoding="utf-8") as f:
                    data = _json.load(f)
                if data.get("id") == rid:
                    code = data.get("code", "")
                    print("  Code received from the UI." if code else
                          "  UI: code will be entered in the browser.", flush=True)
                    return code
            except (FileNotFoundError, ValueError):
                pass
            _time.sleep(1)
        print("  No code entered in the UI within 5 minutes.", flush=True)
        return ""
    finally:
        for p in (req, resp):
            try:
                _os.remove(p)
            except OSError:
                pass


# ─── shared Google profile status (client portals) ─────────────────────────────

def _profile_status_file():
    import config
    return _os.path.join(config.PROFILES_DIR, "source_profile_status.json")


def mark_profile(ok, email="", note=""):
    """Record whether the shared Google profile is signed in (setup or a portal login)."""
    with open(_profile_status_file(), "w", encoding="utf-8") as f:
        _json.dump({"ok": bool(ok), "email": email, "note": note,
                    "at": _time.strftime("%Y-%m-%dT%H:%M:%S")}, f)


def profile_status():
    """missing | ready | needs_setup | unknown, for the dashboard and the client runs."""
    import config
    if not _os.path.isdir(config.PROFILE_SOURCE):
        return {"state": "missing", "note": "No Google profile on this machine yet."}
    try:
        with open(_profile_status_file(), encoding="utf-8") as f:
            st = _json.load(f)
    except Exception:
        return {"state": "unknown", "note": "Profile found but not checked yet."}
    return dict(st, state="ready" if st.get("ok") else "needs_setup")
