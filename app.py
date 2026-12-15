"""
Axe-Tracking UI and API (Flask). Serves public/ and starts the runs.

Browser automations run as separate processes (never inside Flask), one job at a
time: the client portals share one Chrome profile and a profile can only be open once.

Run:
    python app.py            -> http://localhost:5001   (use "localhost": Google sign-in returns there)
"""
import os
import sys
import atexit
import secrets
import subprocess
import threading
from datetime import datetime

from flask import Flask, jsonify, request, send_from_directory, abort

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import config
from database import db
from common import pending_code_request, answer_code_request, clear_code_request, profile_status
from Gmail.web import bp as gmail_bp

PUBLIC = os.path.join(ROOT, "public")
WORKFLOW_STATES = ["open", "in_progress", "corrected", "accepted", "closed"]

def _secret_key():
    """Stable key for the session cookie (Google sign-in), kept in a local file."""
    path = os.path.join(ROOT, ".flask_secret")
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as f:
            f.write(secrets.token_hex(32))
    with open(path, encoding="utf-8") as f:
        return f.read().strip()


app = Flask(__name__, static_folder=None)
app.secret_key = _secret_key()
app.register_blueprint(gmail_bp)
_job = {"proc": None, "name": None, "log": None, "started": None}
_lock = threading.Lock()


# ─── job lifetime: the job (and its Chrome windows) never outlives the app ─────
# Windows Job Object with KILL_ON_JOB_CLOSE: every process started by the job
# (run_terminals -> ECT/RWG/APM script -> Playwright -> Chrome) belongs to it, and
# Windows ends them all when the app exits, also when its window is closed.

def _make_kill_on_close_job():
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                        ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        job = k32.CreateJobObjectW(None, None)
        info = EXTENDED()
        info.BasicLimitInformation.LimitFlags = 0x2000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            return None
        return (k32, job)
    except Exception:
        return None


_winjob = _make_kill_on_close_job()


def _attach_to_job(proc):
    if not _winjob:
        return
    try:
        import ctypes
        k32, job = _winjob
        k32.OpenProcess.restype = ctypes.c_void_p
        h = k32.OpenProcess(0x1F0FFF, False, proc.pid)          # PROCESS_ALL_ACCESS
        k32.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(h))
        k32.CloseHandle(ctypes.c_void_p(h))
    except Exception:
        pass


def _kill_job_tree():
    """End the running job and everything it started (scripts, Playwright, Chrome)."""
    p = _job["proc"]
    if p is None or p.poll() is not None:
        return False
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        p.kill()
    try:
        p.wait(timeout=10)
    except Exception:
        pass
    return True


def _on_exit():
    clear_code_request()
    if _kill_job_tree():
        print("App stopped: the running job and its browser windows were closed.")


atexit.register(_on_exit)


# ─── jobs ──────────────────────────────────────────────────────────────────────

def _job_running():
    p = _job["proc"]
    return p is not None and p.poll() is None


def _start_job(name, args):
    with _lock:
        if _job_running():
            return False, f"'{_job['name']}' is still running"
        clear_code_request()           # never show a code popup from an earlier run
        log_path = os.path.join(config.LOG_DIR, f"{datetime.now():%Y%m%d_%H%M%S}_{name}.log")
        log = open(log_path, "w", encoding="utf-8")
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", AXE_UI="1")
        _job.update(
            proc=subprocess.Popen([sys.executable, "-u"] + args, cwd=ROOT, stdout=log,
                                  stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)),
            name=name, log=log_path, started=db.now())
        _attach_to_job(_job["proc"])
        return True, log_path


def _tail(path, lines=40):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()[-lines:]
    except Exception:
        return []


# ─── pages ─────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory(PUBLIC, "index.html")


@app.route("/public/<path:name>")
def public(name):
    return send_from_directory(PUBLIC, name)


# ─── API ───────────────────────────────────────────────────────────────────────

@app.route("/api/summary")
def summary():
    day = db.master_date()
    return jsonify({
        "master_date": day,
        "master": db.master_summary() if day else [],
        "clients": [{"key": k, "name": v["name"], "portal": v["portal"],
                     "chat": k not in config.CHAT_EXCLUDE}
                    for k, v in config.CLIENTS.items()],
        "client_stats": db.client_stats(),
        "workflow_states": WORKFLOW_STATES,
        "runs": db.latest_runs(15),
        "profile": profile_status(),
    })


@app.route("/api/results")
def results():
    client = request.args.get("client") or None
    return jsonify(db.latest_results(client))


