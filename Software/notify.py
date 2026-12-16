"""
notify.py - update the ETA in the client portals and tell the assignees.

For every selected result (ETA deviation found by the comparison):
  1. Open the client's portal (shared Google profile) -> Shipments -> Ocean.
  2. Search the Shipment ID, wait until its row appears.
  3. Read the row's assignees (hover script, names from the avatar tooltips).
  4. Open the shipment (click the row).
  5. Routing: if the shipment is in a consol, click 'Consol' and open the consol;
     open 'View routing' (via the << side panel when it is not shown), tab 'Lane',
     Arrival: set 'Update' to the terminal ETA, switch Auto -> Manual, Save.
  6. Back to the shipment: side panel (>>) -> Chat -> Internal.
  7. Manage watchers: add each assignee (search the name, pick it from the list).
  8. Type "Hi ETA date has been changed from 16-Dec to 18-Dec" and send it.
  9. Store the outcome on the result (portal_status, portal_at).

Asia Express Food: steps 1-5 only, no chat message (config.CHAT_EXCLUDE).
Test mode (--dry-run): fills everything but does not click Save and does not send.

Usage:
    python Software\\notify.py 12 15 18          # result ids
    python Software\\notify.py 12 --dry-run      # everything except sending the message
    python Software\\notify.py 12 --inspect      # Inspector at the end / on error
"""

import os
import re
import sys
import time
import importlib
from datetime import datetime

SOFTWARE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SOFTWARE_DIR)
sys.path.insert(0, ROOT)
sys.path.insert(0, SOFTWARE_DIR)

import config                                  # noqa: E402
from database import db                        # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

DRY_RUN = "--dry-run" in sys.argv
INSPECT = "--inspect" in sys.argv
SHOT_DIR = os.path.join(config.LOG_DIR, "screenshots", "Notify")


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def _shot(page, name):
    os.makedirs(SHOT_DIR, exist_ok=True)
    path = os.path.join(SHOT_DIR, name)
    try:
        page.screenshot(path=path)
        return path
    except Exception:
        return ""


def _visible(locator, timeout=1000):
    try:
        locator.first.wait_for(state="visible", timeout=timeout)
        return True
    except Exception:
        return False


def _short(iso_value):
    """2026-12-18T00:00 -> 18-Dec (the format used in the portal chat)."""
    return datetime.fromisoformat(iso_value[:19]).strftime("%d-%b")


def message_for(r):
    return f"Hi ETA date has been changed from {_short(r['client_eta'])} to {_short(r['terminal_eta'])}"


# --- assignees (user's console script, limited to one row) -------------------

ASSIGNEES_JS = r"""
async (ref) => {
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const fire = (el, type) => el.dispatchEvent(new MouseEvent(type, {bubbles: true, cancelable: true, view: window}));
  const fromVue = (el) => {
    const vm = el.__vue__;
    if (!vm) return '';
    if (vm.content) return String(vm.content).trim();
    if (vm.popperElm && vm.popperElm.textContent.trim()) return vm.popperElm.textContent.trim();
    const slot = vm.$slots && vm.$slots.content;
    if (slot && slot.length) return slot.map(v => v.text || (v.children || []).map(c => c.text || '').join('')).join('').trim();
    return '';
  };
  const fromPopper = (el) => {
    const id = el.getAttribute('aria-describedby');
    const p = id && document.getElementById(id);
    return p ? p.textContent.trim() : '';
  };
  const initials = (el) => (el.querySelector('.mf-l-assignee-chars')?.textContent || '').trim();
  const resolve = async (el) => {
    let name = fromVue(el) || fromPopper(el);
    if (name) return name;
    fire(el, 'mouseover'); fire(el, 'mouseenter');
    await sleep(300);
    name = fromPopper(el) || fromVue(el);
    fire(el, 'mouseout'); fire(el, 'mouseleave');
    await sleep(40);
    return name || initials(el);
  };
  const want = ref.toUpperCase();
  const rows = [...document.querySelectorAll('tbody tr.shipment-row')];
  const row = rows.find(r => (r.innerText || '').toUpperCase().includes(want));
  if (!row) return null;
  const names = [];
  for (const item of row.querySelectorAll('.profile-picture-group .profile-picture-item')) {
    const n = await resolve(item);
    if (n && !names.includes(n)) names.push(n);
  }
  return names;
}
"""


# --- portal steps --------------------------------------------------------------

