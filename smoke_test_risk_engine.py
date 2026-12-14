"""Risk assessment engine (risk_engine.py): the app builds the risk register itself from the figures; the AI is optional and only adds what the rules
cannot see. Standalone: python smoke_test_risk_engine.py (no database or API key needed)."""
import os
import risk_engine as R

fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)

KEYS = ("revenue cost_of_sales gross_profit other_income operating_expenses other_expenses finance_costs depreciation profit_before_tax income_tax profit_after_tax "
        "receivables inventories payables cash ppe borrowings total_assets current_assets total_liabilities current_liabilities net_assets other_current_assets dividends").split()
def figs(**kw):
    d = {k: 0.0 for k in KEYS}; d.update(kw); return d
def flag(code, area, severity, text="x"):
    return {"code": code, "area": area, "severity": severity, "text": text}
cur = figs(revenue=1000000, receivables=400000, inventories=150000, ppe=500000, cash=50000, payables=200000, borrowings=300000, income_tax=20000, profit_before_tax=130000, total_assets=1100000)
data = {"cur": cur, "pri": figs(revenue=800000, receivables=200000), "has_prior": True, "materiality": {"overall": 20000, "performance": 15000, "trivial": 1000},
        "flags": [flag("REC_GROWTH", "Revenue & receivables", "attention"), flag("RECEIVABLE_DAYS", "Revenue & receivables", "attention"), flag("LOSS", "Going concern", "high"),
                  flag("ACCOUNT_NAME", "Related parties", "attention")]}

built = R.rules_risks(None, data)
keys = {r["key"] for r in built}
check("standing fraud and compliance risks are always built", {"STD_OVERRIDE", "STD_COMPLIANCE", "AREA_REVENUE"} <= keys)
check("a risk is built for each balance that exists", {"AREA_RECEIVABLES", "AREA_INVENTORIES", "AREA_PPE", "AREA_CASH", "AREA_PAYABLES", "AREA_BORROWINGS", "AREA_TAX"} <= keys)
check("none for a balance that does not exist (no dividends)", "AREA_EQUITY" not in keys)
check("flags create going concern and related-party risks", {"FLAG_GOING_CONCERN", "FLAG_RELATED"} <= keys)
rec = next(r for r in built if r["key"] == "AREA_RECEIVABLES")
check("flags in the area raise likelihood (2 + 1 + 1 = 4)", rec["likelihood"] == 4)
check("impact: 400,000 against materiality 20,000 is the top band", rec["impact"] == 5 and "times overall materiality" in rec["rationale"])
check("every risk has a response, evidence and a scoring note", all(r["response"] and r["evidence"] and r["rationale"] for r in built))
check("scores stay within 1-5", all(1 <= r["likelihood"] <= 5 and 1 <= r["impact"] <= 5 for r in built))
check("without materiality impact uses the share of revenue / assets", "materiality is not set yet" in R._impact_for(50000, dict(data, materiality=None))[1])
check("rating bands: 15 High, 8 Medium, else Low", (R.rating_for(15), R.rating_for(8), R.rating_for(7)) == ("High", "Medium", "Low"))
check("the AI tool adds extra risks only (max 6) and has a data-gaps list", R.RISK_TOOL["input_schema"]["properties"]["risks"]["maxItems"] == 6 and "data_gaps" in R.RISK_TOOL["input_schema"]["properties"])
check("the AI is told to add only what the rules miss", "ONLY additional risks" in R.SYSTEM_PROMPT)
check("no API key: reported, nothing sent", (os.environ.pop("ANTHROPIC_API_KEY", None) or True) and R.propose_risks(None, data)[1] == "not_configured")
print("ALL PASSED" if not fails else "FAILED: %s" % fails)
raise SystemExit(1 if fails else 0)
