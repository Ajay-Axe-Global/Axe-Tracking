"""
seashore.py - Sea and Shore portal: Ocean shipments export (sent by e-mail).

Uses the Chrome profile built by Source.py (chrome_profile_source), which is
already signed in to Google, so "Continue with Google" needs no password.

Flow:
  1. Open https://myfreight.sea-and-shore.com/ with the profile.
  2. If not logged in: click "Continue with Google" (pick the saved account).
  3. Shipments -> Ocean freight.
  4. Filters: Status = Active, Direction = Import, Order by = Arrival,
     From = today - 2 days, To = today + 15 days.
  5. Click the Excel export icon, then "Continue" in "Create export".
     The portal e-mails the Excel file to the connected inbox.

Run:
    python Software\\seashore.py
    python Software\\seashore.py 12-12-2026 29-12-2026   # own dates (dd-mm-yyyy)
    python Software\\seashore.py --inspect                # open Inspector on error / at the end

Close any other Chrome window using chrome_profile_source first.
"""
import sys as _sys, os as _os
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import config

import os
import re
import sys
from datetime import date, datetime, timedelta
from playwright.sync_api import sync_playwright, Error as PWError

# --- settings ---------------------------------------------------------------
PORTAL_URL    = "https://myfreight.sea-and-shore.com/"
SHIPMENTS_URL = "https://myfreight.sea-and-shore.com/shipments/ocean#Shipment"

GOOGLE_EMAIL = config.env("SOURCE_GOOGLE_EMAIL", config.EXPORT_MAILBOX)

SOFTWARE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR     = os.path.dirname(SOFTWARE_DIR)
PROFILE_DIR  = config.PROFILE_SOURCE
SHOT_DIR     = os.path.join(config.LOG_DIR, "screenshots", "SeaAndShore")

DAYS_BACK    = 2
DAYS_FORWARD = 15
ARG_FORMAT   = "%d-%m-%Y"      # command line dates
UI_FORMAT    = "%d %b %Y"      # how the portal shows dates: 09 Dec 2026

# Dropdown filters, in page order. "values" = what the box can show once set,
# used to find the box when it shows a value instead of its label.
FILTERS = [
    ("Status",    "Active",  ["Active", "Inactive", "Completed", "Finished",
                              "Cancelled", "Archived", "All"]),
    ("Direction", "Import",  ["Import", "Export", "Cross trade", "Crosstrade",
                              "Domestic", "All"]),
    ("Order by",  "Arrival", ["Arrival", "Departure", "Created", "Updated",
                              "Reference", "Pickup", "Delivery"]),
]

LOGIN_TIMEOUT_S = 180
INSPECT = "--inspect" in sys.argv


def default_dates(today=None):
    today = today or date.today()
    return today - timedelta(days=DAYS_BACK), today + timedelta(days=DAYS_FORWARD)


# --- helpers ----------------------------------------------------------------

def _launch_browser(pw):
    opts = dict(
        user_data_dir=PROFILE_DIR,
        headless=False,
        no_viewport=True,
        accept_downloads=True,
        args=[
            "--disable-blink-features=AutomationControlled",
            "--hide-crash-restore-bubble",
            "--no-first-run",
            "--no-default-browser-check",
            "--start-maximized",
        ],
        ignore_default_args=["--enable-automation", "--no-sandbox"],
    )
    try:
        return pw.chromium.launch_persistent_context(channel="chrome", **opts)
    except Exception as e:
        print(f"  Chrome not available ({e.__class__.__name__}), using bundled Chromium...")
        return pw.chromium.launch_persistent_context(**opts)


def _visible(locator, timeout=1000):
    try:
        locator.first.wait_for(state="visible", timeout=timeout)
        return True
    except Exception:
        return False


def _settle(page, timeout=15000):
    """Wait for the page to finish loading after an action."""
    try:
        page.wait_for_load_state("networkidle", timeout=timeout)
    except Exception:
        pass
    # Element UI loading mask
    try:
        page.locator(".el-loading-mask").first.wait_for(state="hidden", timeout=timeout)
    except Exception:
        pass
    page.wait_for_timeout(500)


