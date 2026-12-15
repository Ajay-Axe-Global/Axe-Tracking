"""
APM Terminals, version 2: Vessel Schedule search (Maasvlakte II)

Browser start and login copied from APM_NEW.py (works on a colleague's system):
  - StealthyFetcher, google_search=False, no real_chrome, own fresh profile
  - start on the HOMEPAGE first (gets valid Akamai cookies), then the search page
  - login: wait until APM's login page (accounts.apmterminals.com) has fully
    loaded + 2 s, click each field, type at human speed, tick #rm, REAL click
    on #submit (a JS click sends no mouse events and the login is refused 403)

Flow:
  1. Homepage -> cookie banner -> Track & Trace search page
  2. Login if needed (kept in the profile afterwards)
  3. Vessel Schedule -> Region All, Country Netherlands, Location Maasvlakte II
  4. Search -> screenshot -> Playwright Inspector for result selectors

Run:
  python apm2.py
"""
import sys as _sys, os as _os
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import config


import os
import re
import sys
import time
from datetime import date, datetime, timedelta

from scrapling.fetchers import StealthyFetcher

# ─── config ────────────────────────────────────────────────────────────────────

APM_EMAIL    = config.env("APM_EMAIL")
APM_PASSWORD = config.env("APM_PASSWORD")

HOMEPAGE_URL = "https://www.apmterminals.com/en"
SEARCH_URL   = "https://www.apmterminals.com/track-and-trace/search"
LOGIN_HOST   = "accounts.apmterminals.com"

REGION   = "All"
COUNTRY  = "Netherlands"
LOCATION = "APM Terminals Maasvlakte II"

BASE_DIR       = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR    = config.PROFILE_APM
SCREENSHOT_DIR = os.path.join(config.LOG_DIR, "screenshots", "APM")

CSV_DIR        = os.path.join(config.TERMINAL_DATA, "APM")

SEARCH_ATTEMPTS = 3

# Arrival date filter: from = today - DAYS_BACK, to = today + DAYS_FORWARD
DAYS_BACK    = 2
DAYS_FORWARD = 15
INSPECT      = "--inspect" in sys.argv      # open the Inspector at the end


def default_dates(today=None):
    today = today or date.today()
    return today - timedelta(days=DAYS_BACK), today + timedelta(days=DAYS_FORWARD)


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def _closed(err):
    t = str(err).lower()
    return "has been closed" in t or "target closed" in t or "browser closed" in t


def _shot(page, name):
    try:
        os.makedirs(SCREENSHOT_DIR, exist_ok=True)
        path = os.path.join(SCREENSHOT_DIR, name)
        page.screenshot(path=path, timeout=10000)
        return path
    except Exception:
        return ""


def _access_denied(page):
    try:
        return "Access Denied" in page.title()
    except Exception:
        return False


# ─── cookie banner (from APM_NEW.py) ───────────────────────────────────────────
# The banner (.coi-banner) appears a few seconds after load and covers the page.

_COOKIE_SELECTORS = [
    '.coi-banner__accept',
    'button:has-text("Allow all")',
    'button:has-text("Accept All")',
    'button:has-text("Accept all cookies")',
    '#onetrust-accept-btn-handler',
]
_OVERLAY_JS = """() => {
    for (const e of document.querySelectorAll('*')) {
        const s = getComputedStyle(e), r = e.getBoundingClientRect();
        if ((s.position === 'fixed' || s.position === 'absolute') && r.width > 500 && r.height > 300 &&
            s.display !== 'none' && s.visibility !== 'hidden' && (parseInt(s.zIndex || '0') || 0) > 1000)
            return true;
    }
    return false;
}"""
_REMOVE_OVERLAY_JS = """() => {
    let n = 0;
    document.querySelectorAll('*').forEach(e => {
        const s = getComputedStyle(e), r = e.getBoundingClientRect();
        if ((s.position === 'fixed' || s.position === 'absolute') && r.width > 500 && r.height > 300 &&
            (parseInt(s.zIndex || '0') || 0) > 1000) { e.remove(); n++; }
    });
    document.body.style.overflow = 'auto';
    return n;
}"""
_consent = {"done": False}


def _overlay(page):
    try:
        return page.evaluate(_OVERLAY_JS)
    except Exception:
        return False


