"""Planned procedures (procedure_plan.py): the library, matching to risks, sample sizes and the plan's own checks - all built by the app, no AI.
Standalone: python smoke_test_procedure_plan.py (no database or API key needed)."""
import procedure_plan as P

fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)

class Risk:
    def __init__(self, key, area, assertions=(), score=9, rtype="ordinary"):
        self.key, self.area, self.assertion_list, self.score, self.risk_type = key, area, list(assertions), score, rtype
    @property
    def rating(self): return "High" if self.score >= 15 else ("Medium" if self.score >= 8 else "Low")
    @property
    def is_significant(self): return self.risk_type in ("significant", "fraud") or self.score >= 15

KEYS = ("revenue total_assets receivables").split()
def data(pm=15000):
    cur = {k: 0.0 for k in ("revenue", "total_assets", "receivables", "inventories", "ppe", "payables", "cash", "borrowings", "other_expenses")}
    cur.update(revenue=1000000, total_assets=1100000, receivables=400000)
    return {"cur": cur, "materiality": {"overall": 20000, "performance": pm, "trivial": 1000} if pm else None}

keys = {e[0] for e in P.LIB}
check("library keys are unique", len(keys) == len(P.LIB))
check("every kind used is a known kind", {e[4] for e in P.LIB} <= set(P.KINDS) and P.SIGNIFICANT_PROC[1] in P.KINDS)
check("direct-evidence kinds exclude analytics and inquiry", "Analytical procedure" not in P.EVIDENCE_KINDS and "Inquiry" not in P.EVIDENCE_KINDS and "Test of details" in P.EVIDENCE_KINDS)
rec = {e[0] for e in P.matching_entries(Risk("AREA_RECEIVABLES", "Revenue & receivables", ["Existence"]))}
check("a rule-built receivables risk gets only the receivables procedures", rec == {"REC_01", "REC_02", "REC_03"})
rev = {e[0] for e in P.matching_entries(Risk("AREA_REVENUE", "Revenue & receivables", ["Occurrence"]))}
check("a rule-built revenue risk gets the revenue procedures", {"REV_01", "REV_05"} <= rev and not rev & {"REC_01"})
man = {e[0] for e in P.matching_entries(Risk(None, "Payroll & employee costs", ["Occurrence"]))}
check("a manual risk gets the area's procedures that cover its assertion", man == {"PAYR_01"})
check("a manual risk with no assertions gets only assertion-free entries (here none)", P.matching_entries(Risk(None, "Payroll & employee costs", [])) == [])
n, basis = P.sample_for("mus", "receivables", Risk("x", "a", [], score=20), data())
check("monetary-unit sample: 400,000 x 3.0 / 15,000 = 80", n == 80 and "tolerable misstatement" in basis)
n2, _ = P.sample_for("mus", "receivables", Risk("x", "a", [], score=9), data())
check("lower risk, lower factor: 400,000 x 2.3 / 15,000 = 62", n2 == 62)
check("a significant risk uses the top factor whatever its score", P.sample_for("mus", "receivables", Risk("x", "a", [], score=9, rtype="fraud"), data())[0] == 80)
check("capped and floored", P.sample_for("mus", "receivables", Risk("x", "a", [], score=20), data(pm=100))[0] == P.MAX_SAMPLE)
check("below tolerable misstatement: no sample", P.sample_for("mus", "receivables", Risk("x", "a", [], score=20), data(pm=900000))[0] is None)
check("no materiality: stated fallback", "materiality not set" in P.sample_for("mus", "receivables", Risk("x", "a", [], score=20), data(pm=None))[1])
check("fixed and 'all' samples", P.sample_for("cutoff", None, None, None)[0] == P.CUTOFF_SAMPLE and P.sample_for(("all", "all bank accounts"), None, None, None) == (None, "All bank accounts."))
print("ALL PASSED" if not fails else "FAILED: %s" % fails)
raise SystemExit(1 if fails else 0)
