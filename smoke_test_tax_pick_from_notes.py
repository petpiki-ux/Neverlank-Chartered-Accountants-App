"""Income Tax Computation picks add-backs, deductions and the tax charge from the Notes: standalone checks."""
import os, sys
from types import SimpleNamespace as N
sys.path.insert(0, os.environ.get("REPO", "."))
from financials import build_all_statements, pick_tax_items_from_notes
fails = 0
def check(name, ok):
    global fails
    print(("PASS " if ok else "FAIL ") + name)
    fails += 0 if ok else 1
def L(cat, name, cd=0, cc=0, pd=0, pc=0):
    return N(fs_category=cat, current_debit=cd, current_credit=cc, prior_debit=pd, prior_credit=pc, account_name=name, account_code="", note_description="")

lines = [
    L("cash", "Bank", 900000), L("share_capital", "Share capital", 0, 1000),
    L("retained_earnings", "Retained earnings", 0, 100000),
    L("revenue", "Sales", 0, 800000),
    L("admin_expenses", "Salaries", 300000), L("admin_expenses", "Fines and penalties", 2500), L("admin_expenses", "Entertainment", 4000),
    L("admin_expenses", "Provision for bad debts", 6000), L("admin_expenses", "Donations", 1000), L("admin_expenses", "IMTT charges", 3500), L("admin_expenses", "Bank charges", 800),
    L("depreciation_amortisation", "Depreciation", 50000),
    L("other_expenses", "Loss on disposal of vehicle", 3000),
    L("other_expenses", "Unrealised exchange loss", 1200),
    L("other_income", "Profit on disposal of equipment", 0, 7000), L("other_income", "Dividends received", 0, 2000),
    L("other_income", "Sundry income", 0, 500),
    L("income_tax_expense", "Current tax", 30000), L("income_tax_expense", "Deferred tax", 5000),
]
# balance the trial balance with a plug on trade payables
dr = sum(l.current_debit for l in lines); cr = sum(l.current_credit for l in lines)
lines.append(L("trade_payables", "Trade payables", 0, dr - cr + 0.0) if dr > cr else L("trade_payables", "Trade payables", cr - dr, 0))
st = build_all_statements(lines, whole_numbers=True)
notes = st["notes"]
check("notes carry their category codes", all("codes" in n for n in notes))
pick = pick_tax_items_from_notes(notes)
by = {l["account"]: l for l in pick["lines"]}
for acct, typ, amt in [("Depreciation", "addback", 50000), ("Fines and penalties", "addback", 2500), ("Entertainment", "addback", 4000),
                       ("Provision for bad debts", "addback", 6000), ("Donations", "addback", 1000), ("IMTT charges", "addback", 3500), ("Loss on disposal of vehicle", "addback", 3000),
                       ("Unrealised exchange loss", "addback", 1200), ("Profit on disposal of equipment", "deduction", 7000),
                       ("Dividends received", "deduction", 2000)]:
    check(f"{acct}: {typ} {amt}", acct in by and by[acct]["item_type"] == typ and abs(by[acct]["amount"] - amt) < 1)
check("salaries, bank charges and sundry income are not picked", "Salaries" not in by and "Sundry income" not in by and "Bank charges" not in by)
check("IMTT is its own line naming the note", "IMTT" in by["IMTT charges"]["description"] and "Note" in by["IMTT charges"]["description"])
check("each line names its note", all(f"Note {l['note']}" in l["description"] for l in pick["lines"]))
tn = pick["tax_note"]
check("tax note: current 30,000 and deferred 5,000", tn and abs(tn["current_tax"] - 30000) < 1 and abs(tn["deferred_tax"] - 5000) < 1 and abs(tn["total"] - 35000) < 1)

# another schedule has posted the item already: not proposed twice
pick2 = pick_tax_items_from_notes(notes, skip_groups={"dep": "capital allowances schedule", "s16": "section 16(1) schedule", "cap": "capital allowances schedule"})
by2 = {l["account"] for l in pick2["lines"]}
check("skipped when posted elsewhere", not ({"Depreciation", "Fines and penalties", "Entertainment", "Donations", "Loss on disposal of vehicle", "Profit on disposal of equipment"} & by2))
check("the skips are reported with a reason", len(pick2["skipped"]) == 6 and all(s["reason"] for s in pick2["skipped"]))
check("items nobody else owns still picked", {"Provision for bad debts", "Unrealised exchange loss", "Dividends received"} <= by2)

# a reversal (credit balance on an expense line) goes to the other side
lines2 = [L("admin_expenses", "Provision for bad debts", 0, 900), L("admin_expenses", "Salaries", 10000), L("cash", "Bank", 0, 0), L("revenue", "Sales", 0, 9100)]
st2 = build_all_statements(lines2, whole_numbers=True)
p3 = pick_tax_items_from_notes(st2["notes"])
check("provision reversal becomes a deduction", any(l["account"] == "Provision for bad debts" and l["item_type"] == "deduction" and abs(l["amount"] - 900) < 1 for l in p3["lines"]))
check("no notes -> nothing", pick_tax_items_from_notes([]) == {"lines": [], "skipped": [], "tax_note": None, "ppe": None})
print("ALL PASSED" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
