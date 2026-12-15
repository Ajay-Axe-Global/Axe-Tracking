"""
RWG tracking, version 2.

Flow (selectors from the Playwright recording):
  1. RWG login page -> accept cookies -> IAMConnected button
  2. IAMConnected: username + password -> Sign in
  3. OTP: "Enter Code" + "Do not challenge me" -> Check
  4. Status -> Object Status
  5. Filter: ArrivalAfter = today - 2 days, DepartureBefore = today + 15 days -> Go
  6. Cloudflare "I am not a robot" (Turnstile) solved with Scrapling's stealth solver
  7. Result page: Show 100 entries
  8. Click Excel and save the file to RWG\\excel\\

Run:
  python rwg2.py                           (dates from today: -2 days to +15 days)
  python rwg2.py 10-12-2026 27-12-2026     (optional: fixed dates, dd-mm-yyyy)
"""
import sys as _sys, os as _os
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import config


import os
import sys
import json
import time
import logging
from datetime import date, datetime, timedelta

from scrapling.fetchers import StealthySession

# ─── config ────────────────────────────────────────────────────────────────────

LOGIN_URL  = "https://rwgservices.rwg.nl/User/UserLogin"
START_URL  = "https://rwgservices.rwg.nl/Status/ContainerStatusActual"  # redirects to login if no session
RESULT_URL = "https://rwgservices.rwg.nl/Status/ObjectStatusResult"
RWG_HOST   = "rwgservices.rwg.nl"
IAM_DOMAIN = "iamconnected.eu"

IAM_USERNAME = config.env("RWG_USERNAME")
IAM_PASSWORD = config.env("RWG_PASSWORD")

BASE_DIR       = os.path.dirname(os.path.abspath(__file__))
USER_DATA      = config.PROFILE_RWG   # same profile as v1, keeps the login
SCREENSHOT_DIR = os.path.join(config.LOG_DIR, "screenshots", "RWG")
SESSION_FILE   = config.RWG_SESSION           # same session file as v1
EXCEL_DIR      = os.path.join(config.TERMINAL_DATA, "RWG")

# Date window, counted from the day the script runs
DAYS_BACK    = 2    # ArrivalAfter    = today - 2 days
DAYS_FORWARD = 15   # DepartureBefore = today + 15 days
DATE_FORMAT  = "%d-%m-%Y"   # format the RWG date boxes use, e.g. 20-12-2026


def default_dates(today=None):
    """Return (arrival_after, departure_before) as dates for the given day."""
    today = today or date.today()
    return today - timedelta(days=DAYS_BACK), today + timedelta(days=DAYS_FORWARD)


# ─── helpers ───────────────────────────────────────────────────────────────────

def _visible(locator, timeout_ms=3000):
    """True if the first match becomes visible within timeout_ms."""
    try:
        locator.first.wait_for(state="visible", timeout=timeout_ms)
        return True
    except Exception:
        return False


def _wait_loaded(page, timeout_ms=30000):
    """Wait until the page has fully loaded (all resources), then let scripts run."""
    try:
        page.wait_for_load_state("load", timeout=timeout_ms)
    except Exception:
        pass
    _settle(page)


def _settle(page, timeout_ms=15000):
    """Wait for the network to go quiet, without failing if it never does."""
    try:
        page.wait_for_load_state("networkidle", timeout=timeout_ms)
    except Exception:
        pass
    page.wait_for_timeout(500)


def _type(locator, text):
    """Type key by key so Okta forms register the value, then leave the field."""
    locator.click()
    locator.fill("")
    locator.press_sequentially(text, delay=60)
    locator.press("Tab")


def _on_rwg(url):
    return RWG_HOST in url and "UserLogin" not in url and IAM_DOMAIN not in url


def _screenshot(page, name):
    os.makedirs(SCREENSHOT_DIR, exist_ok=True)
    path = os.path.join(SCREENSHOT_DIR, name)
    try:
        page.screenshot(path=path)
        print(f"  Screenshot -> {path}")
    except Exception:
        pass


def _ask(prompt):
    """Authenticator code: popup in the Axe-Tracking UI, or the terminal when run by hand."""
    from common import ask_code
    return ask_code("RWG", prompt)


# ─── step 1-3: login ───────────────────────────────────────────────────────────