def _search(page, ref):
    box = page.get_by_role("textbox", name="Search")
    if not _visible(box, 5000):
        box = page.locator("input.el-input__inner[placeholder='Search']")
    box.first.click()
    box.first.press("Control+a")
    box.first.fill(ref)
    box.first.press("Enter")
    # wait until the row with this reference is in the table
    row = page.locator("tbody tr.shipment-row").filter(has_text=ref)
    row.first.wait_for(state="visible", timeout=30000)
    page.wait_for_timeout(1000)
    return row.first


def _open_row(page, row, ref):
    url_before = page.url
    cell = row.locator(".mf-l-reference-text")
    (cell.first if cell.count() else row).click()
    for _ in range(40):
        page.wait_for_timeout(500)
        if page.url != url_before and "/shipment/" in page.url:
            break
    else:
        raise RuntimeError(f"shipment {ref} did not open")
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(2000)


def _open_internal_chat(page):
    chat = page.get_by_text("Chat", exact=True)
    if not _visible(chat, 2000):
        page.locator(".svg-icon._right-icon").first.click()       # >> opens Tasks / Chat
    chat.first.wait_for(state="visible", timeout=15000)
    chat.first.click()
    internal = page.get_by_text("Internal", exact=True)
    internal.first.wait_for(state="visible", timeout=15000)
    internal.first.click()
    page.wait_for_timeout(1000)


def _add_watchers(page, names):
    """Add each assignee to the internal chat. Returns the names added."""
    if not names:
        return []
    added = []
    page.locator(".chat-watcher-manage").first.click()
    search = page.get_by_role("textbox", name="Search user")
    search.first.wait_for(state="visible", timeout=10000)
    for name in names:
        search.first.click()
        search.first.press("Control+a")
        search.first.fill(name)
        page.wait_for_timeout(1500)
        # the dropdown lists "Already in room" people first; those need nothing
        already = page.evaluate(
            """(name) => {
                 const items = [...document.querySelectorAll('li')].filter(li => li.offsetParent);
                 let inRoom = false;
                 for (const li of items) {
                   const t = (li.innerText || '').trim();
                   if (/^already in room$/i.test(t)) { inRoom = true; continue; }
                   if (t.toLowerCase() === name.toLowerCase()) return inRoom;
                 }
                 return false;
               }""", name)
        if already:
            log(f"    {name}: already a watcher.")
            continue
        item = page.get_by_role("listitem").filter(
            has_text=re.compile(rf"^\s*{re.escape(name)}\s*$", re.I)).filter(visible=True)
        if not _visible(item, 5000):
            log(f"    {name}: not found in the user list, skipped.")
            continue
        item.first.click()
        page.wait_for_timeout(1000)
        added.append(name)
        log(f"    {name}: added as watcher.")
    page.get_by_role("button", name="Close").first.click()
    page.wait_for_timeout(800)
    return added


def _send_message(page, text):
    box = page.get_by_role("textbox", name="New message")
    box.first.wait_for(state="visible", timeout=10000)
    before = page.get_by_text(text, exact=True).count()
    box.first.click()
    box.first.fill(text)
    if DRY_RUN:
        # typed only: no Enter, no send button. Left on screen so it can be checked.
        log("    TEST: message typed, NOT sent. Browser stays open 20 s for checking.")
        page.wait_for_timeout(20000)
        box.first.fill("")                      # clear the box so nothing is left as a draft
        return "test"
    box.first.press("Enter")
    for _ in range(20):
        page.wait_for_timeout(500)
        if page.get_by_text(text, exact=True).count() > before:
            return "sent"
    # Enter did not send: click the round send button next to the box
    send = page.locator(".chat-input button, .chat-send, button:has(.svg-icon)").filter(visible=True)
    if send.count():
        send.last.click()
        for _ in range(20):
            page.wait_for_timeout(500)
            if page.get_by_text(text, exact=True).count() > before:
                return "sent"
    raise RuntimeError("message did not appear in the chat after sending")


# --- routing: arrival date ----------------------------------------------------

PORTAL_DT = "%d-%m-%Y %H:%M"          # how the routing date boxes show a date: 22-12-2026 13:00


def _portal_dt(iso_value):
    return datetime.fromisoformat(iso_value[:19]).strftime(PORTAL_DT)


def _open_consol_if_any(page, ref):
    """A shipment in a consol has a 'Consol' button at the top: the routing lives on the consol.
    Returns the consol number, or None when the shipment has no consol."""
    btn = page.get_by_role("button", name="Consol", exact=True)
    if not _visible(btn, 3000):
        return None
    btn.first.click()
    page.wait_for_timeout(1000)
    # the dropdown lists the consol first (e.g. KNLCOI2600048 CNQIN NLRTM), then its shipments
    entry = page.locator("div").filter(has_text=re.compile(r"^[A-Z]{3,}CO[A-Z]*\d{5,}[A-Z]{5}[A-Z]{5}$")).filter(visible=True)
    entry.first.wait_for(state="visible", timeout=10000)
    consol = re.match(r"^([A-Z]{3,}CO[A-Z]*\d{5,})", entry.last.inner_text().replace("\n", "").replace(" ", "")).group(1)
    url_before = page.url
    entry.last.click()
    for _ in range(40):
        page.wait_for_timeout(500)
        if page.url != url_before:
            break
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(2000)
    log(f"    in consol {consol}, opened it.")
    return consol