def _shot(page, name):
    os.makedirs(SHOT_DIR, exist_ok=True)
    path = os.path.join(SHOT_DIR, name)
    try:
        page.screenshot(path=path, full_page=False)
        print(f"  Screenshot: {path}")
    except Exception:
        pass


def _inspector(page, where):
    print("\n" + "=" * 70)
    print(f"  INSPECTOR OPEN ({where})")
    print("  Use 'Pick locator' / 'Record', copy the code, then 'Resume' (F8).")
    print("=" * 70)
    page.pause()


# --- step 1-2: login --------------------------------------------------------

def _logged_in(page):
    return "myfreight.sea-and-shore.com" in page.url and \
        page.get_by_role("menuitem", name=re.compile(r"Shipments")).count() > 0


def _profile_failed():
    """Portal login did not finish: the shared Google session has probably ended."""
    from common import mark_profile
    mark_profile(False, GOOGLE_EMAIL, "portal login failed: Google session ended or not signed in")
    print("  Google profile needs a new sign-in. Use 'Set up profile' on the dashboard.")


def _login(context, page):
    """Log in with 'Continue with Google'. Returns the portal page or None."""
    print("Opening Sea and Shore portal...")
    page.goto(PORTAL_URL, wait_until="domcontentloaded")
    _settle(page)

    for tick in range(LOGIN_TIMEOUT_S):
        # Google may open in a popup; follow the newest open tab
        pages = [p for p in context.pages if not p.is_closed()]
        if not pages:
            print("  Browser closed.")
            return None
        google = next((p for p in pages if "accounts.google.com" in p.url), None)
        portal = next((p for p in pages if "sea-and-shore.com" in p.url), pages[0])

        try:
            if google is None and _logged_in(portal):
                print(f"  [{tick}s] Logged in.")
                try:
                    from common import mark_profile, profile_status
                    if profile_status()["state"] != "ready":
                        mark_profile(True, GOOGLE_EMAIL, "portal login worked")
                except Exception:
                    pass
                return portal

            if google is not None:
                acc = google.locator(f'[data-identifier="{GOOGLE_EMAIL}"], [data-email="{GOOGLE_EMAIL}"]')
                if _visible(acc, 500):
                    print(f"  [{tick}s] Choosing Google account {GOOGLE_EMAIL}...")
                    acc.first.click()
                    google.wait_for_timeout(2000)
                    continue
                for name in ("Continue", "Allow"):
                    btn = google.get_by_role("button", name=name, exact=True)
                    if _visible(btn, 300):
                        print(f"  [{tick}s] Google: clicking '{name}'...")
                        btn.first.click()
                        google.wait_for_timeout(2000)
                        break
                else:
                    if tick % 15 == 0:
                        print(f"  [{tick}s] Google sign-in open, complete it in the browser if asked.")
                    google.wait_for_timeout(1000)
                continue

            btn = portal.get_by_role("button", name="Continue with Google")
            if _visible(btn, 500):
                print(f"  [{tick}s] Clicking 'Continue with Google'...")
                btn.first.click()
                portal.wait_for_timeout(3000)
                continue

            portal.wait_for_timeout(1000)
        except PWError as e:
            if "closed" in str(e).lower():
                continue
            raise

    print("  ERROR: not logged in after 3 minutes.")
    return None


# --- step 3: Shipments -> Ocean freight -------------------------------------

def _open_shipments(page):
    print("Opening Shipments -> Ocean freight...")
    try:
        page.get_by_role("menuitem", name=re.compile(r"Shipments")).locator("span").first.click(timeout=10000)
        page.get_by_text("Ocean freight", exact=True).first.click(timeout=10000)
    except Exception:
        print("  Menu click failed, opening the Ocean shipments URL directly...")
        page.goto(SHIPMENTS_URL, wait_until="domcontentloaded")
    _settle(page)
    page.locator(".filter-select-wrapper").first.wait_for(state="visible", timeout=30000)
    print("  Shipments page loaded.")


# --- step 3b: search box ---------------------------------------------------
# The portal saves the search text per account on its server. Anything typed in
# the search box (by a person in their own browser, or by notify.py) shows up
# here too, and the export then holds only those rows. Empty it before exporting.