def _load_session(page):
    """Add the saved cookies (from v1 or an earlier v2 run) before the first page load."""
    if not os.path.exists(SESSION_FILE):
        print("  No saved session, a fresh login is needed.")
        return
    try:
        with open(SESSION_FILE, encoding="utf-8") as f:
            state = json.load(f)
        cookies = state.get("cookies", []) if isinstance(state, dict) else state
        if cookies:
            page.context.add_cookies(cookies)
            print(f"  Saved session loaded <- {SESSION_FILE} ({len(cookies)} cookies)")
    except Exception as e:
        print(f"  Session load error: {e}")


def _save_session(page):
    try:
        page.context.storage_state(path=SESSION_FILE)
        print(f"  Session saved -> {SESSION_FILE}")
    except Exception as e:
        print(f"  Session save error: {e}")


def _accept_cookies(page):
    """Click the cookie banner's Accept. The button can sit outside the viewport,
    where a normal click times out, so it is clicked in the page with JavaScript."""
    btn = page.locator('button[data-hook="cookie-consent-confirm"], button[data-action="acceptAll"]')
    try:
        if btn.count() == 0:
            return
        print("  Accepting cookies...")
        btn.first.evaluate("el => el.click()")
        page.wait_for_timeout(500)
    except Exception as e:
        print(f"  Cookie banner not clicked: {e}")


def _login(page):
    """Log in through IAMConnected. Returns True when on the RWG portal."""
    for attempt in range(1, 4):
        url = page.url
        print(f"\n  [login {attempt}] {url[:90]}")

        if _on_rwg(url):
            print("  Already logged in (saved session).")
            _accept_cookies(page)
            return True

        # 1. RWG login page -> IAMConnected button
        if "UserLogin" in url:
            _accept_cookies(page)
            print("  Clicking IAMConnected login...")
            sso = page.locator('a[href="/User/UserSignInIAMConnected"]')
            if _visible(sso, 5000):
                sso.first.click()
            else:
                page.locator("div").filter(has_text="Click on the button below to").nth(4).click()
            _settle(page)

        # 2. Username + password
        if IAM_DOMAIN in page.url:
            user_box = page.get_by_role("textbox", name="Username")
            if _visible(user_box, 8000):
                print("  Entering username and password...")
                _type(user_box.first, IAM_USERNAME)
                _type(page.get_by_role("textbox", name="Password").first, IAM_PASSWORD)
                page.wait_for_timeout(300)
                print("  Clicking Sign in...")
                page.get_by_role("button", name="Sign in").first.click()
                _settle(page)

            # 3. OTP
            code_box = page.get_by_role("textbox", name="Enter Code")
            if _visible(code_box, 10000):
                print("  OTP screen detected.")
                try:
                    page.get_by_text("Do not challenge me on this").first.click(timeout=3000)
                    print("  Ticked 'Do not challenge me on this device'.")
                except Exception:
                    pass
                code = _ask("  Enter RWG Authenticator Code: ")
                if code:
                    code_box.first.click()
                    code_box.first.fill(code)
                    page.get_by_role("button", name="Check").first.click()
                else:
                    print("  No code entered. Enter it in the browser.")

            else:
                err = page.locator('.o-form-error-container, [role="alert"]')
                if _visible(err, 500):
                    print(f"  Sign-in error: {err.first.inner_text().strip()}")

        # Wait for the redirect back to RWG. page.wait_for_url keeps the browser
        # connection alive; time.sleep froze it, so page.url stayed stale for 30s+.
        print("  Waiting for the RWG dashboard...")
        try:
            page.wait_for_url(_on_rwg, timeout=90000)
        except Exception:
            print(f"  Still not on RWG after 90s: {page.url[:90]}")
            continue
        _wait_loaded(page)
        print(f"  Logged in -> {page.url[:90]}")
        _save_session(page)
        return True

    _screenshot(page, "rwg2_login_failed.png")
    return False


# ─── step 4-5: Status -> Object Status -> filter ──────────────────────────────

