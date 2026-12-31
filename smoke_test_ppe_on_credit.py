"""Property, plant and equipment acquired on credit is kept out of the cash flow statement without a journal (Finalisation tab), this year and in the
comparative. Invented figures: a first year ended 31 December 2025 and the eleven months ended 30 November 2026."""
import os, sys, tempfile
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="nl_")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from datetime import date as D
from docx import Document as Dx
from app import create_app
from extensions import db
from models import *
import financials as fin, workpapers as wp, cf_prior, client_notes, engagements as eng, roll_forward
app = create_app(); app.config["WTF_CSRF_ENABLED"] = False
fails = []
def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond: fails.append(msg)

# name, category, 2025 (debit +), 2026 (debit +)
ROWS = [("Bank", "cash", 20000, 200000), ("Construction in progress", "ppe", 5000000, 19000000), ("Input VAT", "trade_receivables", 0, 3000000),
        ("Advances to suppliers", "other_current_assets", 0, 25000), ("Accounts payable", "trade_payables", -4850000, -18250000), ("Other payables", "trade_payables", 0, -1400000),
        ("Advances from customers", "other_current_liabilities", -175000, -2640000)]
Y25 = ROWS + [("Administrative expenses", "admin_expenses", 2000, 0), ("Bank charges", "finance_costs", 3000, 0)]
with app.app_context():
    aid = User.query.filter_by(role="admin").first().id
    cl = Client(name="Test Plant Co", created_by_id=aid, reporting_currency="USD"); db.session.add(cl); db.session.commit()
    ids = []
    def make(title, start, end, first, lines):
        e = Engagement(client_id=cl.id, title=title, type="Audit", partner_id=aid, manager_id=aid, period_start=start, period_end=end, status="Planning", reporting_framework="full_ifrs", acceptance_required=False, prior_year_first_year=first)
        db.session.add(e); db.session.commit(); ids.append(e.id)
        tb = TrialBalance(engagement_id=e.id); db.session.add(tb); db.session.commit()
        for i, (nm, cat, cur, pri) in enumerate(lines):
            db.session.add(TrialBalanceLine(trial_balance_id=tb.id, account_code=str(i), account_name=nm, fs_category=cat, current_debit=max(cur, 0), current_credit=max(-cur, 0), prior_debit=max(pri, 0), prior_credit=max(-pri, 0)))
        db.session.commit()
    make("2025", D(2025, 1, 1), D(2025, 12, 31), False, [(n, c, a, 0) for n, c, a, b in Y25])
    make("2026", D(2026, 1, 1), D(2026, 11, 30), True, [(n, c, b, a) for n, c, a, b in ROWS] + [("Retained earnings", "retained_earnings_opening", 5000, 0), ("Administrative expenses", "admin_expenses", 56000, 2000), ("Bank charges", "finance_costs", 4000, 3000)])
c = app.test_client()
with c.session_transaction() as s:
    s["_user_id"] = str(aid); s["_fresh"] = True

def cf(eid, method="indirect"):
    tb = TrialBalance.query.filter_by(engagement_id=eid).first(); e = db.session.get(Engagement, eid)
    st = fin.build_all_statements(list(tb.lines), [], whole_numbers=True, cash_flow_method=method, ppe_credit=eng._ppe_on_credit(eid))
    client_notes.attach_client_notes(st, e); cf_prior.attach_prior_cash_flow(st, e)
    return st
def three(x): return [round(x[k]) for k in ("net_operating", "net_investing", "net_movement")]
near = lambda a, b: all(abs(x - y) <= 1 for x, y in zip(a, b))
with app.app_context():
    check(near(three(cf(ids[0])["cf"]), [5020000, -5000000, 20000]) and near(three(cf(ids[1])["cf"]), [14180000, -14000000, 180000]), "nothing entered: both statements are as issued")

url = lambda i: f"/engagements/{ids[i]}/financial-statements/ppe-on-credit"
for bad in ("-5", "nan", "abc"):
    c.post(url(0), data={"ppe_credit_current": bad})
with app.app_context():
    fs = FinancialStatements.query.filter_by(engagement_id=ids[0]).first()
    check(fs is None or not fs.ppe_credit_current, "a negative amount or text is refused")
check(app.test_client().post(url(0), data={"ppe_credit_current": "1"}).status_code in (302, 401), "sign-in is needed")
c.post(url(0), data={"ppe_credit_current": "4,850,000.00", "ppe_credit_paid": ""})
c.post(url(1), data={"ppe_credit_current": "13,800,000.00", "ppe_credit_paid": "400,000.00", "ppe_credit_prior": "4,850,000.00"})
with app.app_context():
    a, b = cf(ids[0]), cf(ids[1]); d = cf(ids[1], "direct")
    check(near(three(a["cf"]), [170000, -150000, 20000]), f"2025: {three(a['cf'])}")
    check(near(three(b["cf"]), [780000, -600000, 180000]), f"2026: {three(b['cf'])}")
    check(near([b["cf"]["prior"][k] for k in ("net_operating", "net_investing", "net_movement")], [170000, -150000, 20000]), "2025 comparative in the 2026 statements is corrected too")
    check(three(d["cf"]) == three(b["cf"]), "the direct method agrees")
    check(abs(a["cf"]["variance"]) <= 1 and abs(b["cf"]["variance"]) <= 1 and abs(b["cf"]["prior"]["variance"]) <= 1, "closing cash still agrees to the trial balance")
    check(TBAdjustment.query.count() == 0 if "TBAdjustment" in globals() else all(not t.adjustments for t in TrialBalance.query.all()), "no journal was posted")
    check(b["sfp"]["total_assets"]["current"] == 22225000 or abs(b["sfp"]["total_assets"]["current"] - 22225000) <= 1, "the statement of financial position is unchanged")
    fs = FinancialStatements.query.filter_by(engagement_id=ids[1]).first()
    t = "\n".join(p.text for p in Dx(wp.build_financial_statements_docx(db.session.get(Engagement, ids[1]), b, fs)).paragraphs)
    want = "Property, plant and equipment of USD 13,800,000 (prior year: USD 4,850,000) was acquired through amounts payable."
    check(want in t and "Payments of USD 400,000 made against these balances" in t, "the Word pack carries the disclosure")
    lines, opening, ok = roll_forward.source_cash_flow(db.session.get(Engagement, ids[0]))
    check(ok and any(abs(x[2] + 150000) < 0.02 for x in lines), "rolling 2025 forward carries the corrected investing figure")
page = c.get(f"/engagements/{ids[1]}?tab=finalisation").get_data(as_text=True)
check(want in page and 'value="400000.00"' in page, "the Finalisation tab shows the disclosure and the amounts entered")
print("\n%d failure(s)" % len(fails)); sys.exit(1 if fails else 0)