def _search_box(page):
    box = page.get_by_role("textbox", name="Search")
    if not _visible(box, 3000):
        box = page.locator("input.el-input__inner[placeholder='Search']")
    return box.first


def _row_count(page):
    try:
        return page.locator("tbody tr").count()
    except Exception:
        return -1


def _clear_search(page):
    box = _search_box(page)
    try:
        box.wait_for(state="visible", timeout=10000)
    except Exception:
        print("  CHECK: search box not found, could not confirm it is empty.")
        return
    current = (box.input_value() or "").strip()
    if not current:
        print("  Search box: empty.")
        return
    before = _row_count(page)
    print(f"  Search box had '{current}' ({before} rows shown). Clearing...")
    box.click()
    box.press("Control+a")
    box.press("Delete")
    box.fill("")
    box.press("Enter")
    # wait for the full list to come back
    _settle(page)
    for _ in range(20):
        page.wait_for_timeout(500)
        if _row_count(page) != before:
            break
    _settle(page)
    left = (box.input_value() or "").strip()
    if left:
        raise RuntimeError(f"search box still shows '{left}' after clearing")
    print(f"  Search box cleared, list reloaded ({_row_count(page)} rows shown).")


# --- step 4: filters --------------------------------------------------------

def _wrappers(page):
    """All filter boxes with their visible text."""
    boxes = page.locator(".filter-select-wrapper")
    out = []
    for i in range(boxes.count()):
        try:
            txt = " ".join(boxes.nth(i).inner_text(timeout=2000).split())
        except Exception:
            txt = ""
        out.append((boxes.nth(i), txt))
    return out


def _find_box(page, label, values, used):
    """Box showing the label, or (once set) one of its possible values."""
    for idx, (box, txt) in enumerate(_wrappers(page)):
        if idx in used:
            continue
        if txt == label or txt.startswith(label + " ") or txt in values:
            return idx, box, txt
    return None, None, ""


def _pick_list_item(page, value):
    item = page.get_by_role("listitem").filter(
        has_text=re.compile(rf"^\s*{re.escape(value)}\s*$")).filter(visible=True)
    item.first.wait_for(state="visible", timeout=8000)
    item.first.click()


def _set_dropdown(page, label, wanted, values, used):
    idx, box, txt = _find_box(page, label, values, used)
    if box is None:
        print(f"  CHECK: '{label}' filter not found. Boxes: {[t for _, t in _wrappers(page)]}")
        return
    used.add(idx)
    if txt == wanted:
        print(f"  {label}: already '{wanted}'.")
        return

    print(f"  {label}: '{txt}' -> '{wanted}'")
    arrow = box.locator(".pointer").first
    (arrow if arrow.count() else box).click()
    try:
        _pick_list_item(page, wanted)
    except Exception:
        # some boxes open on the label text instead of the arrow
        box.get_by_text(txt, exact=True).first.click()
        _pick_list_item(page, wanted)
    _settle(page)


MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"], 1)}


def _picker(page):
    return page.locator(".el-picker-panel, .el-date-picker").filter(visible=True).last


def _picker_month(panel):
    """(year, month) shown in the open Element UI date picker."""
    labels = panel.locator(".el-date-picker__header-label")
    text = " ".join(labels.all_inner_texts()).lower()
    year = int(re.search(r"(\d{4})", text).group(1))
    month = next(n for name, n in MONTHS.items() if name in text or name[:3] in text.split())
    return year, month


def _pick_date(page, target):
    panel = _picker(page)
    panel.wait_for(state="visible", timeout=8000)
    for _ in range(36):
        y, m = _picker_month(panel)
        diff = (target.year - y) * 12 + (target.month - m)
        if diff == 0:
            break
        arrow = ".el-icon-arrow-right" if diff > 0 else ".el-icon-arrow-left"
        panel.locator(f"button{arrow}").first.click()
        page.wait_for_timeout(250)
    day = panel.locator("td.available:not(.prev-month):not(.next-month)").filter(
        has_text=re.compile(rf"^\s*{target.day}\s*$"))
    day.first.click()


