"""
ECT MyTerminal, version 2: Object schedule -> result.json

Flow (selectors from the Playwright recording):
  1. myterminal.ect.nl -> accept cookies -> login button -> Continue with Google
  2. Google: email + password
  3. ECT: Continue -> "Enter your code." + Remember me -> Verify
  4. "Got it" popup -> Objects -> Object Schedule
  5. Date filter: from = today - 2 days, to = today + 15 days (same as rwg2.py)
  6. Status: Expected + Arrived on, Departed + Cancelled off
     (a checkbox is clicked only when its state is wrong, a second click would undo it)
  7. Modality: Deepsea      8. Terminal: Delta, Delta II, Euromax
  9. Search -> read the table -> ECT/json/result.json

Run:
  python ect2.py                            (dates from today: -2 days to +15 days)
  python ect2.py 10-12-2026 27-12-2026      (optional: fixed dates, dd-mm-yyyy)

Standalone: needs only playwright (pip install playwright).
"""
import sys as _sys, os as _os
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import config


import os
import re
import sys
import json
import time
from datetime import date, datetime, timedelta

from playwright.sync_api import sync_playwright, Error as PWError

# ─── config ────────────────────────────────────────────────────────────────────

START_URL = "https://myterminal.ect.nl/app/import"

GOOGLE_EMAIL    = config.env("ECT_GOOGLE_EMAIL")
GOOGLE_PASSWORD = config.env("ECT_GOOGLE_PASSWORD")

BASE_DIR       = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR    = config.PROFILE_ECT   # same profile as v1, keeps the login
JSON_DIR       = os.path.join(config.TERMINAL_DATA, "ECT")
SCREENSHOT_DIR = os.path.join(config.LOG_DIR, "screenshots", "ECT")

DAYS_BACK    = 2     # from = today - 2 days
DAYS_FORWARD = 15    # to   = today + 15 days
DATE_FORMAT  = "%d-%m-%Y"

STATUS_WANTED   = {"Expected": True, "Arrived": True, "Departed": False, "Cancelled": False}
MODALITY_WANTED = {"Deepsea": True}
TERMINAL_WANTED = {"Delta": True, "Delta II": True, "Euromax": True}

LOGIN_TIMEOUT_S = 300


def default_dates(today=None):
    today = today or date.today()
    return today - timedelta(days=DAYS_BACK), today + timedelta(days=DAYS_FORWARD)


# ─── helpers ───────────────────────────────────────────────────────────────────

def _free_profile():
    """Close leftover tracking Chrome windows still holding the ECT profile.

    Only processes whose command line points at this profile folder are closed,
    so the user's own Chrome is never touched.
    """
    if os.name != "nt":
        return
    import subprocess
    folder = os.path.basename(PROFILE_DIR)
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
          f"Where-Object {{ $_.CommandLine -like '*{folder}*' }} | "
          "Select-Object -ExpandProperty ProcessId")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=30).stdout
    except Exception:
        return
    pids = [p.strip() for p in out.split() if p.strip().isdigit()]
    if not pids:
        return
    print(f"  Closing {len(pids)} leftover browser process(es) on the ECT profile...")
    for pid in pids:
        subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True)
    time.sleep(2)


def _launch_browser(pw):
    _free_profile()
    opts = dict(
        user_data_dir=PROFILE_DIR,
        headless=False,
        viewport={"width": 1400, "height": 900},
        ignore_default_args=["--enable-automation", "--no-sandbox"],  # hides the "unsupported flag" bar
        accept_downloads=True,
        args=[
            "--disable-blink-features=AutomationControlled",
            "--hide-crash-restore-bubble",
            "--no-first-run",
            "--no-default-browser-check",
        ],
    )
    try:
        return pw.chromium.launch_persistent_context(channel="chrome", **opts)
    except Exception as e:
        print(f"  Chrome not available ({e.__class__.__name__}), using bundled Chromium...")
        return pw.chromium.launch_persistent_context(**opts)


def _visible(locator, timeout_ms=1000):
    try:
        locator.first.wait_for(state="visible", timeout=timeout_ms)
        return True
    except Exception:
        return False


def _settle(page, timeout_ms=5000):
    try:
        page.wait_for_load_state("networkidle", timeout=timeout_ms)
    except Exception:
        pass
    page.wait_for_timeout(500)


def _screenshot(page, name):
    os.makedirs(SCREENSHOT_DIR, exist_ok=True)
    path = os.path.join(SCREENSHOT_DIR, name)
    try:
        page.screenshot(path=path, full_page=True)
        print(f"  Screenshot -> {path}")
    except Exception:
        pass