def _set_date(page, textbox_name, value):
    """Type a full date (dd-mm-yyyy) into a date box. Typing works across month
    ends, where clicking a day number in the calendar could pick the wrong month."""
    text = value.strftime(DATE_FORMAT)
    box = page.get_by_role("textbox", name=textbox_name).first
    box.wait_for(state="visible", timeout=15000)

    try:
        box.click()
        box.press("Control+a")
        box.press_sequentially(text, delay=40)
        box.press("Escape")          # close the calendar popup
        page.wait_for_timeout(300)
    except Exception as e:
        print(f"  {textbox_name}: typing failed ({e}), setting it directly.")

    if box.input_value().strip() != text:
        # Read-only box or the picker reformatted it: set the value in the page
        box.evaluate(
            """(el, v) => {
                el.removeAttribute('readonly');
                el.value = v;
                el.dispatchEvent(new Event('input',  {bubbles: true}));
                el.dispatchEvent(new Event('change', {bubbles: true}));
                if (window.jQuery) {
                    const $el = window.jQuery(el);
                    if ($el.datepicker) { try { $el.datepicker('update', v); } catch (e) {} }
                    $el.trigger('change');
                }
            }""",
            text,
        )
        page.wait_for_timeout(300)

    got = box.input_value().strip()
    status = "OK" if got == text else f"MISMATCH (wanted {text})"
    print(f"  {textbox_name}: {got}  {status}")
    return got == text


def _open_object_status(page):
    print("\n  Opening Status -> Object Status...")
    status = page.get_by_role("link", name="Status", exact=True).first
    status.wait_for(state="visible", timeout=30000)
    status.click()
    obj = page.get_by_role("link", name="Object Status").first
    obj.wait_for(state="visible", timeout=15000)
    obj.click()
    _wait_loaded(page)
    # The filter form appears only after the page has fully loaded
    print("  Waiting for the filter form...")
    page.get_by_role("textbox", name="ArrivalAfter").first.wait_for(state="visible", timeout=60000)
    page.get_by_role("button", name="Go").first.wait_for(state="visible", timeout=30000)
    print("  Filter form ready.")


def _apply_filter(page, arrival, departure):
    print("  Setting date filter...")
    ok_a = _set_date(page, "ArrivalAfter", arrival)
    ok_d = _set_date(page, "DepartureBefore", departure)
    if not (ok_a and ok_d):
        _screenshot(page, "rwg2_dates.png")
        print("  WARNING: a date box does not show the expected date, see rwg2_dates.png")
    page.mouse.click(5, 5)  # click off the boxes so any calendar popup closes
    print("  Clicking Go...")
    page.get_by_role("button", name="Go").first.click()
    _wait_loaded(page)


# ─── step 6: Cloudflare Turnstile ──────────────────────────────────────────────

def _has_challenge(session, page):
    try:
        return session._detect_cloudflare(page.content()) is not None
    except Exception:
        return False


def _solve_cloudflare(session, page):
    """Solve the 'I am not a robot' check with Scrapling's stealth solver,
    then make sure we end on the result page."""
    for attempt in range(1, 4):
        page.wait_for_timeout(1500)
        if _has_challenge(session, page):
            print(f"  Cloudflare check detected (attempt {attempt}). Solving...")
            try:
                session._cloudflare_solver(page)
            except Exception as e:
                print(f"  Solver error: {e}")
            _settle(page)

        if "ObjectStatusResult" in page.url and not _has_challenge(session, page):
            print("  Cloudflare check passed.")
            return True

        if not _has_challenge(session, page):
            # Same as the recording: after the check, open the result page
            print("  Opening result page...")
            page.goto(RESULT_URL, wait_until="domcontentloaded")
            _settle(page)

    ok = "ObjectStatusResult" in page.url and not _has_challenge(session, page)
    if not ok:
        print("  Cloudflare check not cleared. Click it by hand in the browser if it is still shown.")
    return ok


# ─── step 7-8: show 100 entries -> download Excel ─────────────────────────────

# Selectors from the result page HTML (DataTables 2: div.dt-length, table id "list")
LENGTH_SELECT = "div.dt-length select, select#dt-length-0, select[aria-controls='list']"
EXCEL_BUTTON  = "button[aria-controls='list']:has(i.fa-file-excel-o)"
TABLE_ROWS    = "table#list tbody tr"


def _row_count(page):
    try:
        return page.locator(TABLE_ROWS).count()
    except Exception:
        return 0


