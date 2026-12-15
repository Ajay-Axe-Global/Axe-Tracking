"""
Mail listener: wait for a client's "shipment export is ready" mail, take the
"Download shipment export" link, download the Excel and keep the original.

    wait_for_export(client, since_epoch) -> (file_path, gmail_message_id)

The link is downloaded with a plain HTTP request first. If the portal answers
with a web page instead of a file (login needed), the download is repeated in
Chrome with the client-portal profile (chrome_profile_source).
"""
import os
import re
import sys
import time
import html
from datetime import datetime
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import config
import gmail_client as gc


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self._href, self._text = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href, self._text = dict(attrs).get("href"), []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href:
            self.links.append((html.unescape(self._href), " ".join("".join(self._text).split())))
            self._href = None


def download_link(body, portal_host=None):
    """The 'Download shipment export' link in the mail body."""
    p = _Links()
    p.feed(body)
    for href, text in p.links:
        if "download" in text.lower() and href.startswith("http"):
            return href
    for href, _ in p.links:                    # button without text: link to the portal
        if portal_host and portal_host in href:
            return href
    m = re.search(r'https?://[^\s"\'<>]+export[^\s"\'<>]*', body, re.I)
    return m.group(0) if m else None


def _is_excel(data):
    return data[:2] == b"PK" or data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _http_download(url, path):
    import requests
    r = requests.get(url, timeout=60, allow_redirects=True)
    if r.status_code == 200 and _is_excel(r.content):
        with open(path, "wb") as f:
            f.write(r.content)
        return True
    return False


def _browser_download(url, path):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            config.PROFILE_SOURCE, channel="chrome", headless=False, accept_downloads=True,
            ignore_default_args=["--enable-automation"])
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            with page.expect_download(timeout=120000) as dl:
                try:
                    page.goto(url)
                except Exception:
                    pass                       # "Download is starting" aborts the navigation
            dl.value.save_as(path)
            return True
        finally:
            ctx.close()


def fetch_file(url, client):
    day_dir = os.path.join(config.CLIENT_DATA, client, datetime.now().strftime("%Y-%m-%d"))
    os.makedirs(day_dir, exist_ok=True)
    path = os.path.join(day_dir, f"{client}_export_{datetime.now():%H%M%S}.xlsx")
    if _http_download(url, path):
        print("  Downloaded with HTTP.")
        return path
    print("  Link needs the portal login, downloading in Chrome...")
    _browser_download(url, path)
    return path


def find_export(svc, client, since_epoch, seen=()):
    """Newest export mail for this client received after since_epoch, or None."""
    portal = config.CLIENTS[client]["portal"]
    query = f"{config.EXPORT_MAIL_QUERY} after:{int(since_epoch) - 60}"
    for msg_id in gc.search(svc, query):
        if msg_id in seen:
            continue
        msg = gc.get(svc, msg_id)
        if int(msg.get("internalDate", "0")) / 1000 < since_epoch - 60:
            continue
        body = gc.html_body(msg)
        link = download_link(body, portal)
        if not link:
            continue
        # several clients write to one mailbox: prefer this client's portal link / sender
        sender = gc.header(msg, "From").lower()
        keys = config.CLIENTS[client].get("mail_keys") or [portal]
        if any(k in link.lower() or k in sender for k in keys):
            return msg_id, link, gc.header(msg, "Subject")
        print(f"  Export mail {msg_id} is for another portal ({link[:60]}...), skipped.")
    return None


def wait_for_export(client, since_epoch, timeout_min=None, poll_sec=None, log=print):
    timeout_min = timeout_min or config.EXPORT_WAIT_MIN
    poll_sec = poll_sec or config.EXPORT_POLL_SEC
    svc = gc.service()
    end = time.time() + timeout_min * 60
    log(f"  Waiting for the {client} export mail in {config.EXPORT_MAILBOX} (up to {timeout_min} min)...")
    while time.time() < end:
        hit = find_export(svc, client, since_epoch)
        if hit:
            msg_id, link, subject = hit
            log(f"  Mail found: {subject}")
            return fetch_file(link, client), msg_id
        time.sleep(poll_sec)
    raise TimeoutError(f"no export mail for {client} within {timeout_min} minutes")


if __name__ == "__main__":
    # python Gmail/listener.py kuhlman [hours_back]   -> look for an export mail already received
    client = sys.argv[1]
    hours = float(sys.argv[2]) if len(sys.argv) > 2 else 12
    svc = gc.service()
    hit = find_export(svc, client, time.time() - hours * 3600)
    print(hit if hit else "no export mail found")