def _ask(prompt):
    """Authenticator code: popup in the Axe-Tracking UI, or the terminal when run by hand."""
    from common import ask_code
    return ask_code("ECT", prompt)


def _live_page(context, page):
    """Current page if open, else the newest open tab; None if the browser is gone."""
    try:
        if page is not None and not page.is_closed():
            return page
        pages = [p for p in context.pages if not p.is_closed()]
        if pages:
            pages[-1].bring_to_front()
            return pages[-1]
    except Exception:
        pass
    return None


def _click_if_visible(locator, label, timeout_ms=800):
    if _visible(locator, timeout_ms):
        print(f"  Clicking {label}...")
        locator.first.click()
        return True
    return False


# ─── step 1-3: login ───────────────────────────────────────────────────────────

def _logged_in(page):
    """On the app with the Objects menu in the page. The menu is checked as present,
    not visible: a 'Got it' tip or a collapsed sidebar can hide it after login."""
    if "myterminal.ect.nl/app" not in page.url:
        return False
    try:
        return page.locator('[data-test-id="navigation-objects"]').count() > 0
    except Exception:
        return False


def _dismiss_tips(page, rounds=5):
    """Close the app's onboarding tips ('Got it'). They cover the page and block clicks."""
    closed = 0
    for _ in range(rounds):
        btn = page.get_by_role("button", name="Got it")
        if not _visible(btn, 1500):
            break
        try:
            btn.first.click(timeout=3000)
        except Exception:
            btn.first.evaluate("el => el.click()")
        closed += 1
        page.wait_for_timeout(500)
    if closed:
        print(f"  Closed {closed} 'Got it' tip(s).")


def _google_step(page):
    """One Google screen. True if an action was taken."""
    pw_box = page.get_by_role("textbox", name="Enter your password")
    if _visible(pw_box):
        print("  Google: entering password...")
        pw_box.first.fill(GOOGLE_PASSWORD)
        page.get_by_role("button", name="Next").first.click()
        page.wait_for_timeout(3000)
        return True

    email_box = page.get_by_role("textbox", name="Email or phone")
    if _visible(email_box):
        print(f"  Google: entering {GOOGLE_EMAIL}...")
        email_box.first.fill(GOOGLE_EMAIL)
        page.get_by_role("button", name="Next").first.click()
        page.wait_for_timeout(3000)
        return True

    account = page.locator(f'[data-identifier="{GOOGLE_EMAIL}"], [data-email="{GOOGLE_EMAIL}"]')
    if _click_if_visible(account, f"saved Google account {GOOGLE_EMAIL}", 500):
        page.wait_for_timeout(2000)
        return True

    for name in ("Continue", "Allow", "I agree", "Not now", "Skip"):
        if _click_if_visible(page.get_by_role("button", name=name, exact=True), f"Google '{name}'", 300):
            page.wait_for_timeout(2000)
            return True
    return False


OTP_BOX = '#otpCode, input[placeholder="Enter your code."], input[placeholder*="your code" i]'


def _otp_step(page, last_code):
    """ECT authenticator code screen. Returns the code submitted, or None if not shown."""
    code_box = page.locator(OTP_BOX)
    if code_box.count() == 0 or not _visible(code_box, 3000):
        return None

    hint = " (wait for a NEW code, the last one was not accepted)" if last_code else ""
    code = _ask(f"  Enter ECT Authenticator Code{hint}: ")
    if not code:
        print("  No code entered, enter it in the browser.")
        page.wait_for_timeout(30000)       # time to type it in the browser before asking again
        return last_code

    try:
        remember = page.get_by_text("Remember me").first
        if _visible(remember, 500):
            box = page.locator('#rememberDevice_true, input[type="checkbox"]').first
            if box.count() == 0 or not box.is_checked():
                remember.click()
                print("  Ticked 'Remember me'.")
    except Exception:
        pass

    code_box.first.fill(code)
    try:
        page.locator('#continue, button:has-text("Verify")').first.click(timeout=5000)
    except Exception:
        code_box.first.press("Enter")
    print("  Code submitted, waiting...")

    for _ in range(40):  # up to 20s for the code screen to go away
        page.wait_for_timeout(500)
        if not _visible(code_box, 200):
            print("  Code accepted.")
            break
    return code