def handle_cookies(page, wait_s=8):
    if _consent["done"]:
        wait_s = 1.5
    start = time.time()
    shown = False
    while time.time() - start < wait_s:
        hidden = False
        for sel in _COOKIE_SELECTORS:
            try:
                loc = page.locator(sel).first
                if loc.count():
                    if loc.is_visible():
                        shown = True
                        break
                    hidden = True
            except Exception:
                pass
        if shown or _overlay(page):
            shown = True
            break
        if hidden and time.time() - start > 1.5:
            break
        page.wait_for_timeout(400)
    _consent["done"] = True
    if not shown:
        return

    end = time.time() + 10
    while time.time() < end:
        for sel in _COOKIE_SELECTORS:
            try:
                loc = page.locator(sel)
                if not loc.count() or not loc.first.is_visible():
                    continue
                try:
                    loc.first.click(timeout=3000)
                except Exception:
                    page.evaluate("el => el.click()", loc.first.element_handle())
                page.wait_for_timeout(1500)
                if not _overlay(page):
                    log("Cookie banner accepted.")
                    return
            except Exception:
                pass
        page.wait_for_timeout(500)
    if _overlay(page):
        log(f"Cookie banner would not close - removed {page.evaluate(_REMOVE_OVERLAY_JS)} overlay(s).")


# ─── login (from APM_NEW.py) ───────────────────────────────────────────────────

_LOGIN_STATE_JS = r"""() => {
    const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
    const any = sel => Array.from(document.querySelectorAll(sel)).some(vis);
    if (any('.navigation__list--logged-in, .login-header__profile')) return 'in';
    if (any('.navigation__list--logged-out, a#login')) return 'out';
    const els = Array.from(document.querySelectorAll('a, button, span, div, mc-button')).filter(vis);
    for (const e of els) {
        const t = (e.innerText || '').trim();
        if (t.length < 60 && /^welcome\s+(?!to\b)\S+/i.test(t)) return 'in';
    }
    for (const e of els) {
        const t = (e.innerText || '').trim();
        if (t.length < 60 && /^(login\s*\/\s*create account|login to continue search)$/i.test(t)) return 'out';
    }
    return null;
}"""
_LOGIN_ERROR_JS = r"""() => /there has been an error|incorrect|invalid (e-?mail|user|password|credentials)|account (is )?locked/i
    .test(document.body ? document.body.innerText : '')"""


def login_state(page, timeout_s=30):
    """'in', 'out', or None if the page showed neither within timeout_s."""
    end = time.time() + timeout_s
    while True:
        try:
            state = page.evaluate(_LOGIN_STATE_JS)
        except Exception as e:
            if _closed(e):
                raise
            state = None
        if state or time.time() >= end:
            return state
        page.wait_for_timeout(500)


def open_search_page(page):
    if page.url.rstrip("/") != SEARCH_URL:
        page.goto(SEARCH_URL, wait_until="domcontentloaded", timeout=60000)
        handle_cookies(page)


def do_login(page):
    """'ok', 'rejected' (APM said no) or 'failed'."""
    link = page.locator('a#login:visible, .navigation__list--logged-out a:visible, '
                        'a:visible:has-text("Login / Create Account")').first
    try:
        link.wait_for(state="visible", timeout=20000)
        link.click()
        log("Clicked 'Login / Create Account'.")
    except Exception as e:
        if _closed(e):
            raise
        log("Login link not found.")
        return "failed"

    # Wait for APM's own login page before typing anything
    user = page.locator("#usernameInput")
    for _ in range(60):
        page.wait_for_timeout(500)
        try:
            if LOGIN_HOST in page.url and user.count() and user.first.is_visible():
                break
        except Exception as e:
            if _closed(e):
                raise
    else:
        log(f"Login page did not open within 30 s. Screenshot: {_shot(page, 'apm2_login_not_opened.png')}")
        return "failed"

    # Let the page (and its bot-check script) load fully, then act like a person
    try:
        page.wait_for_load_state("load", timeout=20000)
    except Exception:
        pass
    page.wait_for_timeout(2000)
    log("Login page open. Entering the account...")
    user.first.click()
    user.first.fill("")
    user.first.press_sequentially(APM_EMAIL, delay=60)
    page.wait_for_timeout(400)
    pwd = page.locator("#passwordInput, input[type=password]").first
    pwd.wait_for(state="visible", timeout=15000)
    pwd.click()
    pwd.fill("")
    pwd.press_sequentially(APM_PASSWORD, delay=60)
    page.wait_for_timeout(500)
    try:    # "Remember me"
        page.evaluate("() => { const c = document.querySelector('#rm'); if (c && !c.checked) c.click(); }")
    except Exception:
        pass
    page.wait_for_timeout(500)
    page.locator("#submit, button[type=submit]").first.click()     # real click, not JS
    log("Login submitted. Waiting for APM...")

    code_done = False
    for _ in range(90):                 # up to 45 s
        page.wait_for_timeout(500)
        try:
            if LOGIN_HOST in page.url:
                if not code_done and _code_page(page):
                    if not _enter_login_code(page):
                        return "failed"
                    code_done = True
                    continue
                if page.evaluate(_LOGIN_ERROR_JS):
                    log(f"APM refused the login. Screenshot: {_shot(page, 'apm2_login_rejected.png')}")
                    return "rejected"
                continue
            if "apmterminals.com" in page.url and login_state(page, 2) == "in":
                log("Login successful.")
                return "ok"
        except Exception as e:
            if _closed(e):
                raise
    log(f"Sign-in did not finish within 45 s. Screenshot: {_shot(page, 'apm2_login_timeout.png')}")
    return "failed"


