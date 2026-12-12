"""Leave applications and management approval (HR & Administration > Leave): staff apply, a Partner or the Admin approves or declines, nothing
comes off the balance until approval, cancelling, balance re-checks, who may decide (never their own, except the Admin), the Admin's own leave approved at once,
notifications, and the migration of older records to Approved."""
import os, sys, tempfile
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="nl_")
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flask
from flask.testing import FlaskClient
_orig = FlaskClient.open
def _open(self, *a, **k):
    flask.g.pop("_login_user", None) if flask.has_app_context() else None
    return _orig(self, *a, **k)
FlaskClient.open = _open
from datetime import date, timedelta
from app import create_app
from extensions import db
from models import *
import leave_calc

app = create_app(); app.config["WTF_CSRF_ENABLED"] = False
fails = []
def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond: fails.append(msg)
def login(uid):
    c = app.test_client()
    with c.session_transaction() as s:
        s["_user_id"] = str(uid); s["_fresh"] = True
    return c


with app.app_context():
    adm = User(username="mp", name="Managing Partner", role="admin", email="mp@example.com"); adm.set_password("x")
    par = User(username="par", name="Pat Partner", role="partner", email="pat@example.com"); par.set_password("x")
    sup = User(username="sup", name="Sam Supervisor", role="supervisor"); sup.set_password("x")
    tendai = User(username="tendai", name="Tendai Moyo", role="staff", email="tendai@example.com"); tendai.set_password("x")
    rudo = User(username="rudo", name="Rudo Chari", role="staff"); rudo.set_password("x")
    nolink = User(username="nolink", name="No Profile", role="staff"); nolink.set_password("x")
    db.session.add_all([adm, par, sup, tendai, rudo, nolink]); db.session.commit()
    today = date.today()
    emps = {}
    for key, u in dict(adm=adm, par=par, sup=sup, t=tendai, r=rudo).items():
        e = PayrollEmployee(scope="internal", full_name=u.name, user_id=u.id, date_joined=today - timedelta(days=800), created_by_id=adm.id)
        db.session.add(e); emps[key] = e
    db.session.commit()
    ids = dict(adm=adm.id, par=par.id, sup=sup.id, t=tendai.id, r=rudo.id, nl=nolink.id, **{"e" + k: v.id for k, v in emps.items()})
    annual = LeaveType.query.filter_by(name="Annual/Vacation Leave").first().id
    sick = LeaveType.query.filter_by(name="Sick Leave").first().id
    for k in ("t", "par", "adm"):
        bal = leave_calc.get_or_create_balance(emps[k], LeaveType.query.get(annual)); bal.brought_forward = 20.0; bal.taken_days = 0.0; bal.last_accrual_date = today
    db.session.commit()

A, P, S, T, R, NL = (login(ids[k]) for k in ("adm", "par", "sup", "t", "r", "nl"))
def bal_of(key):
    with app.app_context():
        b = LeaveBalance.query.filter_by(employee_id=ids["e" + key], leave_type_id=annual).first()
        return (b.current_balance, b.taken_days) if b else None
def recs(**kw):
    with app.app_context():
        return LeaveRecord.query.filter_by(**kw).order_by(LeaveRecord.id).all()
def messages_to(uid):
    with app.app_context():
        return [m.message.subject for m in MessageRecipient.query.filter_by(user_id=uid).all()]
def apply(c, **kw):
    d = {"leave_type_id": annual, "start_date": "2026-11-02", "end_date": "2026-11-06"}
    d.update(kw)
    return c.post("/hr/leave/apply", data=d, follow_redirects=True)

