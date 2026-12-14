"""Merge fields in Word/Excel templates (wp_merge). Standalone: python smoke_test_wp_merge.py"""
import datetime as dtm, os, sys, tempfile, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wp_merge as M
import openpyxl
from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn, nsdecls

fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)

ctx = M.build_context({"client_name": "Acme (Pvt) Ltd", "period_end": dtm.date(2026, 12, 31), "revenue": 1234567.4, "gross_margin": 31.256,
                       "current_ratio": 1.5, "prepared_by": "Mitchel", "client_tin": None, "financial_year": "2026"})
check("empty values are not in the context", "client_tin" not in ctx)
check("name normalising", M.norm("Client Name") == "client_name" and M.norm("client-name") == "client_name")
check("text formats", M.text("revenue", 1234567.4) == "1,234,567" and M.text("gross_margin", 31.256) == "31.3%" and M.text("current_ratio", 1.5) == "1.50"
      and M.text("period_end", dtm.date(2026, 12, 31)) == "31 December 2026")

d = Document()
d.add_paragraph("Client: {{client_name}} year {{ Financial Year }}")
p = d.add_paragraph()
for t in ("Name: {{cli", "ent_na", "me|upper}} end"):          # split over runs
    r = p.add_run(t)
r.bold = True
d.add_paragraph("TIN {{client_tin}} and {{nonsense}} and {{revenue}}")
t = d.add_table(rows=1, cols=2); t.cell(0, 0).text = "Period end"; t.cell(0, 1).text = "{{period_end}}"
d.sections[0].header.paragraphs[0].text = "Prepared by {{prepared_by}}"
# simple MERGEFIELD
p2 = d.add_paragraph("Simple: ")
p2._p.append(parse_xml('<w:fldSimple %s w:instr=" MERGEFIELD client_name \\* MERGEFORMAT"><w:r><w:rPr><w:b/></w:rPr><w:t>«client_name»</w:t></w:r></w:fldSimple>' % nsdecls("w")))
# complex MERGEFIELD
p3 = d.add_paragraph("Complex: ")
for kind in ("begin", "instr", "separate", "text", "end"):
    r = p3.add_run()
    if kind == "instr":
        it = OxmlElement("w:instrText"); it.set(qn("xml:space"), "preserve"); it.text = " MERGEFIELD Prepared_By "; r._r.append(it)
    elif kind == "text":
        r.text = "«Prepared_By»"
    else:
        fc = OxmlElement("w:fldChar"); fc.set(qn("w:fldCharType"), kind); r._r.append(fc)
# content control
d.element.body.insert(0, parse_xml('<w:sdt %s><w:sdtPr><w:alias w:val="Client Name"/><w:tag w:val="client_name"/><w:showingPlcHdr/></w:sdtPr><w:sdtContent><w:p><w:r><w:t>Click to enter client</w:t></w:r></w:p></w:sdtContent></w:sdt>' % nsdecls("w")))
tmp = tempfile.mkdtemp()
src = os.path.join(tmp, "t.docx"); d.save(src)

found, unknown = M.scan(src)
check("scan finds the known fields", {"client_name", "period_end", "prepared_by", "revenue", "financial_year"} <= found)
check("scan reports the unknown field", unknown == {"nonsense"})
check("scan did not change the file", "{{client_name}}" in "".join(p.text for p in Document(src).paragraphs))