# APM's new-device check: "Enter your code", sent to the account mailbox
_CODE_INPUT = ("input:visible:not(#usernameInput):not(#passwordInput):not([type=password])"
               ":not([type=checkbox]):not([type=hidden])")


def _code_page(page):
    try:
        return "enter your code" in page.inner_text("body", timeout=1000).lower()
    except Exception:
        return False


def _enter_login_code(page):
    """Ask for the emailed APM code (UI popup or console), type it, click Log in.
    Once accepted, APM remembers this browser profile and stops asking."""
    log(f"APM sent a login code to {APM_EMAIL}. Screenshot: {_shot(page, 'apm2_code_page.png')}")
    from common import ask_code
    code = ask_code("APM", f"Enter the APM login code sent to {APM_EMAIL}: ").strip()
    if not code:
        log("No APM code given.")
        return False
    box = page.locator(_CODE_INPUT).first
    try:
        box.click()
        box.fill("")
        box.press_sequentially(code, delay=80)
        page.wait_for_timeout(500)
        btn = page.locator('button:visible:has-text("Log in"), #submit:visible, button[type=submit]:visible').first
        btn.click()
        log("APM code submitted.")
        return True
    except Exception as e:
        if _closed(e):
            raise
        log(f"Could not enter the APM code ({e}). Screenshot: {_shot(page, 'apm2_code_failed.png')}")
        return False


def ensure_logged_in(page):
    """True when the search page is open and signed in. Tries the login at most twice."""
    log("Checking login state...")
    for attempt in (1, 2):
        state = login_state(page, 30)
        if state is None:
            log("Page showed neither 'Welcome' nor 'Login' within 30 s - loading it again.")
            page.goto(SEARCH_URL, wait_until="domcontentloaded", timeout=60000)
            handle_cookies(page)
            state = login_state(page, 30)
        if state == "in":
            open_search_page(page)
            if login_state(page, 30) == "in":
                log("Logged in.")
                return True
            continue
        if state is None:
            log(f"Login state still unknown. Screenshot: {_shot(page, 'apm2_login_state_unknown.png')}")
            continue
        log("Not logged in. Logging in...")
        result = do_login(page)
        if result == "ok":
            open_search_page(page)
            if login_state(page, 30) == "in":
                return True
        if result == "rejected":
            if attempt == 2:
                log("APM refused the login twice. Wait ~30 min before retrying.")
                return False
            log("Trying once more in 10 s.")
            page.wait_for_timeout(10000)
        log(f"Login attempt {attempt}/2 did not get through.")
        page.goto(SEARCH_URL, wait_until="domcontentloaded", timeout=60000)
        handle_cookies(page)
    return False


# ─── Vessel Schedule filters ───────────────────────────────────────────────────

def open_vessel_schedule(page):
    log("Opening Vessel Schedule...")
    tab = page.locator('button[aria-label="Vessel Schedule"]')
    if not tab.count():
        tab = page.get_by_text("Vessel Schedule")
    tab.first.wait_for(state="visible", timeout=30000)
    tab.first.click()
    page.get_by_role("textbox", name="Region").first.wait_for(state="visible", timeout=20000)
    page.wait_for_timeout(1000)


def _choose(page, field, option):
    """Open a dropdown (mc-select) by its label and click the visible option."""
    box = page.get_by_role("textbox", name=field).first
    box.wait_for(state="visible", timeout=15000)
    box.click()
    page.wait_for_timeout(800)

    for o in page.get_by_role("option", name=option, exact=True).all():
        try:
            if o.is_visible():
                o.click()
                break
        except Exception:
            continue
    else:
        raise RuntimeError(f"option '{option}' not visible in '{field}'")

    page.wait_for_timeout(1000)               # next dropdown loads its options from this choice
    try:
        value = box.input_value().strip()
    except Exception:
        value = "?"
    log(f"  {field.rstrip('*'):<9}: {value}")


