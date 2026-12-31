"""Audit Vault: filing (duplicates, zip, page-wise text), search with page cites, issue checks, requests, exports, access, importer."""
import os, sys, tempfile, io, zipfile, datetime as dtm
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="nl_")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flask
from flask.testing import FlaskClient
_orig = FlaskClient.open
def _open(self, *a, **k):
    flask.g.pop("_login_user", None) if flask.has_app_context() else None
    return _orig(self, *a, **k)
FlaskClient.open = _open
from app import create_app
from extensions import db
from models import *
import audit_vault_service as svc
app = create_app(); app.config["WTF_CSRF_ENABLED"] = False
fails = []
def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond: fails.append(msg)

work = tempfile.mkdtemp(prefix="avw_")
def mkfile(name, text):
    p = os.path.join(work, name); open(p, "w").write(text); return p
def mkpdf(name, pages):
    from reportlab.pdfgen import canvas
    p = os.path.join(work, name); c = canvas.Canvas(p)
    for t in pages:
        c.drawString(72, 720, t); c.showPage()
    c.save(); return p
def mkxlsx(name):
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Ledger"; ws.append(["Date", "Payee", "Amount"]); ws.append(["2023-08-04", "Matsika Sanyika", 1200]); wb.save(os.path.join(work, name)); return os.path.join(work, name)

with app.app_context():
    aid = User.query.filter_by(role="admin").first().id
    cl = Client(name="Heron Test Co", created_by_id=aid); db.session.add(cl); db.session.commit()
    e = Engagement(client_id=cl.id, title="Court audit", type=AUDIT_TYPE if "AUDIT_TYPE" in globals() else "Audit", partner_id=aid,
                   period_end=dtm.date(2026, 12, 31), acceptance_required=False)
    db.session.add(e); db.session.commit(); eid = e.id
    outsider = User(username="out1", name="Out", email="o@x.co", role="staff"); outsider.set_password("pw"); db.session.add(outsider); db.session.commit(); oid = outsider.id
    up = os.path.join(app.config["UPLOAD_FOLDER"], "audit_vault")

    # --- filing and duplicates
    p1 = mkpdf("minutes.pdf", ["Minutes of 4 August 2023 resolution legal costs", "Page two: signed by Turner and Black"])
    r1 = svc.file_document(e, p1, "minutes.pdf", upload_dir=up, supplied_by="Candit", category="Minutes and resolutions")
    check(r1.status == "filed" and r1.evidence.ref_no == "E-001", "first file is E-001")
    check(r1.evidence.page_count == 2 and len(r1.evidence.texts) == 2, "a PDF is read page by page")
    r2 = svc.file_document(e, p1, "minutes copy.pdf", upload_dir=up)
    check(r2.status == "duplicate" and r2.evidence.id == r1.evidence.id and AuditEvidence.query.count() == 1, "exact duplicate is reported and not filed again")
    x = mkxlsx("ledger.xlsx"); r3 = svc.file_document(e, x, "ledger.xlsx", upload_dir=up)
    check(r3.evidence.ref_no == "E-002" and r3.evidence.texts[0].unit == "Sheet: Ledger", "workbook read sheet by sheet; next number E-002")
    t = mkfile("letter.txt", "Letter from Roberts: Candit management agreement ended long ago.")
    r4 = svc.file_document(e, t, "letter.txt", upload_dir=up)
    check(r4.evidence.text_status == "extracted", "text file extracted")
    zp = os.path.join(work, "bundle.zip")
    with zipfile.ZipFile(zp, "w") as z:
        z.write(p1, "dup/minutes.pdf"); z.writestr("new/lease.txt", "Lease at 247 Williams Way, rate per sqm"); z.writestr("../evil.txt", "x")
    res = svc.file_zip(e, zp, upload_dir=up, scratch_dir=os.path.join(work, "zz"))
    check([r.status for r in res].count("filed") == 2 and [r.status for r in res].count("duplicate") == 1, "zip: new members filed, duplicate skipped")
    check(not os.path.exists(os.path.join(work, "evil.txt")) and not os.path.exists(os.path.join(os.path.dirname(work), "evil.txt")), "zip path traversal does not escape")

    # --- search
    hits = svc.search(eid, "legal costs resolution")
    check(hits and hits[0]["cite"] == "E-001 p.1", "search cites the page: " + (hits[0]["cite"] if hits else "none"))
    check(not svc.search(eid, "legal zebra"), "all terms must be on the same page")
    check(svc.search(eid, '"rate per sqm"'), "quoted phrase search")
    check(not svc.search(eid, ""), "empty query")

    # --- issues and the evidence rule
    i1 = AuditIssue(engagement_id=eid, ref_no=svc.next_issue_ref(eid), kind="finding", title="Legal costs approved", statement="Turner signed")
    db.session.add(i1); db.session.commit()
    i2 = AuditIssue(engagement_id=eid, ref_no=svc.next_issue_ref(eid), kind="opinion", title="Chair should step aside", statement="x")
    db.session.add(i2); db.session.commit()
    check(any(l == "problem" for l, _ in svc.check_issue(i1)), "finding with no document is flagged")
    db.session.add(AuditIssueEvidence(issue_id=i1.id, basis="statement", note="Roberts says so")); db.session.commit(); db.session.refresh(i1)
    check(any("statements only" in m for _, m in svc.check_issue(i1)), "finding resting on statements only is flagged")
    db.session.add(AuditIssueEvidence(issue_id=i1.id, evidence_id=r1.evidence.id, basis="document", locator="p.2")); db.session.commit(); db.session.refresh(i1)
    check(not [m for l, m in svc.check_issue(i1) if l == "problem"], "finding with a document is accepted")
    check(any("authority" in m for _, m in svc.check_issue(i2)), "opinion without authority is flagged")
    check(i2.ref_no == "I-002", "issue numbering")

    # --- wording
    found = svc.wording_check("This is per source, unverified.\nFine line.")
    check(found and found[0][1] == 1, "disallowed wording found with its line")

    # --- exports
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(svc.export_index_xlsx(e)))
    check("Documents filed" in wb.sheetnames and wb["Documents filed"].max_row >= 5, "index workbook lists the documents")
    wb2 = openpyxl.load_workbook(io.BytesIO(svc.export_issues_xlsx(e)))
    check(wb2["Issues"].max_row == 3, "issues workbook lists the issues")
    check(svc.ask_evidence(eid, "legal costs")["status"] in ("not_configured", "ok", "error"), "ask_evidence returns a status without a key")