# --- applying ---
b = T.get("/hr/leave").get_data(as_text=True)
check("Apply for leave" in b and "Send for approval" in b, "staff sees the application form")
r = apply(T)
check(b"has been sent for approval" in r.data, "application sent for approval")
app_rec = recs(employee_id=ids["et"])[0]
check(app_rec.status == "Pending" and app_rec.days == 5.0 and app_rec.recorded_by_id == ids["t"], "stored as Pending with 5 working days")
check(bal_of("t") == (20.0, 0.0), "nothing comes off the balance while pending")
check("Leave application: Tendai Moyo" in messages_to(ids["par"]) and "Leave application: Tendai Moyo" in messages_to(ids["adm"]), "Partner and Admin are messaged")
check("Leave application: Tendai Moyo" not in messages_to(ids["sup"]) and "Leave application: Tendai Moyo" not in messages_to(ids["t"]), "supervisor and the applicant are not")
b = T.get("/hr/leave").get_data(as_text=True)
check("My leave applications" in b and "Awaiting approval" in b, "the applicant sees it as awaiting approval")
check("Leave taken in 2026" in b and "No leave recorded for 2026" in b, "pending leave is not leave taken")
b = P.get("/hr/leave").get_data(as_text=True)
check("awaiting approval (1)" in b and "Approve" in b and "Decline" in b, "a Partner sees it waiting with Approve / Decline")
check("awaiting approval (1)" not in S.get("/hr/leave").get_data(as_text=True), "a supervisor does not see the approval queue")
check("1 awaiting approval" in P.get("/hr/").get_data(as_text=True) and "awaiting approval" not in T.get("/hr/").get_data(as_text=True), "HR page badge for approvers only")

# validation on application
r = apply(T, start_date="2026-11-05", end_date="2026-11-09")
check(b"already has a leave application awaiting approval" in r.data and len(recs(employee_id=ids["et"])) == 1, "an overlapping application is refused")
r = apply(T, start_date="2026-12-01", end_date="2027-01-15", days="16")
check(b"Only 15.00 day(s)" in r.data or b"already waiting for approval" in r.data, "days already pending count against the balance")
r = apply(T, start_date="2026-11-21", end_date="2026-11-22")
check(b"no working days" in r.data, "a weekend alone is refused")
check(len(recs(employee_id=ids["et"])) == 1, "refused applications are not stored")
check(b"No Payroll employee profile" in apply(NL).data, "no linked profile - cannot apply")
check(T.post("/hr/leave/apply", data={"employee_id": ids["er"], "leave_type_id": sick, "start_date": "2026-12-14", "end_date": "2026-12-14"}, follow_redirects=True).status_code == 200
      and len(recs(employee_id=ids["er"])) == 0, "applying always applies for yourself (employee_id ignored)")
for x in recs(employee_id=ids["et"], leave_type_id=sick):
    A.post(f"/hr/leave/records/{x.id}/delete")

# --- who can decide ---
check(T.post(f"/hr/leave/applications/{app_rec.id}/approve").status_code == 403, "staff cannot approve")
check(S.post(f"/hr/leave/applications/{app_rec.id}/approve").status_code == 403, "a supervisor cannot approve")
check(R.post(f"/hr/leave/applications/{app_rec.id}/decline", data={"decision_note": "no"}).status_code == 403, "another staff member cannot decline")
check(recs(employee_id=ids["et"])[0].status == "Pending", "still pending")

# --- decline needs a reason ---
r = P.post(f"/hr/leave/applications/{app_rec.id}/decline", data={"decision_note": ""}, follow_redirects=True)
check(b"Give a short reason" in r.data and recs(employee_id=ids["et"])[0].status == "Pending", "declining without a reason is refused")
r = P.post(f"/hr/leave/applications/{app_rec.id}/decline", data={"decision_note": "Audit season - please move to December"}, follow_redirects=True)
x = recs(employee_id=ids["et"])[0]
check(x.status == "Declined" and x.decided_by_id == ids["par"] and "Audit season" in x.decision_note, "declined with the reason and who decided")
check(bal_of("t") == (20.0, 0.0), "declining changes no balance")
check("Leave declined" in messages_to(ids["t"]), "the applicant is messaged")
b = T.get("/hr/leave").get_data(as_text=True)
check("Declined by Pat Partner" in b and "Audit season" in b, "the applicant sees who declined and why")
check(P.post(f"/hr/leave/applications/{x.id}/approve", follow_redirects=True).status_code == 200 and recs(employee_id=ids["et"])[0].status == "Declined", "a decided application cannot be approved afterwards")
# a declined range can be applied for again
r = apply(T, start_date="2026-11-02", end_date="2026-11-06")
check(b"has been sent for approval" in r.data, "after a decline the same dates can be applied for again")

