"""
Phase 1: run ECT, RWG and APM once, normalise, fill master_visits for today.

Each terminal runs in its own process, so one crash does not stop the others.
The original files are kept under data/terminals/<date>/.

Run:
    python Tracking/run_terminals.py                  # all three
    python Tracking/run_terminals.py ECT APM          # only these
    python Tracking/run_terminals.py --import ECT path\\to\\result.json   # load a file, no browser
"""
import os
import sys
import shutil
import subprocess
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import config
from database import db
import normalize

SOURCES = ("ECT", "RWG", "APM")
MODULES = {"ECT": "ect", "RWG": "rwg", "APM": "apm"}


def fetch_one(source, result_file):
    """Child process: run one terminal script, write its output path to result_file."""
    import importlib
    mod = importlib.import_module(MODULES[source])
    if source == "APM":
        path = mod.run()
    else:
        d_from, d_to = config.default_dates()
        path = mod.run(d_from, d_to)
    with open(result_file, "w", encoding="utf-8") as f:
        f.write(path or "")


def _spawn(source):
    """Run one terminal in a child process (same console, so OTP prompts show), return the file path."""
    result_file = os.path.join(config.LOG_DIR, f"_result_{source}.txt")
    if os.path.exists(result_file):
        os.remove(result_file)
    subprocess.run([sys.executable, "-u", os.path.abspath(__file__), "--one", source, result_file],
                   cwd=ROOT)
    if not os.path.exists(result_file):
        return None
    with open(result_file, encoding="utf-8") as f:
        path = f.read().strip() or None
    os.remove(result_file)
    return path


def load(run_id, source, path, run_date):
    """Keep the original file, normalise it, replace today's rows for this source."""
    day_dir = os.path.join(config.TERMINAL_DATA, run_date)
    os.makedirs(day_dir, exist_ok=True)
    kept = os.path.join(day_dir, f"{source}_{os.path.basename(path)}")
    if os.path.abspath(path) != os.path.abspath(kept):
        shutil.copy2(path, kept)
    db.add_file(run_id, "terminal", source, kept)
    rows = normalize.PARSERS[source](kept)
    if not rows:   # never wipe today's master with an empty extract
        raise RuntimeError("file has 0 usable rows; master left unchanged")
    return db.replace_master(run_id, run_date, source, rows)


def run(sources=SOURCES, run_date=None):
    db.init()
    run_date = run_date or date.today().isoformat()
    run_id = db.start_run("terminals", run_date)
    done, failed = [], []
    for source in sources:
        print(f"\n=== {source} ===", flush=True)
        db.set_run_message(run_id, f"running {source}...")
        try:
            path = _spawn(source)
            if not path or not os.path.exists(path):
                raise RuntimeError("no file produced")
            n = load(run_id, source, path, run_date)
            done.append(f"{source} {n}")
            print(f"  {source}: {n} calls loaded", flush=True)
        except Exception as e:
            failed.append(f"{source} ({str(e)[:80]})")
            print(f"  {source} FAILED: {e}", flush=True)

    status = "ok" if not failed else ("partial" if done else "failed")
    msg = "loaded: " + (", ".join(done) or "none") + (" | failed: " + ", ".join(failed) if failed else "")
    db.finish_run(run_id, status, msg)
    print(f"\nTerminals run {run_id}: {status}. {msg}")
    return run_id, status


def import_file(source, path, run_date=None):
    db.init()
    run_date = run_date or date.today().isoformat()
    run_id = db.start_run("terminals", run_date)
    n = load(run_id, source, path, run_date)
    db.finish_run(run_id, "ok", f"imported {source} {n} from file")
    print(f"Imported {n} {source} calls for {run_date}.")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["--one"]:
        fetch_one(args[1].upper(), args[2])
    elif args[:1] == ["--import"]:
        import_file(args[1].upper(), args[2])
    else:
        run([a.upper() for a in args if a.upper() in SOURCES] or SOURCES)
