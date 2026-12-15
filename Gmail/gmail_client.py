"""
Gmail access for the export mailbox (read-only).

Reuses the token created by the gmail_fetch prototype:
    Gmail/tokens/<mailbox>.json   (scope gmail.readonly, refresh token inside)
The token is refreshed automatically and written back.
"""
import os
import sys
import base64

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


def token_path(mailbox=None):
    return os.path.join(config.GMAIL_DIR, "tokens", f"{(mailbox or config.EXPORT_MAILBOX).lower()}.json")


def service(mailbox=None):
    path = token_path(mailbox)
    if not os.path.exists(path):
        raise RuntimeError(f"no Gmail token for {mailbox or config.EXPORT_MAILBOX}: {path}")
    creds = Credentials.from_authorized_user_file(path)
    if not creds.valid:
        if creds.refresh_token:
            creds.refresh(Request())
            with open(path, "w", encoding="utf-8") as f:
                f.write(creds.to_json())
        else:
            raise RuntimeError("Gmail token expired and has no refresh token: connect the account again")
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def search(svc, query, limit=20):
    res = svc.users().messages().list(userId="me", q=query, maxResults=limit).execute()
    return [m["id"] for m in res.get("messages", [])]


def get(svc, msg_id):
    return svc.users().messages().get(userId="me", id=msg_id, format="full").execute()


def header(msg, name):
    for h in msg.get("payload", {}).get("headers", []):
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def html_body(msg):
    """The text/html part of the message (or text/plain if there is none)."""
    found = {"text/html": None, "text/plain": None}

    def walk(part):
        mime = part.get("mimeType", "")
        data = part.get("body", {}).get("data")
        if data and mime in found and found[mime] is None:
            found[mime] = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
        for p in part.get("parts", []) or []:
            walk(p)

    walk(msg.get("payload", {}))
    return found["text/html"] or found["text/plain"] or ""