def _login(context, page):
    """Log in (Google + ECT code). Returns the logged-in page, or None."""
    last_code = None
    deadline = time.monotonic() + LOGIN_TIMEOUT_S
    while time.monotonic() < deadline:
        page = _live_page(context, page)
        if page is None:
            print("  ERROR: browser window was closed during login.")
            return None
        try:
            if _logged_in(page):
                _settle(page)
                print(f"  Logged in -> {page.url[:80]}")
                return page

            _click_if_visible(page.get_by_role("button", name="Accept the cookies"), "Accept the cookies", 300)

            url = page.url
            if "accounts.google" in url or "google.com" in url:
                if _google_step(page):
                    continue

            code = _otp_step(page, last_code)
            if code is not None:
                last_code = code
                continue

            if _click_if_visible(page.locator("#Google-OAuth2"), "Continue with Google", 300) or \
               _click_if_visible(page.get_by_role("link", name="Google Logo Google"), "Continue with Google", 300):
                page.wait_for_timeout(2000)
                continue

            # On the code screen "#continue" is the Verify button: never click it empty
            if page.locator(OTP_BOX).count() > 0:
                page.wait_for_timeout(1000)
                continue

            if _click_if_visible(page.locator("#continue"), "ECT Continue", 300) or \
               _click_if_visible(page.get_by_role("button", name="Continue", exact=True), "ECT Continue", 300):
                page.wait_for_timeout(1500)
                continue

            # MyTerminal landing page (not logged in): its login button. "button--button" is
            # used by many app buttons, so only click it when the Objects menu is absent.
            if "myterminal.ect.nl" in url and not _logged_in(page) and \
               _click_if_visible(page.get_by_test_id("button--button"), "MyTerminal login", 500):
                page.wait_for_timeout(2000)
                continue

            page.wait_for_timeout(1000)
        except PWError as e:
            if "closed" in str(e).lower():
                continue
            raise

    print("  ERROR: not logged in after 5 minutes.")
    return None


# ─── step 4: Object Schedule ──────────────────────────────────────────────────

def _open_object_schedule(page):
    _dismiss_tips(page)
    print("\n  Opening Objects -> Object Schedule...")
    objects = page.locator('[data-test-id="navigation-objects"]').first
    try:
        objects.click(timeout=5000)
    except Exception:
        _dismiss_tips(page)
        objects.evaluate("el => el.click()")
    link = page.get_by_role("link", name="Object Schedule").first
    link.wait_for(state="visible", timeout=15000)
    link.click()
    _settle(page)
    _dismiss_tips(page)
    page.get_by_test_id("button--submit").first.wait_for(state="visible", timeout=60000)
    print("  Object Schedule ready.")


# ─── step 5: dates ─────────────────────────────────────────────────────────────

_DATE_RE = re.compile(r"^\d{2}-\d{2}-\d{4}$")


_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _date_inputs(page):
    """The two date boxes. ECT uses native date inputs: the value is yyyy-mm-dd
    even though the screen shows dd-mm-yyyy. Text inputs with dd-mm-yyyy also count."""
    found = []
    for inp in page.locator("input").all():
        try:
            if not inp.is_visible():
                continue
            val = inp.input_value().strip()
            if (inp.get_attribute("type") or "").lower() == "date" or _DATE_RE.match(val) or _ISO_RE.match(val):
                found.append(inp)
        except Exception:
            continue
    return found


def _set_date(page, box, value, label):
    text = value.strftime(DATE_FORMAT)
    if (box.get_attribute("type") or "").lower() == "date":
        iso = value.isoformat()
        try:
            box.fill(iso)                   # native date input takes yyyy-mm-dd
            box.press("Tab")
            page.wait_for_timeout(400)
        except Exception as e:
            print(f"  {label}: fill failed ({e})")
        got = box.input_value().strip()
        print(f"  {label}: {got}  {'OK' if got == iso else f'MISMATCH (wanted {iso})'}")
        return got == iso
    try:
        box.click()
        box.press("Control+a")
        box.press_sequentially(text, delay=40)
        box.press("Tab")
        page.wait_for_timeout(400)
        page.keyboard.press("Escape")   # close the calendar popup
    except Exception as e:
        print(f"  {label}: typing failed ({e})")
    got = box.input_value().strip()
    print(f"  {label}: {got}  {'OK' if got == text else f'MISMATCH (wanted {text})'}")
    return got == text


def _apply_dates(page, date_from, date_to):
    print("  Setting date filter...")
    boxes = _date_inputs(page)
    for _ in range(10):                       # the date boxes render after the page settles
        if len(boxes) >= 2:
            break
        page.wait_for_timeout(1000)
        boxes = _date_inputs(page)
    if len(boxes) < 2:
        print(f"  WARNING: found {len(boxes)} date boxes, expected 2. Dates left as they are.")
        _screenshot(page, "ect2_dates.png")
        return False
    ok = _set_date(page, boxes[0], date_from, "From") and _set_date(page, boxes[1], date_to, "To")
    if not ok:
        _screenshot(page, "ect2_dates.png")
    return ok


