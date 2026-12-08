"""The revaluation note's "Movement in the revaluation reserve" takes in the journals posted to the reserve account."""
import os, sys, tempfile
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="nl_")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from types import SimpleNamespace as NS
import financials as fin
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)
def adj(ref, lines, applies_to="current"):
    return NS(reference=ref, description="", applies_to=applies_to, carry_to_current=True,
              lines=[NS(account_name=n, fs_category=c, debit=d, credit=cr) for n, c, d, cr in lines])
rvn = {"paragraphs": [], "classes": [], "totals": {}, "reserve": {"opening": 100.0, "surplus": 1456348.4, "deferred_tax": -375000.2, "closing": 0.0}}
f = fin.reserve_movement_with_adjustments

r = f(rvn, [])["reserve"]
check(abs(r["closing"] - (100 + 1456348.4 - 375000.2)) < 0.01 and r["other"] == [], "with no other journal the table is as before")
check(rvn["reserve"]["closing"] == 0.0, "the stored note is not changed")

reval = adj("REVAL", [("PPE - cost (revaluation)", "ppe", 1456348.4, 0), ("Revaluation surplus on property, plant and equipment (OCI)", "oci_items", 0, 1456348.4)])
transfer = adj("AJ5", [("Revaluation Reserve", "other_reserves", 50000, 0), ("Retained earnings", "retained_earnings", 0, 50000)])
r = f(rvn, [reval, transfer])["reserve"]
check(len(r["other"]) == 1 and r["other"][0]["label"] == "AJ5 - Revaluation Reserve" and r["other"][0]["amount"] == -50000, "a journal debiting the reserve is a movement of -50,000 (REVAL not counted twice)")
check(abs(r["closing"] - (100 + 1456348.4 - 375000.2 - 50000)) < 0.01, "closing = opening + surplus - deferred tax + the journal")

named = adj("AJ6", [("Revaluation reserve - correction", "oci_items", 0, 2000), ("Bank", "cash_and_equivalents", 2000, 0)])
check(f(rvn, [named])["reserve"]["other"][0]["amount"] == 2000, "a journal on an account named as the revaluation reserve counts whatever category it was mapped to")

dt = adj("DT-CUR", [("Deferred tax on revaluation surplus (OCI)", "oci_items", 375000.2, 0), ("Deferred tax liability", "deferred_tax_liability", 0, 375000.2)])
check(f(rvn, [dt])["reserve"]["other"] == [], "deferred tax lines are not counted again")

prior = adj("PY1", [("Revaluation Reserve", "other_reserves", 0, 700)], applies_to="prior")
r = f(rvn, [prior])["reserve"]
check(r["opening"] == 800.0 and r["other"] == [] and abs(r["closing"] - (800 + 1456348.4 - 375000.2)) < 0.01, "a prior-year journal restates the opening balance, not the year's movement")

two = [adj("AJ7", [("Revaluation Reserve", "other_reserves", 10, 0), ("Retained earnings", "retained_earnings", 0, 10)]),
       adj("AJ7", [("Revaluation Reserve", "other_reserves", 5, 0), ("Retained earnings", "retained_earnings", 0, 5)])]
check(f(rvn, two)["reserve"]["other"][0]["amount"] == -15, "the same journal reference and account are added together")

w = f(rvn, [transfer], whole_numbers=True)["reserve"]
check(w["opening"] == 100 and w["surplus"] == 1456348 and w["deferred_tax"] == -375000 and w["other"][0]["amount"] == -50000 and w["closing"] == 100 + 1456348 - 375000 - 50000,
      "in the whole-number statements every line is rounded and the closing balance is the sum of the printed lines")

# the table is tied to the reserve the trial balance holds (Oakbrook: 913,537 held at the start of the year, not listed against any asset)
tot = {"other_reserves": {"prior": 913537.0, "current": 913537.0 + 1456348.4 - 375000.2 - 141666.67 + 2797.22}}
loanj = adj("AJ3", [("Revaluation Reserve", "other_reserves", 141666.67, 0), ("Nedbank Loan", "short_term_borrowings", 0, 141666.67)])
fin_j = adj("AJ4", [("Finance costs", "finance_costs", 2797.22, 0), ("Revaluation Reserve", "other_reserves", 0, 2797.22)])
r = f(rvn, [reval, loanj, fin_j], totals=tot)["reserve"]
check(r["opening"] == 913537.0 and [round(o["amount"], 2) for o in r["other"]] == [-141666.67, 2797.22] and abs(r["closing"] - tot["other_reserves"]["current"]) < 0.01,
      "opening is the trial balance's reserve, both Oakbrook journals are listed, and the closing balance equals Other reserves on the balance sheet")
tot2 = {"other_reserves": {"prior": 100.0, "current": 100.0 + 1456348.4 - 375000.2 + 777.0}}
r = f(rvn, [reval], totals=tot2)["reserve"]
check(len(r["other"]) == 1 and r["other"][0]["label"].startswith("Other movement") and abs(r["other"][0]["amount"] - 777.0) < 0.01 and abs(r["closing"] - tot2["other_reserves"]["current"]) < 0.01,
      "a movement the valuation and journals do not explain (in the trial balance itself) is shown, so the table still agrees to the balance sheet")
w = f(rvn, [reval], whole_numbers=True, totals={"other_reserves": {"prior": 100.0, "current": 100.0 + 1456348.0 - 375000.0 + 1.0}})["reserve"]
check(w["other"] == [], "a rounding difference of a unit or two is not shown as a movement")

print("\nFAILED: %d" % len(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