def _open_routing(page):
    link = page.get_by_text("View routing", exact=True)
    if not _visible(link, 3000):
        page.locator(".svg-icon._left-icon").first.click()       # << opens the routing panel
    link.first.wait_for(state="visible", timeout=15000)
    link.first.click()
    page.get_by_text("Edit Routing", exact=True).first.wait_for(state="visible", timeout=20000)
    page.wait_for_timeout(1500)


def _lane_tab(page):
    """Edit Routing tabs: '1. Origin', '2. Lane', '3. Destination'."""
    lane = page.get_by_text(re.compile(r"^\s*2\.\s*Lane\s*$")).filter(visible=True)
    lane.first.wait_for(state="visible", timeout=15000)
    lane.first.click()
    page.wait_for_timeout(1500)


def _containers(page):
    """Container numbers listed under 'Cargo' on the Edit Routing page (e.g. ONEU5911270)."""
    found = []
    for t in page.get_by_text(re.compile(r"^\s*[A-Z]{4}\d{7}\s*$")).filter(visible=True).all_inner_texts():
        t = t.strip()
        if t not in found:
            found.append(t)
    return found


def _arrival_block(page):
    """The Arrival box under 2.4 DESTINATION (holds 'Original' and 'Update')."""
    dest = page.get_by_text(re.compile(r"DESTINATION", re.I))
    if dest.count():
        dest.first.scroll_into_view_if_needed()
    block = page.locator("div").filter(has=page.get_by_text("Original", exact=True)) \
                              .filter(has=page.get_by_text("Update", exact=True)).filter(visible=True)
    block.last.wait_for(state="visible", timeout=10000)
    return block.last


def _set_manual(page):
    """Arrival header shows 'Auto' or 'Manual' with a gear icon; the update must be Manual."""
    head = page.locator("div").filter(has=page.get_by_text("Arrival", exact=True)) \
                             .filter(has_text=re.compile(r"\b(Auto|Manual)\b")).filter(visible=True).last
    text = head.inner_text()
    if re.search(r"\bManual\b", text):
        log("    arrival setting already Manual.")
        return
    mode = head.get_by_text(re.compile(r"^\s*Auto\s*$"))
    gear = head.locator("svg, i, .svg-icon").last
    (mode.first if mode.count() else gear).click()
    page.wait_for_timeout(600)
    manual = page.get_by_text("Manual", exact=True).filter(visible=True)
    if manual.count():
        manual.last.click()
        page.wait_for_timeout(600)
    if not re.search(r"\bManual\b", head.inner_text()):
        raise RuntimeError("could not switch the arrival setting to Manual")
    log("    arrival setting -> Manual.")


def _update_arrival(page, value):
    block = _arrival_block(page)
    box = block.locator("input").nth(1)                   # 0 = Original, 1 = Update
    old = box.input_value().strip()
    if old == value:
        log(f"    arrival Update already {value}.")
    else:
        box.click()
        box.press("Control+a")
        box.press_sequentially(value, delay=40)
        box.press("Enter")
        page.wait_for_timeout(600)
        got = box.input_value().strip()
        if got != value:
            raise RuntimeError(f"arrival Update shows '{got}', wanted '{value}'")
        log(f"    arrival Update: {old or '-'} -> {value}")
    _set_manual(page)
    return old


def _save_routing(page):
    if DRY_RUN:
        log("    TEST: routing filled, NOT saved.")
        return "test"
    save = page.get_by_role("button", name=re.compile(r"^\s*Save\s*$")).filter(visible=True)
    save.last.click()
    page.wait_for_timeout(2500)
    log("    routing saved.")
    return "saved"


