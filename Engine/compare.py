"""
Phase 3: comparison engine. Reads master + input, writes results. Fetches nothing.

Master is prepared first: deepsea only, date = ATA if arrived else ETA,
deduplicated on source + visit (done by the master table's unique key).

Per shipment, four checks in order; the first that fails decides:
  1. vessel present?            blank / '-'                   -> VESSEL_MISSING_IN_CUSTOMER_DATA
  2. vessel in master?          exact, alias, fuzzy (operator) -> VESSEL_NOT_IN_TERMINAL_DATA
  3. exactly one visit?         calls within +/- window of the client ETA,
                                dest terminal breaks a tie    -> AMBIGUOUS_MATCH
  4. deviation 0 and terminal agrees?
        yes                     -> NO_DEVIATION (closed automatically)
        date differs            -> ETA_DEVIATION
        terminal differs        -> TERMINAL_DEVIATION
        both                    -> ETA_AND_TERMINAL_DEVIATION
Everything except NO_DEVIATION needs review.
"""
import os
import sys
import difflib
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from common import norm_vessel, blank, operator_families
from database import db

OUTCOMES = ("NO_DEVIATION", "ETA_DEVIATION", "TERMINAL_DEVIATION", "ETA_AND_TERMINAL_DEVIATION",
            "AMBIGUOUS_MATCH", "VESSEL_NOT_IN_TERMINAL_DATA", "VESSEL_MISSING_IN_CUSTOMER_DATA")


def _dt(s):
    return datetime.fromisoformat(s) if s else None


class Master:
    """Deepsea vessel calls of one day, indexed by normalised vessel name."""

    def __init__(self, rows, aliases=None):
        self.by_vessel = {}
        for r in rows:
            if (r.get("modality") or "").upper() != "DEEPSEA" or not r.get("eta"):
                continue
            self.by_vessel.setdefault(r["vessel_norm"], []).append(r)
        self.aliases = aliases or {}
        self.families = {v: set().union(*(operator_families(c.get("operator")) for c in calls))
                         for v, calls in self.by_vessel.items()}

    def find(self, vessel, carrier):
        """(calls, canonical name, tier) or (None, None, 'none')."""
        vn = norm_vessel(vessel)
        if vn in self.by_vessel:
            return self.by_vessel[vn], vn, "exact"

        alias = self.aliases.get(vn)
        if alias and alias["canonical"] in self.by_vessel:
            return self.by_vessel[alias["canonical"]], alias["canonical"], "alias"

        # fuzzy: within the same carrier family when both sides name one
        fams = operator_families(carrier)
        best, best_ratio = None, 0.0
        for name in self.by_vessel:
            other = self.families.get(name)
            same_op = bool(fams and other and fams & other)
            if fams and other and not same_op:
                continue
            need = config.FUZZY_MIN_RATIO if same_op else min(0.97, config.FUZZY_MIN_RATIO + 0.05)
            ratio = difflib.SequenceMatcher(None, vn, name).ratio()
            if ratio >= need and ratio > best_ratio:
                best, best_ratio = name, ratio
        if best:
            return self.by_vessel[best], best, "fuzzy"
        return None, None, "none"


def _pick_visit(calls, client_eta, dest_terminal):
    """(visit, note) when exactly one call fits, else (None, reason)."""
    window = config.MATCH_WINDOW_DAYS
    if client_eta:
        cands = [c for c in calls if abs((_dt(c["eta"]).date() - client_eta.date()).days) <= window]
    else:
        cands = list(calls)
    if not cands:
        dates = ", ".join(sorted({c["eta"][:10] for c in calls}))
        return None, f"no call within +/-{window} days of the client ETA (terminal calls: {dates})"
    if len(cands) == 1:
        return cands[0], ""
    if dest_terminal:
        same = [c for c in cands if c["terminal"] == dest_terminal]
        if len(same) == 1:
            return same[0], "tie broken on dest terminal"
        if same:
            cands = same
    terms = ", ".join(f"{c['terminal']} {c['eta'][:10]}" for c in cands)
    return None, f"{len(cands)} possible calls: {terms}"


def compare_one(s, master):
    ctx = {k: s.get(k) for k in ("container_no", "pol", "pod", "consignee", "customer",
                                  "carrier", "dest_terminal_raw")}
    base = {"input_id": s.get("id"), "shipment_id": s["shipment_id"],
            "container_no": s.get("container_no"), "vessel": s.get("vessel"),
            "client_eta": s.get("client_eta"), "terminal": None, "visit_no": None,
            "terminal_eta": None, "terminal_etd": None, "eta_kind": None, "deviation_days": None,
            "match_tier": "none", "note": "", "context_json": ctx}

    def done(outcome, **kw):
        base.update(kw, outcome=outcome, needs_review=0 if outcome == "NO_DEVIATION" else 1)
        return base

    # 1. vessel present
    if blank(s.get("vessel")):
        return done("VESSEL_MISSING_IN_CUSTOMER_DATA")

    # 2. vessel in master
    calls, canonical, tier = master.find(s["vessel"], s.get("carrier"))
    if not calls:
        return done("VESSEL_NOT_IN_TERMINAL_DATA")
    base.update(vessel=canonical, match_tier=tier)

    # 3. exactly one visit
    client_eta = _dt(s.get("client_eta"))
    visit, note = _pick_visit(calls, client_eta, s.get("dest_terminal"))
    if visit is None:
        return done("AMBIGUOUS_MATCH", note=note)
    base.update(terminal=visit["terminal"], visit_no=visit.get("visit_no"),
                terminal_eta=visit["eta"], terminal_etd=visit.get("etd"), eta_kind=visit.get("eta_kind"), note=note)

    # 4. deviation and terminal
    if client_eta is None:
        return done("ETA_DEVIATION", note="client ETA missing")
    deviation = (_dt(visit["eta"]).date() - client_eta.date()).days
    base["deviation_days"] = deviation
    dest = s.get("dest_terminal")
    terminal_ok = dest is None or dest == visit["terminal"]
    if dest is None:
        base["note"] = (base["note"] + "; " if base["note"] else "") + "no dest terminal to cross-check"
    if deviation == 0 and terminal_ok:
        return done("NO_DEVIATION")
    if deviation != 0 and terminal_ok:
        return done("ETA_DEVIATION")
    if deviation == 0:
        return done("TERMINAL_DEVIATION", note=f"client terminal {dest}")
    return done("ETA_AND_TERMINAL_DEVIATION", note=f"client terminal {dest}")


def run(client, input_run_id, master_day=None):
    """Compare one client's input run against the master. Returns (run_id, counts)."""
    db.init()
    master_day = master_day or db.master_date()
    if not master_day:
        raise RuntimeError("no master data yet: run the terminals first")
    master = Master(db.master_current(master_day), db.aliases())
    shipments = db.input_rows(input_run_id)

    run_id = db.start_run("compare", master_day, client)
    try:
        results = [compare_one(s, master) for s in shipments]
        db.save_results(run_id, client, results)
        counts = {}
        for r in results:
            counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
        closed = counts.get("NO_DEVIATION", 0)
        msg = (f"{len(results)} shipments vs master {master_day}: "
               f"{closed} closed, {len(results) - closed} to review")
        db.finish_run(run_id, "ok", msg)
        return run_id, counts
    except Exception as e:
        db.finish_run(run_id, "failed", str(e)[:500])
        raise


if __name__ == "__main__":
    # python Engine/compare.py <client> <input_run_id>
    rid, counts = run(sys.argv[1], int(sys.argv[2]))
    print(f"compare run {rid}: {counts}")
