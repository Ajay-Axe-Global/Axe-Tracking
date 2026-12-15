"""
MyFreight shipment export ("<date> shipments.xlsx", sheet "shipments").

Promoted fields:
  shipment_id   Shipment ID
  vessel        Vessel
  client_eta    Update arrival date      (not Original)
  client_etd    Update departure date
  dest_terminal Dest terminal pick-up    (cross-check, first line of the address)
Context for the operator: container number, POL, POD, consignee, customer name, carrier.
The whole row is kept in raw_json.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from common import parse_dt, iso, blank, norm_terminal

COLUMNS = {
    "shipment_id": "Shipment ID",
    "vessel": "Vessel",
    "client_eta": "Update arrival date",
    "client_etd": "Update departure date",
    "dest_terminal_raw": "Dest terminal pick-up",
    "container_no": "Container number",
    "pol": "POL",
    "pod": "POD",
    "consignee": "Consignee",
    "customer": "Customer name",
    "carrier": "Carrier",
}
REQUIRED = ("Shipment ID", "Vessel", "Update arrival date")


def _clean(v):
    if blank(v):
        return None
    return " ".join(str(v).split()) if not hasattr(v, "year") else v


def parse(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb["shipments"] if "shipments" in wb.sheetnames else wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = [str(c or "").strip() for c in next(rows)]
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise ValueError(f"export is missing columns: {missing}")

    out = []
    for row in rows:
        r = dict(zip(header, row))
        if blank(r.get("Shipment ID")):
            continue
        rec = {k: r.get(col) for k, col in COLUMNS.items()}
        rec["shipment_id"] = str(rec["shipment_id"]).strip()
        rec["vessel"] = None if blank(rec["vessel"]) else str(rec["vessel"]).strip()
        rec["client_eta"] = iso(parse_dt(rec["client_eta"]))
        rec["client_etd"] = iso(parse_dt(rec["client_etd"]))
        raw_term = rec["dest_terminal_raw"]
        rec["dest_terminal"] = norm_terminal(raw_term)
        rec["dest_terminal_raw"] = None if blank(raw_term) else str(raw_term).split("\n")[0].strip()
        for k in ("container_no", "pol", "pod", "consignee", "customer", "carrier"):
            rec[k] = _clean(rec[k])
        rec["raw_json"] = {k: v for k, v in r.items() if k}
        out.append(rec)
    wb.close()
    return out