# --- approve ---
second = [x for x in recs(employee_id=ids["et"]) if x.status == "Pending" and x.leave_type_id == annual][0]
r = P.post(f"/hr/leave/applications/{second.id}/approve", data={"decision_note": "Enjoy"}, follow_redirects=True)
x = recs(id=second.id)[0]
check(b"Approved: 5 day(s) of Annual/Vacation Leave for Tendai Moyo" in r.data and b"15.00 day(s) remain" in r.data, "approved; 15 days remain")
check(x.status == "Approved" and x.decided_by_id == ids["par"] and x.decision_note == "Enjoy", "approval stored")
check(bal_of("t") == (15.0, 5.0), "the days come off the balance on approval")
check("Leave approved" in messages_to(ids["t"]), "the applicant is messaged")
b = T.get("/hr/leave").get_data(as_text=True)
check("Leave taken in 2026" in b and "Pat Partner" in b, "approved leave is in the history with the approver")
check(P.post(f"/hr/leave/applications/{x.id}/approve", follow_redirects=True).status_code == 200 and bal_of("t") == (15.0, 5.0), "approving twice does not deduct twice")

# --- approval re-checks the balance ---
r = apply(T, start_date="2026-12-01", end_date="2026-12-31", days="14")
third = [x for x in recs(employee_id=ids["et"]) if x.status == "Pending"][0]
with app.app_context():
    bl = LeaveBalance.query.filter_by(employee_id=ids["et"], leave_type_id=annual).first(); bl.taken_days = 18.0; db.session.commit()   # balance falls meanwhile
r = P.post(f"/hr/leave/applications/{third.id}/approve", follow_redirects=True)
check(b"Only 2.00 day(s)" in r.data and recs(id=third.id)[0].status == "Pending", "approval refused if the balance no longer covers it")
with app.app_context():
    bl = LeaveBalance.query.filter_by(employee_id=ids["et"], leave_type_id=annual).first(); bl.taken_days = 5.0; db.session.commit()

# --- cancel ---
check(R.post(f"/hr/leave/applications/{third.id}/cancel").status_code == 403, "another person cannot cancel it")
r = T.post(f"/hr/leave/applications/{third.id}/cancel", follow_redirects=True)
check(recs(id=third.id)[0].status == "Cancelled" and bal_of("t") == (15.0, 5.0), "withdrawing a pending application changes no balance")
# approved leave in the past cannot be cancelled by the member; future approved can, and the days go back
past = recs(employee_id=ids["et"], status="Approved")[0]
check(past.start_date < date.today() and b"can be cancelled" in T.post(f"/hr/leave/applications/{past.id}/cancel", follow_redirects=True).data and bal_of("t") == (15.0, 5.0), "leave already taken cannot be cancelled by the member")
fut = date.today() + timedelta(days=21)
while fut.weekday() != 0: fut += timedelta(days=1)
r = apply(T, start_date=fut.isoformat(), end_date=(fut + timedelta(days=1)).isoformat())
fut_rec = [x for x in recs(employee_id=ids["et"]) if x.status == "Pending"][0]
P.post(f"/hr/leave/applications/{fut_rec.id}/approve")
check(bal_of("t") == (13.0, 7.0), "future leave approved: 2 days off")
r = T.post(f"/hr/leave/applications/{fut_rec.id}/cancel", follow_redirects=True)
check(b"days put back" in r.data and bal_of("t") == (15.0, 5.0) and recs(id=fut_rec.id)[0].status == "Cancelled", "cancelling approved future leave puts the days back")
check("Leave cancelled: Tendai Moyo" in messages_to(ids["par"]), "approvers are told of the cancellation")