def login(uid):
    c = app.test_client()
    with c.session_transaction() as s: s["_user_id"] = str(uid); s["_fresh"] = True
    return c
admin = login(aid)
for tab in ("documents", "search", "ask", "issues", "requests", "deliveries", "wording"):
    r = admin.get(f"/engagements/{eid}/audit-vault?tab={tab}&q=legal")
    check(r.status_code == 200, f"page tab {tab} opens ({r.status_code})")
check("E-001 p.1" in admin.get(f"/engagements/{eid}/audit-vault?tab=search&q=legal").get_data(as_text=True), "search page shows the cite")
check(admin.get(f"/engagements/{eid}/audit-vault/evidence/1").status_code == 200, "evidence page")
check(admin.get(f"/engagements/{eid}/audit-vault/evidence/1/file").status_code == 200, "download")
check(admin.get(f"/engagements/{eid}/audit-vault/export/index.xlsx").status_code == 200, "export index")
check(admin.get(f"/engagements/{eid}/audit-vault/export/issues.xlsx").status_code == 200, "export issues")
r = admin.post(f"/engagements/{eid}/audit-vault/upload", data={"files": [(io.BytesIO(b"hello world minutes"), "up.txt")], "supplied_by": "Black", "new_delivery": "1", "delivery_description": "Black email"},
               content_type="multipart/form-data", follow_redirects=True)
check(r.status_code == 200 and b"1 document(s) filed" in r.data, "upload through the page")
r = admin.post(f"/engagements/{eid}/audit-vault/upload", data={"files": [(io.BytesIO(b"hello world minutes"), "up2.txt")]}, content_type="multipart/form-data", follow_redirects=True)
check(b"exact duplicate" in r.data, "upload of a duplicate says so")
admin.post(f"/engagements/{eid}/audit-vault/issues/add", data={"kind": "limitation", "title": "No reply from PFS"})
admin.post(f"/engagements/{eid}/audit-vault/requests/add", data={"to_party": "PFS", "description": "General ledger"})
with app.app_context():
    check(AuditIssue.query.count() == 3 and AuditRequest.query.count() == 1 and AuditDelivery.query.count() == 1, "issue, request and delivery recorded")
out = login(oid)
check(out.get(f"/engagements/{eid}/audit-vault").status_code == 403, "a user not on the engagement is refused")
check(out.get(f"/engagements/{eid}/audit-vault/evidence/1/file").status_code == 403, "...and cannot download its files")
check(admin.get(f"/engagements/{eid}/audit-vault/evidence/9999").status_code == 404, "unknown evidence is 404")


# --- whole-folder upload in pieces
import time, json as _json
def send(uid, name, data, relpath, step=7):
    out = None
    for off in range(0, max(len(data), 1), step):
        piece = data[off:off+step]
        r = admin.post(f"/engagements/{eid}/audit-vault/bulk/chunk", data={"upload_id": uid, "name": name, "relpath": relpath, "offset": off, "total": len(data), "chunk": (io.BytesIO(piece), "piece"), "supplied_by": "Candit"},
                       content_type="multipart/form-data")
        out = r.get_json(force=True) if r.data else {}
        out["_code"] = r.status_code
    return out