@app.route("/api/results/<int:rid>/state", methods=["POST"])
def set_state(rid):
    state = (request.get_json(silent=True) or {}).get("state")
    if state not in WORKFLOW_STATES:
        abort(400, "unknown state")
    db.set_workflow_state(rid, state)
    return jsonify({"ok": True})


@app.route("/api/run/terminals", methods=["POST"])
def run_terminals():
    body = request.get_json(silent=True) or {}
    allowed = ["ECT", "RWG", "APM"]
    picked = [s for s in allowed if s in [str(x).upper() for x in (body.get("sources") or allowed)]]
    if not picked:
        return jsonify({"ok": False, "error": "tick at least one terminal"}), 400
    ok, info = _start_job("terminals", [os.path.join(ROOT, "Tracking", "run_terminals.py")] + picked)
    return (jsonify({"ok": True, "log": info}) if ok else (jsonify({"ok": False, "error": info}), 409))


@app.route("/api/setup/profile", methods=["POST"])
def setup_profile():
    """Create / sign in the shared Google profile used by the client portals."""
    ok, info = _start_job("profile setup", [os.path.join(ROOT, "Software", "setup_profile.py")])
    return (jsonify({"ok": True, "log": info}) if ok else (jsonify({"ok": False, "error": info}), 409))


@app.route("/api/notify", methods=["POST"])
def notify():
    """Post the ETA change of the selected results in the client portals."""
    body = request.get_json(silent=True) or {}
    ids = [int(i) for i in body.get("ids") or [] if str(i).isdigit()]
    if not ids:
        return jsonify({"ok": False, "error": "select at least one row"}), 400
    args = [os.path.join(ROOT, "Software", "notify.py")] + [str(i) for i in ids]
    if body.get("dry_run"):
        args.append("--dry-run")
    ok, info = _start_job("portal update", args)
    return (jsonify({"ok": True, "log": info}) if ok else (jsonify({"ok": False, "error": info}), 409))


@app.route("/api/run/client/<client>", methods=["POST"])
def run_client(client):
    if client not in config.CLIENTS:
        abort(404)
    if not db.master_date():
        return jsonify({"ok": False, "error": "no master data yet: run the terminals first"}), 409
    if profile_status()["state"] == "missing" and (request.get_json(silent=True) or {}).get("mode") != "mail":
        return jsonify({"ok": False, "error": "no Google profile on this machine: click 'Set up profile' first"}), 409
    args = [os.path.join(ROOT, "Software", "run_client.py"), client]
    mode = (request.get_json(silent=True) or {}).get("mode", "full")
    if mode == "mail":
        args += ["--mail-only", "12"]
    ok, info = _start_job(f"client_{client}", args)
    return (jsonify({"ok": True, "log": info}) if ok else (jsonify({"ok": False, "error": info}), 409))


@app.route("/api/job")
def job():
    running = _job_running()
    return jsonify({
        "running": running,
        "name": _job["name"],
        "started": _job["started"],
        "exit_code": None if running or _job["proc"] is None else _job["proc"].returncode,
        "log": _tail(_job["log"]) if _job["log"] else [],
        "code_request": pending_code_request() if running else None,
    })


@app.route("/api/job/stop", methods=["POST"])
def stop_job():
    """Stop button: end the job and close its browser windows."""
    name = _job["name"]
    stopped = _kill_job_tree()
    clear_code_request()
    if not stopped:
        return jsonify({"ok": False, "error": "no job is running"}), 409
    # mark the open run as stopped so the dashboard does not show it as running
    for r in db.query("SELECT id FROM runs WHERE status='running'"):
        db.finish_run(r["id"], "failed", "stopped by the user")
    try:
        with open(_job["log"], "a", encoding="utf-8") as f:
            f.write("\n*** Stopped by the user ***\n")
    except Exception:
        pass
    return jsonify({"ok": True, "stopped": name})


@app.route("/api/mfa", methods=["POST"])
def mfa():
    """Answer the open authenticator-code request. Empty code = 'I entered it in the browser'."""
    body = request.get_json(silent=True) or {}
    code = (body.get("code") or "").strip()
    if code and not code.isdigit():
        return jsonify({"ok": False, "error": "the code should be digits only"}), 400
    if not answer_code_request(body.get("id"), code):
        return jsonify({"ok": False, "error": "this code request is no longer open"}), 409
    return jsonify({"ok": True})


if __name__ == "__main__":
    db.init()
    clear_code_request()
    print(f"Axe-Tracking UI: http://localhost:{config.UI_PORT}")
    app.run(host="127.0.0.1", port=config.UI_PORT, debug=False, threaded=True)
