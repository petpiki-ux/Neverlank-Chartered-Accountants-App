"""Bulk-file a folder of audit documents into the Audit Vault (the same filing the Audit Vault page does, without the 25 MB upload limit).

    python tools/import_audit_bundle.py --client "Heron Investment (Private) Limited" --engagement-id 12 --folder /path/to/documents \
        [--manifest index.xlsx] [--supplied-by "Candit"] [--reports-folder /path/to/reports] [--scans] [--dry-run]

* --folder: every file under it (sub-folders included) is filed once; an exact duplicate (same SHA-256) is reported and not filed again.
* --manifest: an Excel/CSV with the columns of the Index of documents received (No., Date received, Supplied by, Document(s), Prepared by /
  originator, Note). One AuditDelivery is made per row. A file is tied to a row when its name contains the row's number as "No 07" / "#07", or
  when the row's Document(s) text contains the file name; otherwise it is filed without a delivery and can be tied later on the page.
* --reports-folder: the reports we issued; filed as category "Audit report" and flagged as reports.
* --dry-run: reads everything, shows what would happen, changes nothing.
The documents are confidential client records: run this on the server (or a machine with the database URL), never commit them to git.
"""
import argparse
import os
import re
import sys
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(str(v).strip(), fmt).date()
        except ValueError:
            pass
    return None


def read_manifest(path):
    rows = []
    if path.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        ws = openpyxl.load_workbook(path, data_only=True, read_only=True).worksheets[0]
        grid = [list(r) for r in ws.iter_rows(values_only=True)]
    else:
        import csv
        with open(path, newline="", encoding="utf-8-sig") as f:
            grid = [r for r in csv.reader(f)]
    head = None
    for r in grid:
        cells = [str(c or "").strip().lower() for c in r]
        if head is None:
            if "no." in cells or "no" in cells:
                head = cells
            continue
        if not any(str(c or "").strip() for c in r):
            continue
        d = dict(zip(head, r))
        no = d.get("no.", d.get("no"))
        try:
            seq = int(float(no))
        except (TypeError, ValueError):
            continue
        rows.append({"seq": seq, "date": d.get("date received"), "by": d.get("supplied by"), "desc": d.get("document(s)"),
                     "orig": d.get("prepared by / originator"), "note": d.get("note")})
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engagement-id", type=int, required=True)
    ap.add_argument("--folder")
    ap.add_argument("--reports-folder")
    ap.add_argument("--manifest")
    ap.add_argument("--supplied-by")
    ap.add_argument("--scans", action="store_true", help="read scanned pages too (slow)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    from app import create_app
    from extensions import db
    from models import AuditDelivery, Engagement
    import audit_vault_service as svc

    app = create_app()
    with app.app_context():
        eng = db.session.get(Engagement, args.engagement_id)
        if eng is None:
            sys.exit(f"No engagement with id {args.engagement_id}.")
        upload_dir = os.path.join(app.config["UPLOAD_FOLDER"], "audit_vault")
        deliveries = {}
        if args.manifest and not args.dry_run:
            for r in read_manifest(args.manifest):
                d = AuditDelivery.query.filter_by(engagement_id=eng.id, seq=r["seq"]).first()
                if d is None:
                    d = AuditDelivery(engagement_id=eng.id, seq=r["seq"], date_received=_date(r["date"]),
                                      date_text=None if _date(r["date"]) else (str(r["date"]) if r["date"] else None), supplied_by=r["by"],
                                      description=r["desc"], originator=r["orig"], note=r["note"])
                    db.session.add(d)
                deliveries[r["seq"]] = d
            db.session.commit()
        manifest_rows = read_manifest(args.manifest) if args.manifest else []

        def delivery_for(filename):
            m = re.search(r"(?:\bno\.?\s*|#)0*(\d{1,3})\b", filename, re.I)
            if m and int(m.group(1)) in deliveries:
                return deliveries[int(m.group(1))].id
            low = filename.lower()
            for r in manifest_rows:
                if r["desc"] and low in str(r["desc"]).lower() and r["seq"] in deliveries:
                    return deliveries[r["seq"]].id
            return None

        counts = {"filed": 0, "duplicate": 0, "error": 0}

        def walk(folder, **meta):
            for root, _dirs, files in os.walk(folder):
                for name in sorted(files):
                    if name.startswith((".", "~$")):
                        continue
                    path = os.path.join(root, name)
                    if args.dry_run:
                        dup = svc.find_duplicate(eng.id, svc.sha256_file(path))
                        counts["duplicate" if dup else "filed"] += 1
                        print(("DUPLICATE of " + dup.ref_no if dup else "would file"), "-", name)
                        continue
                    try:
                        if svc._ext(name) == "zip":
                            results = svc.file_zip(eng, path, upload_dir=upload_dir, scratch_dir=os.path.join(os.path.dirname(path), ".avault_tmp"),
                                                   supplied_by=args.supplied_by, allow_scan=args.scans, **meta)
                        else:
                            results = [svc.file_document(eng, path, name, upload_dir=upload_dir, supplied_by=args.supplied_by, allow_scan=args.scans,
                                                         delivery_id=delivery_for(name), **meta)]
                    except Exception as exc:
                        db.session.rollback()
                        counts["error"] += 1
                        print("ERROR", name, str(exc)[:150])
                        continue
                    for r in results:
                        counts["filed" if r.status == "filed" else "duplicate"] += 1
                        print(r.status.upper(), r.evidence.ref_no, "-", name, r.message)

        if args.folder:
            walk(args.folder, category="Other")
        if args.reports_folder:
            walk(args.reports_folder, category="Audit report", is_report=True)
        print(f"Done{' (dry run)' if args.dry_run else ''}: {counts['filed']} filed, {counts['duplicate']} exact duplicates, {counts['error']} errors.")


if __name__ == "__main__":
    main()
