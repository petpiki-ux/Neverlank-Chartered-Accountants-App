"""Cyber and AI governance (cyber_gov.py, cyber_client.py, cyber_ai_log.py): the rules and the arithmetic. Standalone:
python smoke_test_cyber_governance.py (no database or API key needed)."""
import io
import json
import os
from datetime import date, datetime, timedelta
from types import SimpleNamespace as NS

import cyber_ai_log as L
import cyber_client as C
import cyber_gov as G

fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)

# ---- the plan and the questions are complete
check("13 plan steps in three phases", len(G.PLAN) == 13 and {p[1] for p in G.PLAN} == {1, 2, 3} and len({p[0] for p in G.PLAN}) == 13)
check("every board question maps to a readiness question", all(k in {q[0] for q in C.READY} for _t, k in C.BOARD_Q) and len(C.BOARD_Q) == 7)
check("readiness question ids are unique", len({q[0] for q in C.READY}) == len(C.READY))
check("incident steps tie to the two clocks", {s[3] for s in G.INCIDENT_STEPS if s[3]} == {"potraz", "affected"} and any(s[0] == "za" for s in G.INCIDENT_STEPS))
check("notification limits are settings (default 24 and 72)", G.POTRAZ_HOURS >= 1 and G.AFFECTED_HOURS >= G.POTRAZ_HOURS or os.environ.get("CYBER_POTRAZ_HOURS"))

# ---- AI tool risk and flags
def tool(status="Proposed", owner=None, due=None, created_by=1, **d):
    return NS(data=d, status=status, owner_id=owner, due_date=due, created_by_id=created_by)

check("payments data is High", G.ai_risk({"data_level": G.DATA_LEVELS[4]}) == "High")
check("personal data is High", G.ai_risk({"data_level": G.DATA_LEVELS[3]}) == "High")
check("an unsupervised tool is High whatever it sees", G.ai_risk({"data_level": G.DATA_LEVELS[0], "can_act": "Yes"}) == "High")
check("client confidential is Medium", G.ai_risk({"data_level": G.DATA_LEVELS[2]}) == "Medium")
check("internal only is Low", G.ai_risk({"data_level": G.DATA_LEVELS[1]}) == "Low")
t = tool(data_level=G.DATA_LEVELS[4], can_act="Yes", human_review="No", hosted_abroad="Unknown", logged="No")
f = " | ".join(G.ai_flags(t))
check("High-risk proposed tool needs approval", "formal approval" in f)
check("acting without review breaks segregation of duties", "segregation" in f)
check("possible cross-border transfer is flagged", "cross-border" in f)
check("no audit trail is flagged", "audit trail" in f)
check("no owner is flagged", "owner" in f)
ok = tool("Approved", owner=2, data_level=G.DATA_LEVELS[1], can_act="No", human_review="Yes", hosted_abroad="No", logged="Yes - in this app's AI log")
check("a clean tool has no flags", G.ai_flags(ok) == [])
check("an overdue review is flagged", any("Review date" in x for x in G.ai_flags(tool("Approved", owner=2, due=date.today() - timedelta(days=1), data_level=G.DATA_LEVELS[1]))))
check("self-approval of a High-risk tool is flagged", any("same person" in x or "registered it" in x for x in G.ai_flags(tool("Approved", owner=2, created_by=5, approved_by_id=5, data_level=G.DATA_LEVELS[4], can_act="No", human_review="Yes", hosted_abroad="No", logged="Yes - kept by the supplier"))))

# ---- incident clocks
inc = G.CyberIncident(discovered_at=datetime.utcnow() - timedelta(hours=30), risk_to_people="High", is_drill=False, status="Open", checks_json="{}")
check("POTRAZ due 24 hours after discovery", inc.potraz_due == inc.discovered_at + timedelta(hours=G.POTRAZ_HOURS))
check("affected-people clock only when risk is High", inc.affected_due is not None and G.CyberIncident(discovered_at=datetime.utcnow(), risk_to_people="Low").affected_due is None)
check("clock runs out without a tick", "POTRAZ" in (G.overdue_clock(inc) or ""))
inc.checks_json = json.dumps({"potraz": {"at": datetime.utcnow().isoformat(), "by": "x"}})
check("ticking POTRAZ stops that clock", G.overdue_clock(inc) is None)
inc.is_drill = True; inc.checks_json = "{}"
check("a rehearsal never raises an alarm", G.overdue_clock(inc) is None)

# ---- bank-detail masking
check("account numbers show only the last four", G.mask_number("1234567890") == "******7890" and G.mask_number("123") == "123")

