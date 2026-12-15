"""
Email tab: connect Gmail accounts (Google sign-in) and read their inboxes.
Ported from the gmail_fetch prototype as a Flask blueprint.

Google Cloud project : axe-tracking (OAuth client type "web")
Redirect URI         : http://localhost:5001/gmail-fetch   (registered in Google Cloud)
Access               : gmail.readonly (read only: never sends, changes or deletes mail)

Tokens: Gmail/tokens/<email>.json, shared with the export listener.
"""
import os
import sys
import base64
from email.utils import parseaddr
from urllib.parse import urlencode

os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")   # http is fine on localhost only
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

from flask import Blueprint, jsonify, redirect, request, session
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

CLIENT_SECRET = os.path.join(config.GMAIL_DIR, "client_secret.json")
TOKENS_DIR    = os.path.join(config.GMAIL_DIR, "tokens")
REDIRECT_URI  = f"http://localhost:{config.UI_PORT}/gmail-fetch"

GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email", GMAIL_SCOPE]
PAGE_SIZE = 25

os.makedirs(TOKENS_DIR, exist_ok=True)
bp = Blueprint("gmail", __name__)


# ─── tokens ────────────────────────────────────────────────────────────────────

def _token_path(email):
    safe = "".join(ch if ch.isalnum() or ch in "@._-" else "_" for ch in email.lower())
    return os.path.join(TOKENS_DIR, f"{safe}.json")


def _save_creds(email, creds):
    with open(_token_path(email), "w", encoding="utf-8") as f:
        f.write(creds.to_json())


def _accounts():
    return sorted(f[:-5] for f in os.listdir(TOKENS_DIR) if f.endswith(".json"))


def _load_creds(email):
    path = _token_path(email)
    if not os.path.exists(path):
        return None
    creds = Credentials.from_authorized_user_file(path)
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _save_creds(email, creds)
        except Exception:
            return None
    return creds if creds.valid else None


def _gmail(email):
    creds = _load_creds(email)
    return build("gmail", "v1", credentials=creds, cache_discovery=False) if creds else None


def _reconnect(email):
    return jsonify({"error": "reconnect", "message": f"{email} needs to be connected again."}), 401


# ─── message parsing ───────────────────────────────────────────────────────────

def _header(headers, name):
    for h in headers or []:
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


def _decode(data):
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace") if data else ""


def _walk(payload, out):
    mime = payload.get("mimeType", "")
    body = payload.get("body", {}) or {}
    if payload.get("filename"):
        out["attachments"].append({"filename": payload["filename"], "mimeType": mime,
                                   "size": body.get("size", 0)})
    elif mime == "text/html" and body.get("data"):
        out["html"] += _decode(body["data"])
    elif mime == "text/plain" and body.get("data"):
        out["text"] += _decode(body["data"])
    for part in payload.get("parts", []) or []:
        _walk(part, out)


def _summary(msg):
    headers = msg.get("payload", {}).get("headers", [])
    name, addr = parseaddr(_header(headers, "From"))
    labels = msg.get("labelIds", [])
    return {"id": msg["id"], "fromName": name or addr, "fromEmail": addr,
            "subject": _header(headers, "Subject") or "(no subject)",
            "date": _header(headers, "Date"), "internalDate": int(msg.get("internalDate", 0)),
            "snippet": msg.get("snippet", ""), "unread": "UNREAD" in labels}


def _back_to_email_tab(**params):
    return redirect("/?" + urlencode({"tab": "email", **params}))


# ─── sign-in ───────────────────────────────────────────────────────────────────

@bp.route("/gmail/login")
def login():
    if not os.path.exists(CLIENT_SECRET):
        return _back_to_email_tab(oauth_error="client_secret.json is missing in the Gmail folder")
    flow = Flow.from_client_secrets_file(CLIENT_SECRET, scopes=SCOPES, redirect_uri=REDIRECT_URI)
    hint = request.args.get("email", "").strip()
    params = dict(access_type="offline", include_granted_scopes="true",
                  prompt="consent" if hint else "consent select_account")
    if hint:
        params["login_hint"] = hint            # skips Google's account chooser
    url, state = flow.authorization_url(**params)
    session["oauth_state"] = state
    session["code_verifier"] = flow.code_verifier
    return redirect(url)


