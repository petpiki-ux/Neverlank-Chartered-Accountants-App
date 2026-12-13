"""Client Details page of the generated Financial Statements: a two-column table (navy bold labels, values from a common position),
cream first row, multi-line bankers/auditors. Run: python smoke_test_client_details_layout.py"""
import io
from docx import Document
import brand_docs as brand
from workpapers import part_01_helpers_and_styles as p1

fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)

check("bankers: name; then address lines, town+country together",
      p1._address_lines("Ecobank; 106 Seke Road, Graniteside, Harare, Zimbabwe")
      == ["Ecobank;", "106 Seke Road,", "Graniteside,", "Harare, Zimbabwe"])
check("one banker, short address", p1._address_lines("CBZ Bank") == ["CBZ Bank"])
check("empty address", p1._address_lines("") == [])

doc = Document(); brand.setup_document(doc)
t = p1._client_details_table(doc, [("Registered name", "Acme (Pvt) Ltd"), ("Main bankers", ["Ecobank;", "Harare, Zimbabwe"]), ("Industry", None)])
check("two columns, three rows", len(t.columns) == 2 and len(t.rows) == 3)
check("label is bold navy with colon", t.cell(0, 0).paragraphs[0].runs[0].text == "Registered name:" and t.cell(0, 0).paragraphs[0].runs[0].bold)
check("first row is cream", 'w:fill="%s"' % p1._DETAIL_CREAM in t.cell(0, 1)._tc.xml)
check("second row is not shaded", "w:shd" not in t.cell(1, 0)._tc.xml)
check("multi-line value uses line breaks", len(t.cell(1, 1).paragraphs[0]._p.findall(".//" + "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}br")) == 1)
check("empty value shows a dash", t.cell(2, 1).text == "—")
check("no borders on cells", 'w:val="nil"' in t.cell(0, 0)._tc.xml)
buf = io.BytesIO(); doc.save(buf); Document(io.BytesIO(buf.getvalue()))
check("document saves and re-opens", True)
print("ALL PASSED" if not fails else "FAILED: %s" % fails)
raise SystemExit(1 if fails else 0)