def set_filters(page):
    _choose(page, "Region", REGION)
    _choose(page, "Country", COUNTRY)
    _choose(page, "Location*", LOCATION)


# ─── search ────────────────────────────────────────────────────────────────────

ERROR_SELECTORS = 'mc-notification[appearance="error"], [role="alert"], .notification--error'


def _error_text(page):
    try:
        for e in page.locator(ERROR_SELECTORS).all():
            if e.is_visible():
                text = re.sub(r"\s+", " ", e.inner_text()).strip()
                if text:
                    return text
    except Exception:
        pass
    return ""


def click_search(page):
    for sel in ('mc-button:visible:has-text("Search")', 'button:visible:has-text("Search")'):
        try:
            btn = page.locator(sel).first
            if btn.count() and btn.is_visible():
                btn.scroll_into_view_if_needed()
                btn.click()
                return True
        except Exception:
            pass
    return False


def search(page):
    for attempt in range(1, SEARCH_ATTEMPTS + 1):
        log(f"Clicking Search (attempt {attempt})...")
        click_search(page)
        try:
            page.wait_for_load_state("networkidle", timeout=20000)
        except Exception:
            pass
        page.wait_for_timeout(3000)

        if _access_denied(page):
            log(f"Access Denied after Search. Screenshot: {_shot(page, 'apm2_access_denied.png')}")
            return False
        err = _error_text(page)
        if not err:
            log("Search done, no error shown.")
            return True

        log(f"Site error: {err[:200]}")
        _shot(page, f"apm2_search_error_{attempt}.png")
        if attempt < SEARCH_ATTEMPTS:
            page.wait_for_timeout(5000 * attempt)
            page.goto(SEARCH_URL, wait_until="domcontentloaded", timeout=60000)
            handle_cookies(page)
            open_vessel_schedule(page)
            set_filters(page)
    return False


# ─── arrival date filter + CSV ────────────────────────────────────────────────

_MONTHS = ["January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December"]
_MONTH_RE = re.compile(r"(" + "|".join(_MONTHS) + r"|" +
                       "|".join(m[:3] for m in _MONTHS) + r")\w*\s+(\d{4})", re.I)


def _calendar_month(page):
    """(year, month) shown in the open date picker, or None."""
    # only text that is just "December 2026" (table cells read "28 Nov 2026 09:53 PM")
    heads = page.get_by_text(re.compile(r"^\s*" + _MONTH_RE.pattern + r"\s*$", re.I)).filter(visible=True)
    for i in range(min(heads.count(), 10)):
        try:
            m = _MONTH_RE.search(heads.nth(i).inner_text(timeout=1000))
        except Exception:
            continue
        if m:
            name = m.group(1)[:3].lower()
            month = next(n for n, full in enumerate(_MONTHS, 1) if full[:3].lower() == name)
            return int(m.group(2)), month
    return None


def _move_month(page, forward):
    pat = re.compile(r"next|chevron-right|arrow-right" if forward
                     else r"prev|chevron-left|arrow-left", re.I)
    btn = page.get_by_role("button", name=pat).filter(visible=True)
    btn.first.click(timeout=5000)
    page.wait_for_timeout(400)


def _pick_day(page, target):
    """Go to the target month in the open calendar, then click the day."""
    for _ in range(24):
        shown = _calendar_month(page)
        if shown is None:
            log("  CHECK: calendar month not readable, clicking the day in the shown month.")
            break
        diff = (target.year - shown[0]) * 12 + (target.month - shown[1])
        if diff == 0:
            break
        _move_month(page, diff > 0)
    days = page.get_by_role("button", name=str(target.day), exact=True).filter(visible=True)
    days.first.wait_for(state="visible", timeout=8000)
    # Days of the previous month (high numbers) come first, of the next month (low numbers)
    # last: pick the copy that belongs to the shown month.
    (days.last if target.day > 15 and days.count() > 1 else days.first).click()
    page.wait_for_timeout(600)


def _date_fields(page):
    return page.locator("mc-input-date").filter(visible=True)


def _field_value(field):
    try:
        inp = field.locator("input").first
        return inp.input_value(timeout=2000).strip()
    except Exception:
        try:
            return " ".join(field.inner_text(timeout=2000).split())
        except Exception:
            return "?"


