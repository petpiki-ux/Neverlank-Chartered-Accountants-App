"""Audit objective & scope (engagement_brief.py): masking before the AI, reading uploaded instructions, the summary tool. Standalone:
python smoke_test_engagement_brief.py (no database or API key needed)."""
import json, os, tempfile
import engagement_brief as B

fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)

class Client:
    name = "Heron Investment (Private) Limited"; tin_number = "2000123456"; vat_number = "10012345"; company_number = "1234/2015"

m = B._Mask(Client())
out = m.out("Heron Investment (Private) Limited, BP 2000123456, VAT 10012345, reg 1234/2015, a@b.co.zw, +263 772 123 456 must be audited.")
check("name, TIN, VAT, company number, e-mail and phone are masked",
      not any(x in out for x in ("Heron", "2000123456", "10012345", "1234/2015", "a@b.co.zw", "772 123")))
check("tokens come back as the real details", "Heron Investment (Private) Limited" in m.back("Audit {client_name}") and "1234/2015" in m.back("{client_company_number}"))
check("nested values are restored", m.back_deep({"a": ["{client_name}"], "b": {"c": "{client_tin}"}}) == {"a": ["Heron Investment (Private) Limited"], "b": {"c": "2000123456"}})

d = tempfile.mkdtemp()
p = os.path.join(d, "o.txt"); open(p, "w").write("It is ordered that the firm audit the company.")
check("text file is read", B.read_text(p, "txt") == ("It is ordered that the firm audit the company.", "extracted"))
from docx import Document
doc = Document(); doc.add_paragraph("Order of the High Court."); q = os.path.join(d, "o.docx"); doc.save(q)
t, s = B.read_text(q, "docx")
check("docx is read", s == "extracted" and "High Court" in t)
check("a photo is a scan, not sent anywhere", B.read_text(os.path.join(d, "x.jpg"), "jpg") == ("", "scan"))
check("summary tool asks for an objective, scope and summary", set(B.SUMMARY_TOOL["input_schema"]["required"]) == {"summary", "suggested_objective", "suggested_scope"})
check("no API key: reported, nothing sent", (os.environ.pop("ANTHROPIC_API_KEY", None) or True) and B.summarise_text("text", Client())[1] == "not_configured")
print("ALL PASSED" if not fails else "FAILED: %s" % fails)
raise SystemExit(1 if fails else 0)