body = b"Agreement between Links and pawaTech, clause 4 leasing rate per sqm " * 3
o = send("a" * 32, "agreement.txt", body, "Folder A/Leases/agreement.txt")
check(o["_code"] == 200 and o["status"] == "filed", "chunked upload files the document: " + str(o))
with app.app_context():
    ev = AuditEvidence.query.filter_by(original_filename="agreement.txt").first()
    check(ev is not None and ev.notes == "Folder: Folder A/Leases" and ev.size_bytes == len(body), "folder path recorded; whole file assembled")
    evid = ev.id
for _ in range(50):
    with app.app_context():
        st = db.session.get(AuditEvidence, evid).text_status
    if st != "pending": break
    time.sleep(0.2)
check(st == "extracted", "pages read in the background after filing (status " + str(st) + ")")
with app.app_context(): check(svc.search(eid, "pawaTech clause"), "the background-read text is searchable")
o2 = send("b" * 32, "agreement copy.txt", body, "Folder B/agreement copy.txt")
check(o2["status"] == "duplicate", "chunked duplicate is skipped")
r = admin.post(f"/engagements/{eid}/audit-vault/bulk/chunk", data={"upload_id": "c" * 32, "name": "x.txt", "relpath": "x.txt", "offset": 0, "total": 20, "chunk": (io.BytesIO(b"12345"), "piece")}, content_type="multipart/form-data")
check(r.get_json()["status"] == "partial", "first piece accepted as partial")
r = admin.post(f"/engagements/{eid}/audit-vault/bulk/chunk", data={"upload_id": "c" * 32, "name": "x.txt", "relpath": "x.txt", "offset": 15, "total": 20, "chunk": (io.BytesIO(b"12345"), "piece")}, content_type="multipart/form-data")
check(r.status_code == 409 and r.get_json()["have"] == 5, "a piece out of step is refused and says where to resume")
o3 = send("d" * 32, "Thumbs.db", b"junk", "Thumbs.db")
check(o3["status"] == "skipped", "system files are skipped")
check(login(oid).post(f"/engagements/{eid}/audit-vault/bulk/chunk", data={"upload_id": "e" * 32, "name": "y.txt", "offset": 0, "total": 3, "chunk": (io.BytesIO(b"abc"), "piece")}, content_type="multipart/form-data").status_code == 403, "bulk upload refused for a user not on the engagement")
check(admin.get(f"/engagements/{eid}/audit-vault?tab=bulk").status_code == 200, "bulk page opens")
check(admin.post(f"/engagements/{eid}/audit-vault/bulk/begin", data={"new_delivery": "1", "delivery_description": "Folder"}).get_json()["delivery_id"], "bulk begin records the delivery")

# a zip sent through the chunk route is opened and each member filed
zb = io.BytesIO()
with zipfile.ZipFile(zb, "w") as z:
    z.writestr("a/one.txt", "first zipped document about the drone survey"); z.writestr("b/two.txt", "second zipped document about rent"); z.writestr("a/dup.txt", "hello world minutes")
zo = send("f" * 32, "pack.zip", zb.getvalue(), "pack.zip", step=len(zb.getvalue()) // 3 + 1)
check(zo["status"] == "filed" and zo["filed"] == 2 and zo["duplicates"] == 1, "a zip sent in pieces is opened: 2 filed, 1 duplicate: " + str(zo))
check(admin.get(f"/engagements/{eid}/audit-vault?tab=bulk").status_code == 200 and b"bv_files2" in admin.get(f"/engagements/{eid}/audit-vault?tab=bulk").data, "bulk page offers a file/zip picker")

# importer: dry run changes nothing, real run files and dedupes
sys.argv = ["x"]
from tools import import_audit_bundle as imp
folder = tempfile.mkdtemp(prefix="avf_"); open(os.path.join(folder, "No 03 lease.txt"), "w").write("lease text"); open(os.path.join(folder, "copy.txt"), "w").write("lease text")
import openpyxl
wbm = openpyxl.Workbook(); w = wbm.active; w.append(["No.", "Date received", "Supplied by", "Document(s)", "Prepared by / originator", "Note"]); w.append([3, "2026-12-01", "Candit", "Lease", "Roberts", ""])
mp = os.path.join(folder, "..", "manifest.xlsx"); wbm.save(mp)
with app.app_context(): before = AuditEvidence.query.count()
imp.main(["--engagement-id", str(eid), "--folder", folder, "--dry-run"])
with app.app_context(): check(AuditEvidence.query.count() == before, "importer dry run changes nothing")
imp.main(["--engagement-id", str(eid), "--folder", folder, "--manifest", mp, "--supplied-by", "Candit"])
with app.app_context():
    check(AuditEvidence.query.count() == before + 1, "importer files one and skips the exact duplicate")
    ev = AuditEvidence.query.filter_by(original_filename="No 03 lease.txt").first()
    check(ev is not None and ev.delivery is not None and ev.delivery.seq == 3, "importer ties the file to its manifest row")

print("\n%d failure(s)" % len(fails)); sys.exit(1 if fails else 0)