rep = M.merge_file(src, ctx)
out = Document(src)
texts = [p.text for p in out.paragraphs]
body = "\n".join(texts)
check("plain token filled, spaces/case in name tolerated", "Client: Acme (Pvt) Ltd year 2026" in body)
check("token split over runs filled with filter", "Name: ACME (PVT) LTD end" in body)
check("no data: left as it was", "{{client_tin}}" in body)
check("unknown: left as it was", "{{nonsense}}" in body)
check("money formatted", "1,234,567" in body)
check("table cell filled with a long date", out.tables[0].cell(0, 1).text == "31 December 2026")
check("header filled", out.sections[0].header.paragraphs[0].text == "Prepared by Mitchel")
check("simple mergefield filled", "Simple: Acme (Pvt) Ltd" in body)
check("complex mergefield filled", "Complex: Mitchel" in body and "«" not in body)
sdt_texts = [t.text for t in out.element.body.iter(qn("w:t"))]
check("content control filled", "Acme (Pvt) Ltd" in sdt_texts and "Click to enter client" not in sdt_texts)
check("placeholder flag removed from the content control", b"showingPlcHdr" not in zipfile.ZipFile(src).read("word/document.xml"))
check("report: empty and unknown", rep.empty == {"client_tin"} and rep.unknown == {"nonsense"})
check("a filled field takes the look of the run it starts in", out.paragraphs[1].runs[0].text.startswith("Name: ACME"))

# Excel
wb = openpyxl.Workbook(); ws = wb.active
ws["A1"] = "Client"; ws["B1"] = "{{client_name}}"
ws["A2"] = "Revenue"; ws["B2"] = "{{revenue}}"
ws["A3"] = "Period end"; ws["B3"] = "{{period_end}}"
ws["A4"] = "Note"; ws["B4"] = "For {{client_name}} at {{period_end}} {{client_tin}} {{zzz}}"
ws["A5"] = "Formula"; ws["B5"] = "=B2*2"
ws["A6"] = "Ratio"
from openpyxl.workbook.defined_name import DefinedName
wb.defined_names["current_ratio"] = DefinedName("current_ratio", attr_text="Sheet!$B$6")
wb.defined_names["unrelated"] = DefinedName("unrelated", attr_text="Sheet!$B$7")
x = os.path.join(tmp, "t.xlsx"); wb.save(x)
found, unknown = M.scan(x)
check("xlsx scan", {"client_name", "revenue", "period_end", "current_ratio"} <= found and unknown == {"zzz"})
rep = M.merge_file(x, ctx)
w2 = openpyxl.load_workbook(x).active
check("xlsx text cell", w2["B1"].value == "Acme (Pvt) Ltd")
check("xlsx whole-cell number stays a number", w2["B2"].value == 1234567.4 and w2["B2"].number_format == "#,##0")
check("xlsx whole-cell date stays a date", isinstance(w2["B3"].value, (dtm.date, dtm.datetime)))
check("xlsx mixed text", w2["B4"].value == "For Acme (Pvt) Ltd at 31 December 2026 {{client_tin}} {{zzz}}")
check("xlsx formula untouched", w2["B5"].value == "=B2*2")
check("xlsx defined name filled", w2["B6"].value == 1.5)
check("xlsx unrelated name untouched", w2["B7"].value is None)
# starter templates use only real fields and merge cleanly
for kind, fn in (("docx", M.starter_docx), ("xlsx", M.starter_xlsx)):
    p_ = os.path.join(tmp, "starter." + kind)
    open(p_, "wb").write(fn().getvalue())
    f_, u_ = M.scan(p_)
    check("starter " + kind + " uses known fields only", not u_ and len(f_) >= 6)
    rep_ = M.merge_file(p_, ctx)
    check("starter " + kind + " merges", rep_.filled >= 4)

# ---- repeating tables (collections)
ctx2 = M.build_context({"client_name": "Acme (Pvt) Ltd"})
ctx2["@risks"] = [{"ref": "R1", "area": "Revenue", "description": "Revenue overstated", "rating": "High"}, {"ref": "R2", "area": "Cash", "description": "Cash may not exist", "rating": "Low"},
                  {"ref": "R3", "area": "Payroll", "description": "Ghost employees", "rating": "Medium"}]
