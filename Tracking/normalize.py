"""
Terminal files -> master rows (one dict per vessel call).

  ECT  result JSON from Tracking/ect.py   (Object schedule, extracted in the console)
  RWG  Object Status Excel from rwg.py    (header row "Object | Inbound Code | ...")
  APM  Vessel Schedule CSV from apm.py

Master row keys: terminal, vessel, vessel_norm, visit_no, visit_key, operator, modality,
status, eta_kind (ETA/ATA), eta, etd, cargo_opening, cargo_closing, raw_json.
"""
import csv
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common import norm_vessel, parse_dt, parse_ect_dt, iso, blank

# Status words meaning the vessel has arrived: the arrival time is then actual (ATA)
ARRIVED_WORDS = ("ARRIVED", "WORKING", "ALONGSIDE", "OPERATIONAL", "DEPARTED", "CLOSED", "COMPLETE")


def _kind_from_status(status):
    s = (status or "").upper()
    return "ATA" if any(w in s for w in ARRIVED_WORDS) else "ETA"


def _key(visit_no, vessel_norm, eta):
    # no visit number: vessel + arrival time (two calls of one barge on a day stay separate)
    return visit_no if visit_no else f"{vessel_norm}|{eta or ''}"


def _row(terminal, vessel, visit_no, operator, modality, status, eta_kind, eta, etd,
         opening, closing, raw):
    vn = norm_vessel(vessel)
    eta_s = iso(eta)
    return {
        "terminal": terminal, "vessel": str(vessel).strip(), "vessel_norm": vn,
        "visit_no": visit_no or None, "visit_key": _key(visit_no, vn, eta_s),
        "operator": operator or None, "modality": (modality or "").upper() or None,
        "status": status or None, "eta_kind": eta_kind, "eta": eta_s, "etd": iso(etd),
        "cargo_opening": iso(opening), "cargo_closing": iso(closing), "raw_json": raw,
    }


# ─── ECT ───────────────────────────────────────────────────────────────────────

def ect(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    rows = data["rows"] if isinstance(data, dict) else data
    ref = parse_dt((data.get("extracted_at") if isinstance(data, dict) else None) or "") \
        or datetime.fromtimestamp(os.path.getmtime(path))

    out = []
    for r in rows:
        vessel = r.get("object") or r.get("OBJECT")
        if blank(vessel):
            continue
        ata = parse_ect_dt(r.get("ata"), ref)
        eta = parse_ect_dt(r.get("eta"), ref)
        out.append(_row(
            terminal=(r.get("terminal") or "").strip() or "ECT",
            vessel=vessel,
            visit_no=r.get("visit") or r.get("visitNo") or r.get("VISIT #"),
            operator=r.get("opr") or r.get("operator") or r.get("OPR"),
            modality=r.get("modality") or "DEEPSEA",      # extraction is filtered on Deepsea
            status=r.get("objectStatus"),
            eta_kind="ATA" if ata else "ETA",               # the ETA / ATA label is the flag
            eta=ata or eta,
            etd=parse_ect_dt(r.get("etd"), ref),
            opening=parse_ect_dt(r.get("opening"), ref),
            closing=parse_ect_dt(r.get("closing"), ref),
            raw=r,
        ))
    return out


# ─── RWG ───────────────────────────────────────────────────────────────────────

def rwg(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    header, out = None, []
    for row in ws.iter_rows(values_only=True):
        if header is None:
            if row and str(row[0] or "").strip().lower() == "object":
                header = [str(c or "").strip() for c in row]
            continue
        if not row or blank(row[0]):
            continue
        r = dict(zip(header, row))
        col = lambda i: row[i] if i < len(row) else None        # by letter, as specified
        status = col(6)
        out.append(_row(
            terminal="RWG",
            vessel=col(0),                         # A  vessel name
            visit_no=None if blank(col(9)) else str(col(9)).strip(),   # J  NLRTM call ref
            operator=col(3),                       # D  carrier
            modality=col(8),                       # I
            status=status,                         # G
            eta_kind=_kind_from_status(status),
            eta=parse_dt(col(5)),                  # F
            etd=parse_dt(col(7)),                  # H
            opening=parse_dt(col(10)),             # K
            closing=parse_dt(col(11)),             # L
            raw={k: v for k, v in r.items() if k},
        ))
    wb.close()
    return out


# ─── APM ───────────────────────────────────────────────────────────────────────

def apm(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        out = []
        for r in reader:
            r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
            name = r.get("Vessel name", "")
            if blank(name):
                continue
            # "BG Green 264759 | 264759" style: voyage after the name, when present
            vessel, voyage = name, None
            if "|" in name:
                head = name.split("|")[0].strip()
                parts = head.rsplit(" ", 1)
                if len(parts) == 2 and any(ch.isdigit() for ch in parts[1]):
                    vessel, voyage = parts[0], parts[1]
            status = r.get("Status")
            out.append(_row(
                terminal="APM",
                vessel=vessel,
                visit_no=voyage,
                operator=r.get("Line"),
                modality=r.get("Vessel type"),
                status=status,
                eta_kind=_kind_from_status(status),
                eta=parse_dt(r.get("Arrival time")),
                etd=parse_dt(r.get("Departure time")),
                opening=parse_dt(r.get("Start receive date") or r.get("Yard Opening Time")),
                closing=parse_dt(r.get("Cargo cutoff")),
                raw=r,
            ))
    return out


PARSERS = {"ECT": ect, "RWG": rwg, "APM": apm}


if __name__ == "__main__":
    # python Tracking/normalize.py ECT path\to\file
    src, p = sys.argv[1].upper(), sys.argv[2]
    rows = PARSERS[src](p)
    print(f"{src}: {len(rows)} rows")
    for r in rows[:5]:
        print({k: v for k, v in r.items() if k != "raw_json"})