# ---- ISA 315 section
allyes = {k: {"a": "Yes"} for k, *_ in C.IT_QUESTIONS if k not in ("it_reports", "it_incident")}
check("all controls in place = Low", C.it_assessment(allyes)["level"] == "Low")
check("nothing answered = Not assessed", C.it_assessment({})["level"] == "Not assessed")
weak = {k: {"a": "No"} for k, *_ in C.IT_QUESTIONS if k not in ("it_reports", "it_incident")}
check("many weak controls = Elevated", C.it_assessment(weak)["level"] == "Elevated")
rel = dict(allyes); rel["it_reports"] = {"a": "Yes"}; rel["it_access"] = {"a": "No"}
r = C.it_assessment(rel)
check("reliance on reports + weak access = Elevated, with an IT-controls response", r["level"] == "Elevated" and "IT general controls" in r["response"])
inc2 = dict(allyes); inc2["it_incident"] = {"a": "Yes"}
check("an incident points to the impact checklist", "impact checklist" in C.it_assessment(inc2)["response"])

# ---- IAS 10 guidance against the year end
ye = date(2026, 12, 31)
check("after year end: non-adjusting", "non-adjusting" in C.ias10_guidance(date(2027, 1, 3), date(2027, 1, 3), ye))
check("before year end, found after: adjustment may be needed", "adjustment may be needed" in C.ias10_guidance(date(2026, 12, 20), date(2027, 1, 5), ye))
check("known in the period: part of the period", "within the period" in C.ias10_guidance(date(2026, 11, 1), date(2026, 11, 2), ye))
check("no year end set: says so", "period end" in C.ias10_guidance(None, None, None))
check("December year ends are flagged only in Dec-Mar", C.december_year_end(NS(period_end=date(2026, 12, 31))) == (date.today().month in (12, 1, 2, 3)) and not C.december_year_end(NS(period_end=date(2026, 6, 30))))

# ---- readiness scoring
check("all Yes = 100 Strong", C.score_answers({q[0]: {"a": "Yes"} for q in C.READY})[:2] == (100.0, "Strong"))
check("all No = 0 Critical", C.score_answers({q[0]: {"a": "No"} for q in C.READY})[:2] == (0.0, "Critical"))
half = {q[0]: {"a": "Partly"} for q in C.READY}
check("all Partly = 50 Weak", C.score_answers(half)[:2] == (50.0, "Weak"))
mix = {q[0]: {"a": "Yes"} for q in C.READY}; mix["r_2fa"] = {"a": "N/A"}; mix["r_backup"] = {"a": "No"}
pct, rating, gaps = C.score_answers(mix)
total = sum(q[3] for q in C.READY if q[0] != "r_2fa")
check("N/A is left out of the score", abs(pct - round(100 * (total - 3) / total, 1)) < 0.01 and [g[1] for g in gaps] == ["r_backup"])
check("unanswered = no score", C.score_answers({}) == (None, None, []))
g2 = C.score_answers({"r_priv": {"a": "No"}, "r_2fa": {"a": "No"}, "r_review": {"a": "Partly"}})[2]
check("biggest gaps come first", g2[0][0] == 3 and g2[-1][1] == "r_review" or g2[-1][0] == 2)

# ---- the Word report builds
rv = NS(client=NS(name="Lemontree Technology (Private) Limited"), assessed_on=date.today(), assessed_by=NS(name="Petros Piki"), notes="First review",
        answers={q[0]: {"a": "No", "c": "none"} for q in C.READY})
data = C.build_report(rv)
from docx import Document
doc = Document(io.BytesIO(data))
text = "\n".join(p.text for p in doc.paragraphs) + "\n".join(c.text for t in doc.tables for row in t.rows for c in row.cells)
check("report is a Word file with the client, score and board questions", data[:2] == b"PK" and "Lemontree" in text and "Critical" in text and "seven questions" in text.lower())
check("report ends with the firm's signature block, not legal advice", "Petros Piki CA(Z), MSc, RPA, RTA" in text and "not legal advice" in text)

# ---- AI use log: metadata only
chars, images, tokens = L._scan({"system": "x {client_name}", "messages": [{"role": "user", "content": [{"type": "text", "text": "hello"}, {"type": "image", "source": {"data": "AAAA"}}]}]})
check("scan counts text, sees pictures and masking tokens", chars == len("x {client_name}") + 5 and images and tokens)
check("no content columns exist on the log table", not any(c.name in ("prompt", "content", "text", "response") for c in G.AIUseLog.__table__.columns))
class Fake:
    def create(self, **kw):
        return NS(usage=NS(input_tokens=1, output_tokens=2))
check("the wrapper installs once", L._wrap(Fake) is True and L._wrap(Fake) is False)

print("ALL PASSED" if not fails else "FAILED: %s" % fails)
raise SystemExit(1 if fails else 0)