ctx2["@tb"] = [{"account": "Bank", "debit": 100.0, "credit": 0.0}, {"account": "Sales", "debit": 0.0, "credit": 250.5}, {"account": "Stock", "debit": 40.0, "credit": 0.0}]
ctx2["@flags"] = []
d = Document()
d.add_paragraph("Client {{client_name}}")
t = d.add_table(rows=2, cols=3); t.style = "Table Grid"
for c, h in zip(t.rows[0].cells, ("Ref", "Area", "Risk")): c.text = h
for c, h in zip(t.rows[1].cells, ("{{risks.ref}}", "{{risks.area|upper}}", "{{risks.description}}")): c.text = h
t2 = d.add_table(rows=2, cols=2)
t2.rows[0].cells[0].text, t2.rows[0].cells[1].text = "Level", "Found"
t2.rows[1].cells[0].text, t2.rows[1].cells[1].text = "{{flags.severity}}", "{{flags.text}}"
d.add_paragraph("Stray {{risks.area}} outside a table")
rp = os.path.join(tmp, "rep.docx"); d.save(rp)
found, unknown = M.scan(rp)
check("scan: collection fields count as used", {"risks.ref", "risks.area", "risks.description"} <= found and "risks.ref" not in unknown)
rep = M.merge_file(rp, ctx2)
o = Document(rp)
check("word: a table row for every item", len(o.tables[0].rows) == 4 and [r.cells[0].text for r in o.tables[0].rows[1:]] == ["R1", "R2", "R3"])
check("word: filter applied in a repeated row", o.tables[0].rows[2].cells[1].text == "CASH")
check("word: an empty collection keeps one row with a dash", len(o.tables[1].rows) == 2 and o.tables[1].rows[1].cells[0].text == "—")
check("word: report counts the rows made", rep.rows == 3)
check("word: a stray collection field is reported as unknown", any("risks" in str(u) for u in rep.unknown))
check("word: stray field outside a table left as it was", "{{risks.area}}" in "\n".join(p.text for p in o.paragraphs))
wb = openpyxl.Workbook(); ws = wb.active
ws["A1"], ws["B1"], ws["C1"], ws["D1"] = "Account", "Dr", "Cr", "Net"
ws["A2"], ws["B2"], ws["C2"], ws["D2"] = "{{tb.account}}", "{{tb.debit}}", "{{tb.credit}}", "=B2-C2"
ws["A3"], ws["D3"] = "Total", "=SUM(D2:D2)"
ws["A5"], ws["D5"] = "After", "=D3*2"
ws["B2"].number_format = "#,##0.00"
ws.merge_cells("A6:B6"); ws["A6"] = "merged below"
xp = os.path.join(tmp, "rep.xlsx"); wb.save(xp)
M.merge_file(xp, ctx2)
w = openpyxl.load_workbook(xp).active
check("xlsx: a row for every item", [w.cell(row=r, column=1).value for r in (2, 3, 4)] == ["Bank", "Sales", "Stock"] and w["A5"].value == "Total")
check("xlsx: numbers stay numbers", w["B2"].value == 100.0 and w["C3"].value == 250.5 and w["B2"].number_format == "#,##0.00")
check("xlsx: formula in the repeated row follows its row", w["D2"].value == "=B2-C2" and w["D3"].value == "=B3-C3" and w["D4"].value == "=B4-C4")
check("xlsx: the total grows to cover every row", w["D5"].value == "=SUM(D2:D4)")
check("xlsx: formulas below move with the rows", w["D7"].value == "=D5*2" and w["A7"].value == "After")
check("xlsx: merged range moved", "A8:B8" in [str(m) for m in w.merged_cells.ranges])
for kind, fn in (("docx", M.starter_docx), ("xlsx", M.starter_xlsx)):
    p_ = os.path.join(tmp, "starter2." + kind)
    open(p_, "wb").write(fn().getvalue())
    f_, u_ = M.scan(p_)
    check("starter " + kind + " shows a repeating table", any("." in x for x in f_))
print("ALL PASSED" if not fails else "FAILED: %s" % fails)
sys.exit(1 if fails else 0)
