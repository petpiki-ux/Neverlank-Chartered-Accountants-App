import sys
sys.path.insert(0, ".")
from types import SimpleNamespace as NS
import financials as F
from client_notes import _loan_lines, _drop_nil_rows

def L(code, name, cat, cd=0, cc=0, pd=0, pc=0):
    return NS(account_code=code, account_name=name, fs_category=cat, current_debit=cd, current_credit=cc, prior_debit=pd, prior_credit=pc, note_description=None)

lines = [
    L("1", "Bank A", "cash", cd=1000.0, pd=500.0),
    L("2", "Bank B (dormant)", "cash"),                 # nil both years
    L("3", "Petty cash", "cash", cd=0.3, pd=0.2),      # rounds to nothing in whole numbers
    L("4", "Share capital", "share_capital", cc=100.0, pc=100.0),
    L("5", "Retained earnings", "retained_earnings", cc=900.0, pc=400.0),
]
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)
st = F.build_all_statements(lines, whole_numbers=True)
cash = [n for n in st["notes"] if "cash" in n["title"].lower()][0]
names = [r["account_name"] for r in cash["accounts"]]
check(names == ["Bank A"], f"whole numbers: only the account with a balance is listed ({names})")
st2 = F.build_all_statements(lines, whole_numbers=False)
cash2 = [n for n in st2["notes"] if "cash" in n["title"].lower()][0]
names2 = [r["account_name"] for r in cash2["accounts"]]
check(names2 == ["Bank A", "Petty cash"], f"cents mode: nil account dropped, small balance kept ({names2})")

# loan note layout: nil rows dropped
lines_l = _loan_lines([{"account_name": "Director loan", "current": 0.0, "prior": 0.0}], {"director loan": 0.0})
labels = [l["label"] for l in lines_l]
check("Opening Balance" not in labels and "Shareholder Funding" not in labels, f"nil opening and funding rows dropped ({labels})")
lines_l = _loan_lines([{"account_name": "Director loan", "current": 500.0, "prior": 300.0}], {"director loan": 200.0})
labels = [l["label"] for l in lines_l]
check("Opening Balance" in labels and "Shareholder Funding" in labels, "rows with figures kept")
lines_l = _loan_lines([{"account_name": "Director loan", "current": 500.0, "prior": 500.0}], {"director loan": 500.0})
l2 = {l["label"]: (l["cur"], l["pri"]) for l in lines_l if l["style"] == "row"}
check("Shareholder Funding" not in l2 and "Opening Balance" in l2, f"nil funding dropped, opening kept ({l2})")
print("FAILED" if fails else "ALL PASSED", fails)