def _show_100(page):
    """Wait for the result controls, then set 'Show N entries' to 100."""
    _wait_loaded(page)
    print("  Waiting for the result table and buttons (can take ~15s)...")
    try:
        page.locator(LENGTH_SELECT).first.wait_for(state="visible", timeout=60000)
        page.locator(EXCEL_BUTTON).first.wait_for(state="visible", timeout=30000)
        print(f"  Result controls ready ({_row_count(page)} rows shown).")
    except Exception:
        print("  Result controls not visible after 60s, trying anyway.")

    print("  Setting 'Show 100 entries'...")
    try:
        sel = page.locator(LENGTH_SELECT).first
        sel.select_option("100")
        page.wait_for_timeout(1500)  # let the table redraw
        print(f"  Show entries = {sel.input_value()} ({_row_count(page)} rows shown).")
        return True
    except Exception as e:
        print(f"  Could not set 'Show 100 entries': {e}")
        return False


def _download_excel(page, arrival, departure):
    """Click Excel and save the downloaded file. Returns the saved path or None."""
    os.makedirs(EXCEL_DIR, exist_ok=True)
    excel_btn = page.locator(EXCEL_BUTTON).first
    excel_btn.wait_for(state="visible", timeout=30000)

    print("  Clicking Excel and waiting for the download...")
    with page.expect_download(timeout=60000) as dl_info:
        try:
            excel_btn.click(timeout=5000)
        except Exception:
            excel_btn.evaluate("el => el.click()")  # button outside the viewport
    download = dl_info.value

    failure = download.failure()
    if failure:
        print(f"  Download failed: {failure}")
        return None

    ext = os.path.splitext(download.suggested_filename)[1] or ".xlsx"
    stamp = time.strftime("%Y%m%d_%H%M%S")
    name = (f"RWG_ObjectStatus_{arrival.strftime('%Y%m%d')}_to_"
            f"{departure.strftime('%Y%m%d')}_{stamp}{ext}")
    path = os.path.join(EXCEL_DIR, name)
    download.save_as(path)
    print(f"  Excel saved -> {path}")
    return path


# ─── main ──────────────────────────────────────────────────────────────────────

def run(arrival=None, departure=None):
    d_arr, d_dep = default_dates()
    arrival = arrival or d_arr
    departure = departure or d_dep
    print(f"  Profile      : {USER_DATA}")
    print(f"  Today            : {date.today().strftime(DATE_FORMAT)}")
    print(f"  ArrivalAfter     : {arrival.strftime(DATE_FORMAT)}  (today - {DAYS_BACK})")
    print(f"  DepartureBefore  : {departure.strftime(DATE_FORMAT)}  (today + {DAYS_FORWARD})")

    session = StealthySession(
        headless=False,
        solve_cloudflare=True,
        google_search=False,
        user_data_dir=USER_DATA,
        timeout=60000,
        extra_flags=["--hide-crash-restore-bubble"],
    )

    result = {"excel": None}

    def page_action(page):
        page.set_default_timeout(30000)
        try:
            if not _login(page):
                print("  ERROR: login failed.")
                return

            _open_object_status(page)
            _apply_filter(page, arrival, departure)
            _solve_cloudflare(session, page)

            _screenshot(page, "rwg2_result.png")

            # 7-8. Show 100 entries, then download Excel
            _show_100(page)
            saved = _download_excel(page, arrival, departure)
            result["excel"] = saved
            if saved:
                print("\n  DONE. Excel downloaded.")
            else:
                print("\n  Finished, but no Excel was saved.")

            # Work is done. Scrapling now tries to read the first page's body, which
            # was redirected away, and logs a harmless "Error getting page content".
            logging.getLogger("scrapling").setLevel(logging.CRITICAL)
        except Exception as e:
            print(f"  ERROR: {e}")
            _screenshot(page, "rwg2_error.png")
            if "--inspect" in sys.argv:
                print("  Opening Inspector so you can see where it stopped...")
                page.pause()

    with session:
        session.fetch(START_URL, page_setup=_load_session, page_action=page_action)
    return result["excel"]


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) >= 2:
        arr = datetime.strptime(args[0], DATE_FORMAT).date()
        dep = datetime.strptime(args[1], DATE_FORMAT).date()
        run(arr, dep)
    else:
        run()