def _set_date(page, label, target):
    want = target.strftime(UI_FORMAT)
    box = None
    for b, txt in _wrappers(page):
        if txt == label or txt.startswith(label + " "):
            box, current = b, txt[len(label):].strip()
            break
    if box is None:
        print(f"  CHECK: '{label}' date box not found.")
        return
    if current == want:
        print(f"  {label}: already {want}.")
        return

    print(f"  {label}: '{current or '-'}' -> {want}")
    box.get_by_text(label, exact=True).first.click()
    if not _visible(_picker(page), 2000):
        # box with a value may need its clear (x) first, as in the recording
        clear = box.locator(".filter-clear")
        if clear.count():
            clear.first.click()
            _settle(page)
        box.get_by_text(label, exact=True).first.click()
    _pick_date(page, target)
    _settle(page)

    for b, txt in _wrappers(page):
        if txt.startswith(label + " "):
            got = txt[len(label):].strip()
            print(f"    {'OK' if got == want else 'MISMATCH'}: {label} shows '{got}'")
            break


def _apply_filters(page, date_from, date_to):
    print("Setting filters...")
    _clear_search(page)
    used = set()
    for label, wanted, values in FILTERS:
        _set_dropdown(page, label, wanted, values, used)
    _set_date(page, "From", date_from)
    _set_date(page, "To", date_to)
    _settle(page)
    print(f"  Filters now: {[t for _, t in _wrappers(page)]}")


# --- step 5: export ---------------------------------------------------------

def _export(page):
    print("Exporting to Excel (sent by e-mail)...")
    # Excel icon: span.table-config-button holding <use xlink:href="#file-excel-outline">
    buttons = page.locator(".table-config-button")
    buttons.first.wait_for(state="visible", timeout=15000)
    excel = None
    for i in range(buttons.count()):
        if "file-excel" in (buttons.nth(i).inner_html() or ""):
            excel = buttons.nth(i)
            break
    if excel is None:
        excel = buttons.first          # first icon = Excel, second = settings
    excel.click(timeout=10000)

    dialog = page.locator(".el-dialog, .el-message-box, [role=dialog]").filter(
        has_text="Create export").filter(visible=True)
    dialog.first.wait_for(state="visible", timeout=10000)
    dialog.first.get_by_role("button", name="Continue", exact=True).click()
    print("  'Continue' clicked in Create export.")

    msg = page.locator(".el-message, .el-notification").filter(visible=True)
    if _visible(msg, 8000):
        try:
            print(f"  Portal says: {' '.join(msg.first.inner_text().split())}")
        except Exception:
            pass
    page.wait_for_timeout(2000)


# --- main -------------------------------------------------------------------

def run(date_from=None, date_to=None):
    d_from, d_to = default_dates()
    date_from, date_to = date_from or d_from, date_to or d_to
    print(f"  Profile : {PROFILE_DIR}")
    print(f"  From    : {date_from.strftime(UI_FORMAT)}  (today - {DAYS_BACK})")
    print(f"  To      : {date_to.strftime(UI_FORMAT)}  (today + {DAYS_FORWARD})")

    if not os.path.isdir(PROFILE_DIR):
        print("  ERROR: no Google profile on this machine. Use 'Set up profile' on the dashboard first.")
        return False

    with sync_playwright() as pw:
        context = _launch_browser(pw)
        page = context.pages[0] if context.pages else context.new_page()
        page.set_default_timeout(30000)
        try:
            page = _login(context, page)
            if page is None:
                _profile_failed()
                return False
            _open_shipments(page)
            _apply_filters(page, date_from, date_to)
            _shot(page, "seashore_filters.png")
            _clear_search(page)      # check again right before the export
            _export(page)
            _shot(page, "seashore_export.png")
            print("\nDONE. The export will arrive by e-mail in the connected inbox.")
            if INSPECT:
                _inspector(page, "finished")
            return True
        except Exception as e:
            print(f"\nERROR: {e}")
            live = [p for p in context.pages if not p.is_closed()]
            if live:
                _shot(live[-1], "seashore_error.png")
                if INSPECT:
                    _inspector(live[-1], "error")
            return False
        finally:
            try:
                context.close()
            except Exception:
                pass


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) >= 2:
        run(datetime.strptime(args[0], ARG_FORMAT).date(),
            datetime.strptime(args[1], ARG_FORMAT).date())
    else:
        run()