def set_arrival_dates(page, date_from, date_to):
    log(f"Arrival filter: {date_from:%d-%m-%Y} to {date_to:%d-%m-%Y}")
    page.get_by_role("button", name="Search and filter").first.click()
    page.wait_for_timeout(1000)

    fields = _date_fields(page)
    fields.first.wait_for(state="visible", timeout=15000)
    if fields.count() < 2:
        raise RuntimeError(f"expected 2 arrival date fields, found {fields.count()}")

    for idx, (label, target) in enumerate((("From", date_from), ("To", date_to))):
        field = _date_fields(page).nth(idx)
        field.locator(".field").first.click()
        page.wait_for_timeout(800)
        _pick_day(page, target)
        log(f"  {label}: {_field_value(_date_fields(page).nth(idx))}")

    page.get_by_role("button", name="Apply").filter(visible=True).first.click()
    log("  Applied.")
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        pass
    page.wait_for_timeout(2000)


def download_csv(page, date_from, date_to):
    os.makedirs(CSV_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(CSV_DIR, f"APM_VesselSchedule_{date_from:%d-%m-%Y}_to_"
                                 f"{date_to:%d-%m-%Y}_{stamp}.csv")
    btn = page.get_by_role("button", name="file-csv").filter(visible=True).first
    btn.wait_for(state="visible", timeout=20000)
    for attempt in (1, 2):
        try:
            with page.expect_download(timeout=30000) as dl:
                btn.click()
            dl.value.save_as(path)
            log(f"CSV saved -> {path}")
            return path
        except Exception as e:
            log(f"CSV download attempt {attempt}/2 failed: {str(e)[:120]}")
            page.wait_for_timeout(2000)
    return None


# ─── window size ───────────────────────────────────────────────────────────────

def _screen_size():
    """Usable screen size in Windows' scaled pixels (what the page should use).
    Scrapling fixes the page at 1920x1080, which looks zoomed in and cut off
    when Windows display scaling is 125% / 150%."""
    try:
        import ctypes
        user32 = ctypes.windll.user32       # this process is not DPI-aware: values are scaled
        return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    except Exception:
        return 1366, 768


def _fit_viewport(page):
    w, h = _screen_size()
    size = {"width": max(1024, w - 20), "height": max(600, h - 150)}   # minus taskbar + browser bar
    try:
        page.set_viewport_size(size)
        log(f"Page size set to {size['width']}x{size['height']} (screen {w}x{h}).")
    except Exception:
        pass


# ─── main ──────────────────────────────────────────────────────────────────────

def page_action(page):
    page.set_default_timeout(60000)
    _fit_viewport(page)
    try:
        handle_cookies(page)
        if _access_denied(page):                # Akamai sometimes blocks a direct load
            log("Access Denied - going through the homepage again.")
            page.goto(HOMEPAGE_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            handle_cookies(page)

        page.goto(SEARCH_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2000)
        handle_cookies(page)
        if _access_denied(page):
            log(f"BLOCKED: Access Denied on the search page. Screenshot: {_shot(page, 'apm2_access_denied.png')}")
            return

        if not ensure_logged_in(page):
            log("Login failed - stopping. See the screenshot above.")
            _pause(page)
            return

        open_vessel_schedule(page)
        set_filters(page)
        if not search(page):
            log("Search did not finish cleanly - stopping.")
            _pause(page)
            return

        date_from, date_to = default_dates()
        set_arrival_dates(page, date_from, date_to)
        log(f"Filtered screenshot: {_shot(page, 'apm2_filtered.png')}")
        path = download_csv(page, date_from, date_to)
        log("DONE." if path else "CSV was not downloaded.")

        RESULT["csv"] = path
        if INSPECT:
            print("\n  Inspector open. Click 'Resume' (F8) to close the browser.")
            page.pause()
    except Exception as e:
        if _closed(e):
            log("Browser was closed.")
            return
        log(f"ERROR: {str(e)[:200]}  Screenshot: {_shot(page, 'apm2_error.png')}")
        _pause(page)


RESULT = {"csv": None}


def _pause(page):
    """Inspector only when run by hand with --inspect; unattended runs never block."""
    if INSPECT:
        page.pause()


def run():
    """Returns the downloaded CSV path, or None."""
    RESULT["csv"] = None
    log(f"Profile : {PROFILE_DIR}")
    log(f"Filters : Region={REGION}, Country={COUNTRY}, Location={LOCATION}")
    _consent["done"] = False
    try:
        StealthyFetcher.fetch(
            HOMEPAGE_URL,               # homepage first: gets valid Akamai cookies
            headless=False,
            solve_cloudflare=False,
            google_search=False,
            user_data_dir=PROFILE_DIR,
            wait=5,
            page_action=page_action,
            extra_flags=["--hide-crash-restore-bubble"],
        )
    except Exception as e:
        log(f"Browser error: {str(e)[:200]}")
    return RESULT["csv"]


if __name__ == "__main__":
    run()
