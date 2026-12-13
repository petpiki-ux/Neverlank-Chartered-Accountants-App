"""Cash flow variance finder: standalone checks."""
import os, sys
from types import SimpleNamespace as N
sys.path.insert(0, os.environ.get("REPO", "."))
from financials import build_all_statements, diagnose_cash_flow_variance
fails = 0
def check(name, ok):
    global fails
    print(("PASS " if ok else "FAIL ") + name)
    fails += 0 if ok else 1
def L(cat, cd=0, cc=0, pd=0, pc=0, name=None):
    return N(fs_category=cat, current_debit=cd, current_credit=cc, prior_debit=pd, prior_credit=pc, account_name=name or cat, account_code="1")

# Balanced base: last year cash 1000 / capital 400 / RE 600. This year: profit 100, cash 1100.
def base(re_cur_open=600):
    return [L("cash", 1100, 0, 1000, 0), L("share_capital", 0, 400, 0, 400), L("retained_earnings", 0, re_cur_open, 0, 600),
            L("revenue", 0, 100 + (1100 - 1000 - 100) , 0, 0)]
lines = [L("cash", 1100, 0, 1000, 0), L("share_capital", 0, 400, 0, 400), L("retained_earnings", 0, 600, 0, 600), L("revenue", 0, 100, 0, 0)]
st = build_all_statements(lines)
check("clean TB: no diagnosis", st["cf"]["variance"] == 0 or st["cf_diagnosis"] is None)

# Opening retained earnings 1,559 higher than last year's closing (cash side balanced by a debit in other assets, so the TB balances)
lines = [L("cash", 1100, 0, 1000, 0), L("other_current_assets", 1559, 0, 0, 0), L("share_capital", 0, 400, 0, 400),
         L("retained_earnings", 0, 2159, 0, 600), L("revenue", 0, 100, 0, 0)]
st = build_all_statements(lines)
d = st["cf_diagnosis"]
print(st["cf"]["variance"], d and [f["title"] for f in d["findings"]])
check("variance exists", abs(st["cf"]["variance"]) > 0.5)
check("diagnosis present", d is not None and d["findings"])
check("RE gap is the first finding and matches exactly", d and d["findings"][0]["match"] and "Retained earnings" in d["findings"][0]["title"])
check("fully explained", d and d["explained_by_retained_earnings"])

# Unbalanced current TB by 250
lines = [L("cash", 1100, 0, 1000, 0), L("share_capital", 0, 400, 0, 400), L("retained_earnings", 0, 600, 0, 600), L("revenue", 0, 100, 0, 0),
         L("admin_expenses", 250, 0, 0, 0)]
st = build_all_statements(lines)
d = st["cf_diagnosis"]
print(st["cf"]["variance"], d and [(f["title"], f["amount"], f["match"]) for f in d["findings"]])
check("unbalanced TB reported", d and any("does not balance" in f["title"] for f in d["findings"]))

# Unmapped line with a balance (diagnose directly: an excluded line itself moves no cash)
lines = [L("cash", 1100, 0, 1000, 0), L("excluded", 0, 80, 0, 0, name="Suspense")]
d = diagnose_cash_flow_variance(lines, [], {}, {}, {"variance": 80.0})
print([(f["title"], f["amount"], f["match"]) for f in d["findings"]])
check("unmapped line reported and matches", any("not mapped" in f["title"] and f["match"] for f in d["findings"]))

# Unbalanced journal
adj = N(reference="AJE 1", applies_to="current", carry_to_current=True, lines=[N(account_name="Cash", fs_category="cash", debit=75, credit=0)],
        is_balanced=False, total_debit=75, total_credit=0)
d2 = diagnose_cash_flow_variance([], [adj], {}, {}, {"variance": 75.0})
check("unbalanced journal reported with exact match", d2 and d2["findings"][0]["match"] and "does not balance" in d2["findings"][0]["title"])
check("no variance -> None", diagnose_cash_flow_variance([], [], {}, {}, {"variance": 0.0}) is None)
check("whole-number tolerance", diagnose_cash_flow_variance([], [], {}, {}, {"variance": 0.8}, whole_numbers=True) is None)
print("ALL PASSED" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
