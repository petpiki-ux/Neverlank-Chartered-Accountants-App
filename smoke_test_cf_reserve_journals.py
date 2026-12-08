"""Journals posted to the revaluation reserve account (Oakbrook FY2025): Dr Revaluation Reserve / Cr Nedbank loan 141,666.67 and Dr Finance costs /
Cr Revaluation Reserve 2,797.22. Neither is cash on its own, but the cash flow treats the loan as cash received and the finance cost as paid, so closing cash
was 138,869 out. The Cash Flow Statement now shows the movement in the reserve, so it ties."""
import os, sys, tempfile
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="nl_")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from types import SimpleNamespace as N
import financials as F
fails = []
def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond: fails.append(msg)
def near(a, b, tol=0.6): return abs(a - b) <= tol
def L(cat, cd=0, cc=0, pd=0, pc=0, name=""): return N(fs_category=cat, current_debit=cd, current_credit=cc, prior_debit=pd, prior_credit=pc, account_name=name, account_code="", note_description=None)
def AL(cat, d=0, c=0, name=""): return N(fs_category=cat, debit=d, credit=c, account_name=name, account_code="")
def ADJ(lines, source="", applies="current"): return N(lines=lines, source_key=source, reference=source or "AJ", applies_to=applies, carry_to_current=True, is_balanced=True, description="j")

# A small company. Prior year: bank 148,801, PPE 900,000, share capital 61, reserve 913,537, retained earnings 135,203. This year it spent 137,434 in cash
# on expenses and nothing else moved, so bank fell to 11,367.
TB = [L("ppe", 900000, 0, 900000, 0, "PPE"), L("cash", 11367, 0, 148801, 0, "Bank"), L("share_capital", 0, 61, 0, 61, "Share capital"),
      L("other_reserves", 0, 913537, 0, 913537, "Revaluation reserve"), L("retained_earnings", 0, 135203, 0, 135203, "Retained earnings - opening"),
      L("admin_expenses", 137434, 0, 0, 0, "Expenses")]

loan = ADJ([AL("other_reserves", d=141666.67, name="Revaluation Reserve"), AL("short_term_borrowings", c=141666.67, name="Nedbank Loan")])
fin_ = ADJ([AL("finance_costs", d=2797.22, name="Finance costs"), AL("other_reserves", c=2797.22, name="Revaluation Reserve")])

def run(adjs, method="indirect", whole=False):
    st = F.build_all_statements(TB, adjs, reporting_framework="full_ifrs", cash_flow_method=method, whole_numbers=whole)
    return st["cf"], st
cf0, _ = run([])
check(near(cf0["variance"], 0), "no journals: the cash flow ties (variance %.2f)" % cf0["variance"])
for whole in (False, True):
    for m in ("indirect", "direct"):
        cf, st = run([loan, fin_], m, whole)
        row = [r for r in cf["financing_rows"] if "reserve" in r["label"].lower()]
        check(len(row) == 1 and near(row[0]["current"], -141666.67 + 2797.22, 1.1), f"{m}{' (whole numbers)' if whole else ''}: a financing line 'Movement in reserves' of {-141666.67 + 2797.22:,.2f} is shown (got {row[0]['current'] if row else None})")
        check(near(cf["variance"], 0, 1.1), f"{m}{' (whole numbers)' if whole else ''}: closing cash agrees to the trial balance (variance {cf['variance']:.2f})")
cf, _ = run([loan])
check(near(cf["variance"], 0) and any(near(r["current"], -141666.67) for r in cf["financing_rows"]), "the loan taken against the reserve alone also ties")

# a transfer between the reserve and retained earnings is not a cash flow
tr = ADJ([AL("other_reserves", d=50000, name="Revaluation Reserve"), AL("retained_earnings", c=50000, name="Retained earnings")])
cf, _ = run([tr])
check(not any("reserve" in r["label"].lower() for r in cf["financing_rows"]) and near(cf["variance"], 0), "a transfer from the reserve to retained earnings adds no cash flow line")
check(F.reserve_journal_not_cash([tr]) == -50000, "the transfer is excluded from the reserve line")
# a valuation journal's own reserve line is not counted twice
val = ADJ([AL("ppe", d=40000, name="PPE"), AL("other_reserves", c=40000, name="Revaluation Reserve")])
cf, _ = run([val])
check(not any("reserve" in r["label"].lower() for r in cf["financing_rows"]) and near(cf["variance"], 0), "a valuation journal (asset against the reserve) is non-cash and adds no reserve line")
# prior-year journals are not this year's movement
check(F.reserve_journal_not_cash([ADJ(loan.lines, applies="prior")]) == 0, "a prior-year journal is ignored")
print("\nALL PASSED" if not fails else "\nFAILED: %d" % len(fails)); sys.exit(1 if fails else 0)
