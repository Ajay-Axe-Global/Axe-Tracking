"""
setup_profile.py - create the shared Google browser profile used by all client portals.

Creates profiles/chrome_profile_source (if missing) and signs it in to Google with
SOURCE_GOOGLE_EMAIL / SOURCE_GOOGLE_PASSWORD from .env. Google's 2-step verification
is done by a person in the browser window. Once signed in, the portal scripts
(kuhlman.py, heumen.py, ...) reuse this profile with 'Continue with Google'.

Started from the dashboard ('Set up profile') or by hand:
    python Software\\setup_profile.py
"""

import os
import sys

SOFTWARE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SOFTWARE_DIR)
sys.path.insert(0, ROOT)

import config                                         # noqa: E402
from common import mark_profile                       # noqa: E402
from playwright.sync_api import sync_playwright, Error as PWError   # noqa: E402

PROFILE_DIR = config.PROFILE_SOURCE
GOOGLE_EMAIL = config.env("SOURCE_GOOGLE_EMAIL", config.EXPORT_MAILBOX)
GOOGLE_PASSWORD = config.env("SOURCE_GOOGLE_PASSWORD", "")

GOOGLE_SIGNIN = ("https://accounts.google.com/v3/signin/identifier"
                 "?continue=https%3A%2F%2Fmyaccount.google.com"
                 "&service=accountsettings&flowName=GlifWebSignIn&flowEntry=ServiceLogin")
LOGIN_TIMEOUT_S = 300             # sign-in incl. the manual 2-step


def _launch_browser(pw):
    opts = dict(
        user_data_dir=PROFILE_DIR,
        headless=False,
        no_viewport=True,
        args=["--disable-blink-features=AutomationControlled", "--hide-crash-restore-bubble",
              "--no-first-run", "--no-default-browser-check", "--start-maximized"],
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


def _signed_in(page):
    url = page.url
    return url.startswith("https://myaccount.google.com") and "signin" not in url


def _click_next(page, box):
    try:
        page.get_by_role("button", name="Next").first.click(timeout=5000)
    except Exception:
        try:
            box.first.press("Enter", timeout=3000)
        except Exception:
            pass


def _google_step(page, tick):
    """One Google sign-in screen. Returns True if an action was taken."""
    pw_box = page.get_by_role("textbox", name="Enter your password")
    if _visible(pw_box):
        print(f"  [{tick}s] Password screen. Entering the password...")
        pw_box.first.fill(GOOGLE_PASSWORD, timeout=10000)
        _click_next(page, pw_box)
        page.wait_for_timeout(3000)
        return True

    email_box = page.get_by_role("textbox", name="Email or phone")
    if _visible(email_box):
        print(f"  [{tick}s] Email screen. Entering {GOOGLE_EMAIL}...")
        email_box.first.fill(GOOGLE_EMAIL, timeout=10000)
        _click_next(page, email_box)
        page.wait_for_timeout(3000)
        return True

    account = page.locator(f'[data-identifier="{GOOGLE_EMAIL}"], [data-email="{GOOGLE_EMAIL}"]')
    if _visible(account, 500):
        print(f"  [{tick}s] Choosing saved account {GOOGLE_EMAIL}...")
        account.first.click()
        page.wait_for_timeout(2000)
        return True

    for name in ("Continue", "Allow", "I agree", "Not now", "Skip"):
        btn = page.get_by_role("button", name=name, exact=True)
        if _visible(btn, 300):
            print(f"  [{tick}s] Clicking '{name}'...")
            btn.first.click()
            page.wait_for_timeout(2000)
            return True

    if tick % 10 == 0:
        try:
            heading = page.locator("h1").first.inner_text(timeout=500).strip()
        except Exception:
            heading = ""
        if heading:
            print(f"  [{tick}s] Google shows '{heading}'. Complete it in the browser window.")
    return False


def ensure_google_login(page):
    print("Checking Google sign-in...")
    page.goto("https://myaccount.google.com/", wait_until="domcontentloaded")
    page.wait_for_timeout(2000)
    if _signed_in(page):
        print("  Profile already signed in to Google.")
        return True
    if not GOOGLE_PASSWORD:
        print("  SOURCE_GOOGLE_PASSWORD is not set in .env: sign in by hand in the browser window.")

    page.goto(GOOGLE_SIGNIN, wait_until="domcontentloaded")
    for tick in range(LOGIN_TIMEOUT_S):
        try:
            if _signed_in(page):
                print(f"  [{tick}s] Signed in to Google.")
                return True
            if "accounts.google.com" in page.url:
                if "challenge" in page.url and "challenge/pwd" not in page.url and tick % 15 == 0:
                    print(f"  [{tick}s] 2-step verification: complete it in the browser window...")
                if GOOGLE_PASSWORD and _google_step(page, tick):
                    continue
            page.wait_for_timeout(1000)
        except PWError as e:
            if "closed" in str(e).lower():
                raise
            page.wait_for_timeout(1000)
    print("  Google sign-in did not finish within 5 minutes.")
    return False


def main():
    new = not os.path.isdir(PROFILE_DIR)
    os.makedirs(PROFILE_DIR, exist_ok=True)
    print(f"Profile : {PROFILE_DIR} ({'new' if new else 'existing'})")
    print(f"Account : {GOOGLE_EMAIL}")
    with sync_playwright() as pw:
        context = _launch_browser(pw)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            ok = ensure_google_login(page)
        except PWError:
            print("  Browser was closed.")
            ok = False
        finally:
            try:
                context.close()
            except Exception:
                pass
    mark_profile(ok, GOOGLE_EMAIL, "signed in to Google" if ok else "Google sign-in not finished")
    print("\nPROFILE READY. The client portals will use it." if ok else "\nPROFILE NOT READY. Run the setup again.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