# ─── step 6-8: filter dropdowns ────────────────────────────────────────────────

def _option_checked(page, name):
    """True/False if the option's checkbox state can be read, None if unknown."""
    candidates = [
        page.get_by_role("checkbox", name=name, exact=True),
        page.locator("label").filter(has_text=re.compile(rf"^\s*{re.escape(name)}\s*$")).locator("input"),
    ]
    for cb in candidates:
        try:
            if cb.count() > 0:
                return cb.first.is_checked()
        except Exception:
            continue
    return None


def _chip_present(page, name):
    """Selected filters also show as chips ('Expected x') under the filter bar."""
    try:
        chips = page.locator("li").filter(has_text=re.compile(rf"^\s*{re.escape(name)}\s*[×x✕]?\s*$"))
        return any(c.is_visible() for c in chips.all())
    except Exception:
        return False


def _click_option(page, name):
    opt = page.locator("label").filter(has_text=re.compile(rf"^\s*{re.escape(name)}\s*$"))
    if opt.count() == 0:
        opt = page.get_by_text(name, exact=True)
    opt.first.click()
    page.wait_for_timeout(300)


def _set_filter(page, trigger_id, wanted, title):
    """Open a filter dropdown and set each option. An option is clicked only when its
    current state differs from the wanted one, because a click toggles it."""
    print(f"  {title} filter...")
    trigger = page.get_by_test_id(trigger_id).first
    trigger.click()
    page.wait_for_timeout(600)

    for name, want in wanted.items():
        state = _option_checked(page, name)
        source = "checkbox"
        if state is None:
            state = _chip_present(page, name)
            source = "chip"
        if state == want:
            print(f"    {name}: already {'on' if want else 'off'} ({source})")
            continue
        try:
            _click_option(page, name)
            after = _option_checked(page, name)
            print(f"    {name}: turned {'on' if want else 'off'}"
                  + ("" if after is None or after == want else "  (CHECK: state did not change)"))
        except Exception as e:
            print(f"    {name}: could not click ({e})")

    # close the dropdown
    try:
        trigger.click()
    except Exception:
        page.keyboard.press("Escape")
    page.wait_for_timeout(400)


# ─── step 9: search + extract ──────────────────────────────────────────────────

EXTRACT_JS = r"""
() => {
  const rows = [...document.querySelectorAll('[id^="table-row-"]')];

  const cellByLabel = (row, label) =>
    [...row.children].find(c =>
      c.querySelector(':scope > span')?.textContent.trim().toLowerCase() === label.toLowerCase());

  const cellText = (row, label) => {
    const c = cellByLabel(row, label);
    if (!c) return null;
    const clone = c.cloneNode(true);
    clone.querySelector(':scope > span')?.remove();
    return clone.textContent.trim() || null;
  };

  const planning = row => {
    const out = { ata: null, eta: null, etd: null };
    const cell = cellByLabel(row, 'Object planning');
    if (!cell) return out;
    cell.querySelectorAll('[data-testid^="timestamp"]').forEach(box => {
      const key = box.parentElement.querySelector('span')?.textContent.trim().toLowerCase();
      if (!(key in out)) return;
      const date = box.querySelector('[data-testid="date"]')?.textContent.trim() || '';
      const time = box.querySelector('[data-testid="time"]')?.textContent.trim() || '';
      out[key] = `${date} ${time}`.trim() || null;
    });
    return out;
  };

  return rows.map(r => ({
    object: cellText(r, 'Object'),
    objectStatus: cellByLabel(r, 'Object Status')
      ?.querySelector('[data-testid^="status-"]')?.textContent.trim() ?? null,
    terminal: cellText(r, 'Terminal'),
    ...planning(r),
  }));
}
"""


def _row_count(page):
    return page.locator('[id^="table-row-"]').count()


RESULT_TIMEOUT_S = 180     # max wait for the results table after Search
STABLE_CHECKS = 3          # same filled-row count this many times in a row = fully loaded


def _filled(rows):
    """Rows with real data; skeleton/placeholder rows have no vessel name yet."""
    return [r for r in rows if r.get("object")]