@bp.route("/gmail-fetch")
def callback():
    """OAuth redirect URI registered in Google Cloud."""
    if request.args.get("error"):
        return _back_to_email_tab(oauth_error=request.args["error"])
    state = session.pop("oauth_state", None)
    if not state or state != request.args.get("state"):
        return _back_to_email_tab(oauth_error="Sign-in session expired, please try again "
                                              "(open the app as http://localhost:%d)" % config.UI_PORT)
    flow = Flow.from_client_secrets_file(CLIENT_SECRET, scopes=SCOPES, state=state,
                                         redirect_uri=REDIRECT_URI)
    flow.code_verifier = session.pop("code_verifier", None)
    try:
        flow.fetch_token(authorization_response=request.url)
    except Exception as e:
        return _back_to_email_tab(oauth_error=f"Token exchange failed: {e}")

    creds = flow.credentials
    granted = set(creds.granted_scopes or request.args.get("scope", "").split())
    if GMAIL_SCOPE not in granted:
        return _back_to_email_tab(oauth_error=(
            "Gmail access was not granted. Tick 'Read your email messages and settings' on the "
            "Google consent screen and try again."))
    try:
        profile = build("gmail", "v1", credentials=creds, cache_discovery=False) \
            .users().getProfile(userId="me").execute()
    except Exception as e:
        return _back_to_email_tab(oauth_error=f"Gmail API call failed: {e}")
    email = profile["emailAddress"].lower()
    _save_creds(email, creds)
    return _back_to_email_tab(account=email)


@bp.route("/gmail/logout/<path:email>", methods=["POST"])
def logout(email):
    path = _token_path(email)
    if os.path.exists(path):
        os.remove(path)
    return jsonify({"ok": True})


# ─── JSON API ──────────────────────────────────────────────────────────────────

@bp.route("/api/gmail/accounts")
def accounts():
    return jsonify([{"email": e, "connected": _load_creds(e) is not None,
                     "export_mailbox": e == config.EXPORT_MAILBOX.lower()} for e in _accounts()])


@bp.route("/api/gmail/labels")
def labels():
    email = request.args.get("account", "")
    svc = _gmail(email)
    if svc is None:
        return _reconnect(email)
    items = svc.users().labels().list(userId="me").execute().get("labels", [])
    wanted = ["INBOX", "UNREAD", "STARRED", "IMPORTANT", "SENT", "SPAM"]
    return jsonify({"system": [l for l in items if l["id"] in wanted],
                    "user": sorted((l for l in items if l.get("type") == "user"),
                                   key=lambda l: l["name"].lower())})


@bp.route("/api/gmail/messages")
def messages():
    email = request.args.get("account", "")
    svc = _gmail(email)
    if svc is None:
        return _reconnect(email)
    label = request.args.get("label", "INBOX")
    query = request.args.get("q", "").strip()
    try:
        listing = svc.users().messages().list(
            userId="me", labelIds=[label] if label else None, q=query or None,
            maxResults=PAGE_SIZE, pageToken=request.args.get("pageToken") or None).execute()
        ids = [m["id"] for m in listing.get("messages", [])]
        found = {}

        def _collect(_rid, response, exception):
            if exception is None:
                found[response["id"]] = _summary(response)

        batch = svc.new_batch_http_request(callback=_collect)
        for mid in ids:
            batch.add(svc.users().messages().get(userId="me", id=mid, format="metadata",
                                                 metadataHeaders=["From", "Subject", "Date"]))
        if ids:
            batch.execute()
        return jsonify({"messages": [found[i] for i in ids if i in found],
                        "nextPageToken": listing.get("nextPageToken")})
    except HttpError as e:
        return jsonify({"error": "gmail", "message": str(e)}), 502


@bp.route("/api/gmail/message/<msg_id>")
def message(msg_id):
    email = request.args.get("account", "")
    svc = _gmail(email)
    if svc is None:
        return _reconnect(email)
    try:
        msg = svc.users().messages().get(userId="me", id=msg_id, format="full").execute()
    except HttpError as e:
        return jsonify({"error": "gmail", "message": str(e)}), 502
    payload = msg.get("payload", {})
    parts = {"html": "", "text": "", "attachments": []}
    _walk(payload, parts)
    headers = payload.get("headers", [])
    return jsonify({**_summary(msg), "to": _header(headers, "To"), "cc": _header(headers, "Cc"),
                    **parts})