# --- sick leave: provision, no balance ---
r = apply(T, leave_type_id=sick, start_date="2026-12-14", end_date="2026-12-15", reason="Flu")
sk = [x for x in recs(employee_id=ids["et"]) if x.leave_type_id == sick][0]
P.post(f"/hr/leave/applications/{sk.id}/approve")
check(recs(id=sk.id)[0].status == "Approved" and bal_of("t") == (15.0, 5.0), "sick leave approved with no balance kept")

# --- a Partner's own application ---
r = apply(P, start_date="2026-12-07", end_date="2026-12-08")
pr = recs(employee_id=ids["epar"])[0]
check(pr.status == "Pending", "a Partner's own application waits for approval")
check("Leave application: Pat Partner" in messages_to(ids["adm"]) and "Leave application: Pat Partner" not in messages_to(ids["par"]), "it is sent to the Admin, not to themselves")
check(P.post(f"/hr/leave/applications/{pr.id}/approve").status_code == 403, "a Partner cannot approve their own application")
b = P.get("/hr/leave").get_data(as_text=True)
check("another approver decides" in b, "the Partner's page says so")
check(P.post("/hr/leave/record", data={"employee_id": ids["epar"], "leave_type_id": sick, "start_date": "2026-12-21", "end_date": "2026-12-21"}, follow_redirects=True).status_code == 200
      and len(recs(employee_id=ids["epar"])) == 1, "a Partner cannot enter their own leave directly")
check(A.post(f"/hr/leave/applications/{pr.id}/approve").status_code in (200, 302) and recs(id=pr.id)[0].status == "Approved", "the Admin approves the Partner's leave")
check(bal_of("par") == (18.0, 2.0), "and it comes off the Partner's balance")
# a Partner can enter leave directly for staff
r = P.post("/hr/leave/record", data={"employee_id": ids["er"], "leave_type_id": sick, "start_date": "2026-12-09", "end_date": "2026-12-09"}, follow_redirects=True)
check(b"recorded for Rudo Chari" in r.data, "a Partner enters leave directly for a staff member")

# --- the Admin's own application is approved at once ---
r = apply(A, start_date="2026-12-10", end_date="2026-12-11")
ar = recs(employee_id=ids["eadm"])[0]
check(ar.status == "Approved" and ar.decided_by_id == ids["adm"] and bal_of("adm") == (18.0, 2.0), "the Admin's own leave is approved on application")
# Admin can decide their own pending (if ever left pending) - none exist; check delete restores
check(A.post(f"/hr/leave/records/{ar.id}/delete").status_code in (200, 302) and bal_of("adm") == (20.0, 0.0), "deleting approved leave puts the days back")
# deleting pending/declined touches no balance
d = recs(employee_id=ids["et"], status="Declined")[0]
A.post(f"/hr/leave/records/{d.id}/delete")
check(bal_of("t") == (15.0, 5.0), "deleting a declined record changes no balance")

# --- migration: existing rows count as Approved ---
with app.app_context():
    from sqlalchemy import text
    cols = [c["name"] for c in db.inspect(db.engine).get_columns("leave_record")]
check({"status", "decided_by_id", "decided_at", "decision_note"} <= set(cols), "leave_record has the approval columns")
with app.app_context():
    db.session.execute(text("ALTER TABLE leave_record RENAME TO leave_record_new"))
    db.session.execute(text("CREATE TABLE leave_record (id INTEGER PRIMARY KEY, employee_id INTEGER NOT NULL, leave_type_id INTEGER NOT NULL, start_date DATE NOT NULL, end_date DATE NOT NULL, days FLOAT NOT NULL, reason VARCHAR(255), recorded_by_id INTEGER, created_at DATETIME)"))
    db.session.execute(text("INSERT INTO leave_record (employee_id, leave_type_id, start_date, end_date, days) VALUES (1, 1, '2026-01-05', '2026-01-06', 2)"))
    db.session.commit()
    from app import _add_missing_columns
    _add_missing_columns()
    st = db.session.execute(text("SELECT status FROM leave_record")).scalar()
check(st == "Approved", "a leave record from before the workflow becomes Approved after the column is added")

print()
print("FAILED: %s" % fails if fails else "ALL PASSED")
sys.exit(1 if fails else 0)