def _search_and_extract(page):
    """Click Search, wait until the table holds real data and stops changing, then extract.

    Raises instead of returning placeholder rows, so nothing empty is saved or loaded.
    """
    print("\n  Clicking Search...")
    page.get_by_test_id("button--submit").first.click()
    _settle(page)
    print("  Waiting for results to load...")

    deadline = time.time() + RESULT_TIMEOUT_S
    last, stable, rows = -1, 0, []
    while time.time() < deadline:
        try:
            rows = page.evaluate(EXTRACT_JS)
        except Exception:
            rows = []                          # page re-rendering, try again
        filled = _filled(rows)
        loading = len(filled) < len(rows)      # some rows are still placeholders
        if filled and not loading and len(filled) == last:
            stable += 1
            if stable >= STABLE_CHECKS:
                break
        else:
            stable = 0
        if len(filled) != last:
            print(f"    {len(filled)} rows with data ({len(rows) - len(filled)} still loading)")
        last = len(filled)
        # the table may load more rows on scroll
        try:
            page.mouse.wheel(0, 5000)
            page.keyboard.press("End")
        except Exception:
            pass
        page.wait_for_timeout(1500)

    filled = _filled(rows)
    if not filled:
        _screenshot(page, "ect2_no_results.png")
        raise RuntimeError(f"no result rows with data after {RESULT_TIMEOUT_S}s; nothing saved")
    if stable < STABLE_CHECKS:
        print(f"  WARNING: table still changing at timeout, keeping {len(filled)} rows.")
    print(f"  {len(filled)} rows loaded.")
    return filled


def _save_json(rows, date_from, date_to):
    os.makedirs(JSON_DIR, exist_ok=True)
    payload = {
        "source": "ECT MyTerminal - Object schedule",
        "extracted_at": datetime.now().isoformat(timespec="seconds"),
        "filters": {
            "from": date_from.strftime(DATE_FORMAT),
            "to": date_to.strftime(DATE_FORMAT),
            "status": [k for k, v in STATUS_WANTED.items() if v],
            "modality": [k for k, v in MODALITY_WANTED.items() if v],
            "terminal": [k for k, v in TERMINAL_WANTED.items() if v],
        },
        "count": len(rows),
        "rows": rows,
    }
    latest = os.path.join(JSON_DIR, "result.json")
    dated = os.path.join(
        JSON_DIR,
        f"result_{date_from.strftime('%Y%m%d')}_to_{date_to.strftime('%Y%m%d')}_"
        f"{time.strftime('%Y%m%d_%H%M%S')}.json",
    )
    for path in (latest, dated):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
    print(f"  JSON saved -> {latest}")
    print(f"  Copy       -> {dated}")
    return latest


# ─── main ──────────────────────────────────────────────────────────────────────

def run(date_from=None, date_to=None):
    d_from, d_to = default_dates()
    date_from = date_from or d_from
    date_to = date_to or d_to

    print(f"  Profile : {PROFILE_DIR}")
    print(f"  Today   : {date.today().strftime(DATE_FORMAT)}")
    print(f"  From    : {date_from.strftime(DATE_FORMAT)}  (today - {DAYS_BACK})")
    print(f"  To      : {date_to.strftime(DATE_FORMAT)}  (today + {DAYS_FORWARD})")

    os.makedirs(PROFILE_DIR, exist_ok=True)
    with sync_playwright() as pw:
        context = _launch_browser(pw)
        page = context.pages[0] if context.pages else context.new_page()
        page.set_default_timeout(30000)
        try:
            print(f"\n  Opening {START_URL} ...")
            page.goto(START_URL, wait_until="domcontentloaded")
            _settle(page)

            page = _login(context, page)
            if page is None:
                return None

            _open_object_schedule(page)
            _apply_dates(page, date_from, date_to)
            _set_filter(page, "filter-trigger-status", STATUS_WANTED, "Status")
            _set_filter(page, "filter-trigger-modality", MODALITY_WANTED, "Modality")
            _set_filter(page, "filter-trigger-terminal", TERMINAL_WANTED, "Terminal")
            _screenshot(page, "ect2_filters.png")

            rows = _search_and_extract(page)
            print(f"  Extracted {len(rows)} rows.")
            _screenshot(page, "ect2_result.png")
            path = _save_json(rows, date_from, date_to)
            print("\n  DONE.")
            return path

        except Exception as e:
            print(f"\n  ERROR: {e}")
            page = _live_page(context, page)
            if page is not None:
                _screenshot(page, "ect2_error.png")
            return None
        finally:
            try:
                context.close()
            except Exception:
                pass


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) >= 2:
        run(datetime.strptime(args[0], DATE_FORMAT).date(),
            datetime.strptime(args[1], DATE_FORMAT).date())
    else:
        run()
