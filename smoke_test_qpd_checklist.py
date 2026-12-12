"""QPD processing checklist and the bundled QPD Procedure Manual."""
import os, sys, tempfile
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="nl_")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from datetime import date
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
import qpd_checklist, firm_documents
app = create_app(); app.config["WTF_CSRF_ENABLED"] = False
fails = []
def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond: fails.append(msg)

with app.app_context():
    p = PolicyDocument.query.filter_by(title="QPD Procedure Manual").all()
    check(len(p) == 1 and p[0].category == "Firm Procedure" and "QPD" in (p[0].extracted_text or ""), "the manual is filed once, with searchable text")
    firm_documents.file_bundled_policies()
    check(PolicyDocument.query.count() == 1, "a second start does not file it again")
    st = User(username="staff1", name="Sam Staff", email="s@x.co", role="staff"); st.set_password("pw")
    sv = User(username="sup1", name="Sue Supervisor", email="sv@x.co", role="supervisor"); sv.set_password("pw")
    cl = Client(name="Demo Traders (Private) Limited"); other = Client(name="No Tax Ltd")
    db.session.add_all([st, sv, cl, other]); db.session.commit()
    eng = Engagement(client_id=cl.id, title="Tax 2026", type="Tax Advisory", manager_id=st.id)
    db.session.add(eng); db.session.commit()
    db.session.commit()
    cid, oid, sid, svid, pid = cl.id, other.id, st.id, sv.id, p[0].id
    qualifies = cl.qualifies_for_qpd

def login(uid):
    c = app.test_client()
    with c.session_transaction() as s: s["_user_id"] = str(uid); s["_fresh"] = True
    return c
with app.app_context():
    aid = User.query.filter_by(role="admin").first().id
admin, staff, sup = login(aid), login(sid), login(svid)
if not qualifies:
    with app.app_context():
        db.session.add(QPDEstimate(client_id=cid, tax_year=2026)); db.session.commit()

r = admin.get(f"/clients/{cid}/qpd?tax_year=2026&quarter=4"); html = r.get_data(as_text=True)
check(r.status_code == 200 and "QPD processing checklist" in html and "0 of 13" in html, "the checklist shows on the client's QPD page")
url = f"/clients/{cid}/qpd/2026/checklist/4"
def post(c, **states):
    data = {}
    for k, (was, new) in states.items():
        data[f"was_{k}"] = was
        if new: data[f"state_{k}"] = new
    r = c.post(url, data=data, follow_redirects=True); return r.get_data(as_text=True)

html = post(admin, data_request=("", "done"), fdms_vat_recon=("", "na"))
check("2 of 13" in html and "2 step(s) updated" in html, "ticks and N/A are saved")
html = post(admin, data_request=("", ""), fdms_vat_recon=("na", "na"))
check("2 of 13" in html, "a page opened before a tick was made does not undo it")
html = post(admin, data_request=("done", ""))
check("1 of 13" in html and "Cleared by" in html, "a tick can be cleared, and shows who cleared it")
html = post(admin, computation=("", "na"))
check("cannot be marked that way" in html and "1 of 13" in html, "steps that always apply cannot be marked N/A")
with app.app_context():
    from models import user_has_permission
r = admin.get("/qpd/?tax_year=2026"); html = r.get_data(as_text=True)
check(r.status_code == 200 and "of 13 steps" in html, "the dashboard shows checklist progress")
with app.app_context():
    other_q = QPDChecklistTick.query.filter_by(quarter=3).count()
check(other_q == 0, "each quarter has its own checklist")

# roles
with app.app_context():
    before = QPDChecklistTick.query.filter_by(item_key="manager_review").count()
r = staff.post(url, data={"was_manager_review": "", "state_manager_review": "done"}, follow_redirects=True)
with app.app_context():
    after = QPDChecklistTick.query.filter_by(item_key="manager_review", state="done").count()
check(before == 0 and after == 0, "a staff member cannot tick the manager review (status %s)" % r.status_code)
check(r.status_code == 200 and "Supervisor, Partner or Admin" in r.get_data(as_text=True), "staff on the client are told why")
sup.post(url, data={"was_manager_review": "", "state_manager_review": "done"}, follow_redirects=True)
admin.post(url, data={"was_manager_review": "", "state_manager_review": "done"}, follow_redirects=True)
with app.app_context():
    check(QPDChecklistTick.query.filter_by(item_key="manager_review", state="done").count() == 1, "a reviewer can tick the manager review")
check(admin.post(f"/clients/{oid}/qpd/2026/checklist/4", data={}).status_code == 404, "no checklist for a client without tax work")

r = admin.get("/clients/qpd-procedure-manual", follow_redirects=True)
check(r.status_code == 200 and r.data[:2] == b"PK", "the manual button downloads the Word file")

check(qpd_checklist.deadline(2026, 1, "data") == date(2026, 3, 6), "a weekend deadline moves to the Friday")
check([qpd_checklist.current_quarter(2026, d) for d in (date(2026,3,25), date(2026,3,26), date(2026,12,12), date(2026,12,31))] == [1, 2, 4, 4], "the current quarter follows the payment dates")

with app.app_context():
    db.session.delete(db.session.get(Client, cid)); db.session.commit()
    check(QPDChecklistTick.query.count() == 0, "deleting a client removes its ticks")
    db.session.delete(db.session.get(PolicyDocument, pid)); db.session.commit()
    firm_documents.file_bundled_policies()
    check(PolicyDocument.query.count() == 0, "a manual removed from the library is not put back")
print("FAILED" if fails else "ALL PASSED")
sys.exit(1 if fails else 0)
