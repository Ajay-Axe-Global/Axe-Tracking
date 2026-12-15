"""
Phase 2 + 3 for one client:
  1. trigger the export on the client's portal (Software/<client>.py)
  2. wait for the export mail in the mailbox, download the Excel (kept as source)
  3. parse it with the client's parser profile -> input_shipments
  4. compare against the latest master -> results

Run:
    python Software/run_client.py kuhlman                    # full flow
    python Software/run_client.py kuhlman --mail-only 12     # no portal: use an export mail
                                                             # received in the last 12 hours
    python Software/run_client.py kuhlman --file path.xlsx   # no portal, no mail: load a file
"""
import os
import sys
import time
import subprocess
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "Gmail"))
import config
from database import db
import parsers
import listener
from Engine import compare


def trigger_export(client):
    """Run the portal automation in its own process. True if it finished OK."""
    module = config.CLIENTS[client]["module"]
    script = os.path.join(HERE, f"{module}.py")
    print(f"  Triggering the export on the {config.CLIENTS[client]['name']} portal...", flush=True)
    rc = subprocess.run([sys.executable, "-u", script], cwd=ROOT).returncode
    return rc == 0


def load_file(run_id, client, path, mail_id=None):
    file_id = db.add_file(run_id, "client", client, path, mail_id)
    rows = parsers.parse(client, path)
    n = db.add_inputs(run_id, file_id, client, rows)
    print(f"  {n} shipments loaded from {os.path.basename(path)}", flush=True)
    return n


def run(client, file=None, mail_hours=None):
    if client not in config.CLIENTS:
        raise SystemExit(f"unknown client '{client}', choose from {list(config.CLIENTS)}")
    db.init()
    run_id = db.start_run("client", date.today().isoformat(), client)
    try:
        if file:
            path, mail_id = os.path.abspath(file), None
        else:
            if mail_hours is not None:
                since = time.time() - mail_hours * 3600
            else:
                since = time.time()
                db.set_run_message(run_id, "exporting from the portal...")
                if not trigger_export(client):
                    print("  Portal script reported a problem; still waiting for the mail.")
            db.set_run_message(run_id, "waiting for the export mail...")
            path, mail_id = listener.wait_for_export(client, since,
                                                     timeout_min=1 if mail_hours is not None else None)
        db.set_run_message(run_id, "loading the export...")
        n = load_file(run_id, client, path, mail_id)
        db.finish_run(run_id, "ok", f"{n} shipments from {os.path.basename(path)}")
    except Exception as e:
        db.finish_run(run_id, "failed", str(e)[:500])
        print(f"  FAILED: {e}")
        return None

    cmp_id, counts = compare.run(client, run_id)
    closed = counts.get("NO_DEVIATION", 0)
    total = sum(counts.values())
    print(f"\n  {config.CLIENTS[client]['name']}: {total} shipments, {closed} closed, "
          f"{total - closed} to review")
    for k in compare.OUTCOMES:
        if counts.get(k):
            print(f"    {k:<34} {counts[k]}")
    return cmp_id


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        sys.exit(1)
    client = args[0].lower()
    if "--file" in args:
        run(client, file=args[args.index("--file") + 1])
    elif "--mail-only" in args:
        i = args.index("--mail-only")
        hours = float(args[i + 1]) if len(args) > i + 1 else 12
        run(client, mail_hours=hours)
    else:
        run(client)