def update_routing(page, ref, terminal_eta, shipment_url):
    """Arrival 'Update' for every container of the shipment (or consol), each one saved."""
    value = _portal_dt(terminal_eta)
    consol = _open_consol_if_any(page, ref)    # no 'Consol' button ('Convert to Consol' only) -> stay
    _open_routing(page)
    containers = _containers(page) or [None]
    log(f"    containers: {', '.join(c for c in containers if c) or 'one routing (no container list)'}")
    done = []
    for i, cno in enumerate(containers, 1):
        if cno:
            page.get_by_text(cno, exact=True).filter(visible=True).first.click()   # select the container
            page.wait_for_timeout(1500)
            log(f"    [{i}/{len(containers)}] container {cno}")
        _lane_tab(page)
        old = _update_arrival(page, value)
        _shot(page, f"{ref}_{cno or 'routing'}.png")
        status = _save_routing(page)
        done.append(f"{cno or 'routing'} {old or '-'} -> {value} {status}")
    page.goto(shipment_url, wait_until="domcontentloaded")    # back to the shipment
    page.wait_for_timeout(2500)
    where = f" (consol {consol})" if consol else ""
    return f"arrival{where}: " + "; ".join(done)


def _inspector(page, where):
    print(f"  INSPECTOR OPEN ({where}). Press Resume to continue.")
    try:
        page.pause()
    except Exception:
        pass


# --- per client ----------------------------------------------------------------

def notify_client(client, rows):
    mod = importlib.import_module(config.CLIENTS[client]["module"])
    shipments_url = mod.SHIPMENTS_URL
    log(f"=== {config.CLIENTS[client]['name']}: {len(rows)} shipment(s) ===")
    with sync_playwright() as pw:
        context = mod._launch_browser(pw)
        page = context.pages[0] if context.pages else context.new_page()
        page.set_default_timeout(30000)
        try:
            page = mod._login(context, page)
            if page is None:
                mod._profile_failed()
                for r in rows:
                    db.set_portal_status(r["ids"], "failed: portal login")
                return
            for r in rows:
                ref, text = r["shipment_id"], r["message"]
                log(f"  {ref}: {text}")
                try:
                    page.goto(shipments_url, wait_until="domcontentloaded")
                    page.wait_for_timeout(2000)
                    row = _search(page, ref)
                    names = page.evaluate(ASSIGNEES_JS, ref) or []
                    log(f"    assignees: {', '.join(names) or 'none found'}")
                    _open_row(page, row, ref)
                    shipment_url = page.url
                    note = update_routing(page, ref, r["terminal_eta"], shipment_url)
                    if client in config.CHAT_EXCLUDE:
                        log("    no chat message for this client.")
                    else:
                        _open_internal_chat(page)
                        added = _add_watchers(page, names)
                        status = _send_message(page, text)
                        note += f"; chat {status}: {text}"
                        if added:
                            note += f" (watchers added: {', '.join(added)})"
                    _shot(page, f"{client}_{ref}_done.png")
                    db.set_portal_status(r["ids"], ("test: " if DRY_RUN else "done: ") + note)
                    log(f"    DONE: {note}")
                except Exception as e:
                    shot = _shot(page, f"{client}_{ref}_error.png")
                    db.set_portal_status(r["ids"], f"failed: {str(e)[:150]}")
                    log(f"    FAILED: {e}  Screenshot: {shot}")
                    if INSPECT:
                        _inspector(page, f"error on {ref}")
            # the portal remembers the search per account: leave it empty, or the
            # next export (and the team's own browsers) show only the last shipment
            try:
                page.goto(shipments_url, wait_until="domcontentloaded")
                page.wait_for_timeout(2000)
                mod._clear_search(page)
            except Exception as e:
                log(f"  CHECK: could not empty the search box: {e}")
            if INSPECT:
                _inspector(page, "finished")
        finally:
            try:
                context.close()
            except Exception:
                pass


def run(result_ids):
    db.init()
    picked = db.query(f"SELECT * FROM results WHERE id IN ({','.join('?' * len(result_ids))})",
                      tuple(result_ids))
    # one message per shipment (a shipment can have several containers)
    by_client = {}
    for r in picked:
        if not (r["client_eta"] and r["terminal_eta"]) or not r["deviation_days"]:
            log(f"  {r['shipment_id']}: no ETA change to report, skipped.")
            continue
        ships = by_client.setdefault(r["client"], {})
        s = ships.setdefault(r["shipment_id"], {"shipment_id": r["shipment_id"], "ids": [],
                                                "message": message_for(r),
                                                "terminal_eta": r["terminal_eta"]})
        s["ids"].append(r["id"])
    if not by_client:
        log("Nothing to post.")
        return
    if DRY_RUN:
        log("TEST MODE: dates are filled but not saved, messages typed but not sent.")
    for client, ships in by_client.items():
        notify_client(client, list(ships.values()))
    log("Done.")


if __name__ == "__main__":
    ids = [int(a) for a in sys.argv[1:] if a.isdigit()]
    if not ids:
        print(__doc__)
        sys.exit(1)
    run(ids)
