"""Merge fields for working-paper templates.

The firm builds a template in Word or Excel and marks where engagement data goes:

* Word:  {{client_name}} typed anywhere in the text, a header/footer or a table; or a Word Mail Merge field (Insert > Quick Parts > Field >
         MergeField) named like a field; or a Content Control (Developer tab) whose Tag or Title is a field name.
* Excel: {{client_name}} typed in a cell, or a defined name (Formulas > Name Manager) that is a field name and points at one cell.

On Generate, the engagement's data replaces them and the result opens in the in-app editor. A field that has no data yet (for example the
revenue before a trial balance is loaded) is left as it was so the person sees what is still to be filled in.
Field names are not case-sensitive and a space or hyphen counts as an underscore ({{Client Name}} = {{client_name}}).
Filters: {{client_name|upper}}, {{client_name|lower}}, {{client_name|title}}.
"""
import datetime as dtm
import re
from datetime import date

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

# (name, group, what it is) - the one list the Merge fields page, the checker and the starter templates all read.
FIELDS = [
    ("client_name", "Client", "Registered name of the client"),
    ("client_address", "Client", "Registered address"),
    ("client_email", "Client", "Client e-mail"),
    ("client_phone", "Client", "Client phone"),
    ("client_contact", "Client", "Contact person"),
    ("client_tin", "Client", "Taxpayer Identification Number (BP number)"),
    ("client_vat", "Client", "VAT registration number"),
    ("client_company_number", "Client", "Company registration number"),
    ("client_industry", "Client", "Industry"),
    ("client_jurisdiction", "Client", "Jurisdiction of incorporation"),
    ("client_activities", "Client", "Nature of business and principal activities"),
    ("client_bankers", "Client", "Main bankers (separated by semicolons)"),
    ("client_currency", "Client", "Reporting currency"),
    ("directors", "Client", "Confirmed directors, comma separated"),
    ("company_secretary", "Client", "Confirmed company secretary"),
    ("engagement_title", "Engagement", "Engagement title (also the file reference)"),
    ("engagement_type", "Engagement", "Engagement type, e.g. Audit"),
    ("engagement_status", "Engagement", "Engagement status"),
    ("period_start", "Engagement", "First day of the period (blank for a normal twelve-month year)"),
    ("period_end", "Engagement", "Period end date, e.g. 31 December 2026"),
    ("prior_period_end", "Engagement", "Period end one year earlier"),
    ("financial_year", "Engagement", "Year of the period end, e.g. 2026"),
    ("start_date", "Engagement", "Engagement start date"),
    ("deadline", "Engagement", "Engagement deadline"),
    ("audit_objective", "Engagement", "Audit objective (Overview tab), on one line"),
    ("audit_scope", "Engagement", "Audit scope (Overview tab), on one line"),
    ("audit_limitations", "Engagement", "Limitations and exclusions (Overview tab), on one line"),
    ("reporting_framework", "Engagement", "Reporting framework (IFRS, IFRS for SMEs ...)"),
    ("partner_name", "Team", "Engagement partner"),
    ("manager_name", "Team", "Engagement manager"),
    ("prepared_by", "Team", "The person generating the paper"),
    ("today", "Team", "Today's date, e.g. 13 December 2026"),
    ("firm_name", "Firm", "Neverlank Chartered Accountants"),
    ("firm_address", "Firm", "Firm address"),
    ("firm_paab_no", "Firm", "Firm PAAB number"),
    ("revenue", "Figures", "Revenue, current year (from the trial balance)"),
    ("revenue_prior", "Figures", "Revenue, prior year"),
    ("profit_before_tax", "Figures", "Profit before tax, current year"),
    ("profit_for_year", "Figures", "Profit for the year, current year"),
    ("total_assets", "Figures", "Total assets, current year"),
    ("current_assets", "Figures", "Current assets, current year"),
    ("current_liabilities", "Figures", "Current liabilities, current year"),
    ("gross_margin", "Figures", "Gross profit margin, current year (%)"),
    ("gross_margin_prior", "Figures", "Gross profit margin, prior year (%)"),
    ("net_margin", "Figures", "Net profit margin, current year (%)"),
    ("net_margin_prior", "Figures", "Net profit margin, prior year (%)"),
    ("current_ratio", "Figures", "Current ratio, current year"),
    ("current_ratio_prior", "Figures", "Current ratio, prior year"),
]
FIELD_NAMES = {f[0] for f in FIELDS}

_TOKEN = re.compile(r"\{\{\s*([A-Za-z][\w \-\.]*?)\s*(?:\|\s*(\w+)\s*)?\}\}")
_MONEY = {"revenue", "revenue_prior", "profit_before_tax", "profit_for_year", "total_assets", "current_assets", "current_liabilities"}
_PERCENT = {"gross_margin", "gross_margin_prior", "net_margin", "net_margin_prior"}
_RATIO = {"current_ratio", "current_ratio_prior"}
_DATES = {"period_start", "period_end", "prior_period_end", "start_date", "deadline"}


def norm(name):
    return re.sub(r"[\s\-\.]+", "_", (name or "").strip()).lower()


def _long_date(d):
    return f"{d.day} {d.strftime('%B %Y')}" if isinstance(d, (dtm.date, dtm.datetime)) else ""


def _apply_filter(text, flt):
    flt = (flt or "").lower()
    if flt == "upper":
        return text.upper()
    if flt == "lower":
        return text.lower()
    if flt == "title":
        return text.title()
    return text


# ------------------------------------------------------------------ the data
def build_context(values):
    """values: {field: raw value}. Returns {field: raw} keeping only fields that have something in them. Raw numbers/dates stay raw so an
    Excel cell can take the number itself; text() makes the printed form."""
    return {norm(k): v for k, v in values.items() if v not in (None, "", [])}


def text(name, value):
    """The printed form of a field's value (Word text, or an Excel cell that holds more than the field)."""
    if value in (None, ""):
        return ""
    if name in _MONEY:
        try:
            return f"{round(float(value)):,}"
        except (TypeError, ValueError):
            return str(value)
    if name in _PERCENT:
        try:
            return f"{float(value):.1f}%"
        except (TypeError, ValueError):
            return str(value)
    if name in _RATIO:
        try:
            return f"{float(value):.2f}"
        except (TypeError, ValueError):
            return str(value)
    if name in _DATES or isinstance(value, (dtm.date, dtm.datetime)):
        return _long_date(value) if isinstance(value, (dtm.date, dtm.datetime)) else str(value)
    return str(value)


class Report:
    def __init__(self):
        self.filled = 0          # placeholders replaced
        self.used = set()        # field names that were filled
        self.empty = set()       # known fields with no data yet (left as they were)
        self.unknown = set()     # {{names}} that are not fields (left as they were)

    def add(self, other):
        self.filled += other.filled
        self.used |= other.used
        self.empty |= other.empty
        self.unknown |= other.unknown

    def summary(self):
        bits = []
        if self.filled:
            bits.append(f"{self.filled} merge field(s) filled in")
        if self.empty:
            bits.append("no data yet for " + ", ".join(sorted(self.empty)))
        if self.unknown:
            bits.append("not a known field: " + ", ".join(sorted(self.unknown)))
        return "; ".join(bits)


# ------------------------------------------------------------------ Word
def _paragraph_elements(root):
    return list(root.iter(_W + "p"))


def _para_text(p):
    import wp_docx
    return "".join(wp_docx._run_text(r) for r in wp_docx.para_runs(p))


def _merge_tokens_in_para(p, ctx, rep):
    import wp_docx
    full = _para_text(p)
    if "{{" not in full:
        return
    mapping = {}
    for m in _TOKEN.finditer(full):
        raw, name, flt = m.group(0), norm(m.group(1)), m.group(2)
        if name not in FIELD_NAMES:
            rep.unknown.add(m.group(1).strip())
            continue
        if name not in ctx:
            rep.empty.add(name)
            continue
        mapping[raw] = _apply_filter(text(name, ctx[name]), flt)
        rep.used.add(name)
    if mapping:
        # longest first so {{client_name|upper}} is not eaten by a shorter token
        ordered = dict(sorted(mapping.items(), key=lambda kv: -len(kv[0])))
        if wp_docx._replace_in_para(p, ordered):
            rep.filled += sum(full.count(k) for k in ordered)


def _instr_name(instr):
    m = re.search(r"MERGEFIELD\s+\"?([^\s\\\"]+)\"?", instr or "", re.I)
    return norm(m.group(1)) if m else None


def _merge_fields_in_para(p, ctx, rep):
    """Word mail-merge fields (simple and complex) whose name is a field."""
    from docx.oxml import OxmlElement
    from copy import deepcopy
    for fs in list(p.iter(_W + "fldSimple")):
        name = _instr_name(fs.get(_W + "instr"))
        if not name or name not in FIELD_NAMES:
            continue
        if name not in ctx:
            rep.empty.add(name)
            continue
        r_old = fs.find(_W + "r")
        r = OxmlElement("w:r")
        if r_old is not None and r_old.find(_W + "rPr") is not None:
            r.append(deepcopy(r_old.find(_W + "rPr")))
        t = OxmlElement("w:t")
        t.text = text(name, ctx[name])
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        r.append(t)
        fs.addprevious(r)
        fs.getparent().remove(fs)
        rep.filled += 1
        rep.used.add(name)
    # complex fields: begin ... instrText ... separate ... result ... end, all inside this paragraph's runs
    runs = [r for r in p.iter(_W + "r") if r.getparent() is p or r.getparent().tag == _W + "hyperlink"]
    i = 0
    while i < len(runs):
        fc = runs[i].find(_W + "fldChar")
        if fc is not None and fc.get(_W + "fldCharType") == "begin":
            j, depth, instr = i, 0, ""
            end = None
            while j < len(runs):
                c = runs[j].find(_W + "fldChar")
                if c is not None:
                    typ = c.get(_W + "fldCharType")
                    depth += 1 if typ == "begin" else (-1 if typ == "end" else 0)
                    if typ == "end" and depth == 0:
                        end = j
                        break
                for it in runs[j].findall(_W + "instrText"):
                    instr += it.text or ""
                j += 1
            if end is not None:
                name = _instr_name(instr)
                if name and name in FIELD_NAMES:
                    if name not in ctx:
                        rep.empty.add(name)
                    else:
                        group = runs[i:end + 1]
                        keep_rpr = None
                        for r in group:                       # the look of the field's result
                            if r.find(_W + "fldChar") is None and r.find(_W + "rPr") is not None:
                                keep_rpr = r.find(_W + "rPr")
                        first = group[0]
                        for r in group[1:]:
                            r.getparent().remove(r)
                        for child in list(first):
                            first.remove(child)
                        if keep_rpr is not None:
                            first.append(deepcopy(keep_rpr))
                        t = OxmlElement("w:t")
                        t.text = text(name, ctx[name])
                        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                        first.append(t)
                        rep.filled += 1
                        rep.used.add(name)
                        runs = [r for r in p.iter(_W + "r") if r.getparent() is p or r.getparent().tag == _W + "hyperlink"]
                        i += 1
                        continue
                i = end + 1
                continue
        i += 1


def _merge_content_controls(root, ctx, rep):
    from docx.oxml import OxmlElement
    for sdt in list(root.iter(_W + "sdt")):
        pr = sdt.find(_W + "sdtPr")
        if pr is None:
            continue
        names = []
        for tag in ("tag", "alias"):
            el = pr.find(_W + tag)
            if el is not None and el.get(_W + "val"):
                names.append(norm(el.get(_W + "val")))
        name = next((n for n in names if n in FIELD_NAMES), None)
        if not name:
            continue
        if name not in ctx:
            rep.empty.add(name)
            continue
        content = sdt.find(_W + "sdtContent")
        if content is None:
            continue
        ts = list(content.iter(_W + "t"))
        if not ts:
            r = OxmlElement("w:r")
            ts = [OxmlElement("w:t")]
            r.append(ts[0])
            (content.find(_W + "p") if content.find(_W + "p") is not None else content).append(r)
        ts[0].text = text(name, ctx[name])
        ts[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        for t in ts[1:]:
            t.text = ""
        ph = pr.find(_W + "showingPlcHdr")
        if ph is not None:
            pr.remove(ph)
        rep.filled += 1
        rep.used.add(name)


def merge_docx_document(doc, ctx):
    """Merges one python-docx Document in place; returns a Report."""
    rep = Report()
    roots = [doc.element]
    for section in doc.sections:
        for part in (section.header, section.footer, section.first_page_header, section.first_page_footer,
                     section.even_page_header, section.even_page_footer):
            try:
                if not part.is_linked_to_previous:
                    roots.append(part._element)
            except Exception:
                pass
    for root in roots:
        _merge_content_controls(root, ctx, rep)
        for p in _paragraph_elements(root):
            _merge_fields_in_para(p, ctx, rep)
            _merge_tokens_in_para(p, ctx, rep)
    return rep


# ------------------------------------------------------------------ Excel
def merge_workbook(wb, ctx):
    rep = Report()
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if type(c).__name__ == "MergedCell" or not isinstance(v, str) or "{{" not in v or v.startswith("="):
                    continue
                whole = _TOKEN.fullmatch(v.strip())
                if whole and norm(whole.group(1)) in FIELD_NAMES and not whole.group(2) and norm(whole.group(1)) in ctx:
                    name = norm(whole.group(1))
                    raw = ctx[name]
                    if isinstance(raw, (dtm.datetime, dtm.date)):
                        c.value = raw
                        c.number_format = "dd mmm yyyy"
                    elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
                        c.value = raw
                        if c.number_format == "General":
                            c.number_format = "#,##0" if name in _MONEY else ("0.0" if name in _PERCENT else "0.00")
                    else:
                        c.value = text(name, raw)
                    rep.filled += 1
                    rep.used.add(name)
                    continue
                out, n = [], 0

                def sub(m):
                    nonlocal n
                    name = norm(m.group(1))
                    if name not in FIELD_NAMES:
                        rep.unknown.add(m.group(1).strip())
                        return m.group(0)
                    if name not in ctx:
                        rep.empty.add(name)
                        return m.group(0)
                    n += 1
                    rep.used.add(name)
                    return _apply_filter(text(name, ctx[name]), m.group(2))
                new = _TOKEN.sub(sub, v)
                if n:
                    c.value = new
                    rep.filled += n
    # defined names that are field names and point at one cell
    try:
        items = list(wb.defined_names.items())
    except Exception:
        items = []
    for dn_name, dn in items:
        name = norm(dn_name)
        if name not in FIELD_NAMES:
            continue
        if name not in ctx:
            rep.empty.add(name)
            continue
        try:
            dests = list(dn.destinations)
        except Exception:
            continue
        if len(dests) != 1:
            continue
        sheet, coord = dests[0]
        coord = coord.replace("$", "")
        if ":" in coord or sheet not in wb.sheetnames:
            continue
        cell = wb[sheet][coord]
        if type(cell).__name__ == "MergedCell":
            continue
        raw = ctx[name]
        cell.value = raw if isinstance(raw, (int, float, dtm.date, dtm.datetime)) and not isinstance(raw, bool) else text(name, raw)
        if isinstance(raw, (dtm.date, dtm.datetime)):
            cell.number_format = "dd mmm yyyy"
        rep.filled += 1
        rep.used.add(name)
    return rep


# ------------------------------------------------------------------ files
def merge_file(path, ctx):
    """Merges the .docx / .xlsx at `path` in place (atomic). Returns a Report."""
    ext = path.rsplit(".", 1)[-1].lower()
    if ext == "docx":
        import wp_docx
        from docx import Document
        d = Document(path)
        rep = merge_docx_document(d, ctx)
        if rep.filled:
            wp_docx.save_atomic(d, path)
        return rep
    if ext == "xlsx":
        import openpyxl
        import wp_xlsx
        wb = openpyxl.load_workbook(path)
        rep = merge_workbook(wb, ctx)
        if rep.filled:
            wp_xlsx.save_atomic(wb, path)
        return rep
    return Report()


def scan(path):
    """What a template asks for: ({known field names found}, {names that are not fields}). Does not change the file."""
    ext = path.rsplit(".", 1)[-1].lower()
    found, unknown = set(), set()
    full_ctx = {n: "x" for n in FIELD_NAMES}
    import tempfile, shutil, os
    fd, tmp = tempfile.mkstemp(suffix="." + ext)
    os.close(fd)
    try:
        shutil.copyfile(path, tmp)
        rep = merge_file(tmp, full_ctx)
        found, unknown = set(rep.used), set(rep.unknown)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return found, unknown


# ------------------------------------------------------------------ starter templates (the examples people copy from)
_NAVY, _GOLD = "0F2942", "B8934A"


def starter_docx():
    """A small Word template in the firm's look using merge fields, with the full field list at the end (delete that page before use)."""
    import io
    from docx import Document
    from docx.shared import Pt, RGBColor
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    d = Document()
    st = d.styles["Normal"]
    st.font.name = "Calibri"
    st.font.size = Pt(10.5)
    d.sections[0].header.paragraphs[0].text = "{{firm_name}}  |  {{engagement_title}}"
    d.sections[0].footer.paragraphs[0].text = "Prepared by {{prepared_by}} on {{today}}"
    h = d.add_paragraph()
    r = h.add_run("Working paper title")
    r.bold = True
    r.font.size = Pt(18)
    r.font.name = "Georgia"
    r.font.color.rgb = RGBColor.from_string(_NAVY)
    ppr = h._p.get_or_add_pPr()
    bdr = OxmlElement("w:pBdr")
    b = OxmlElement("w:bottom")
    for k, v in (("val", "single"), ("sz", "8"), ("space", "3"), ("color", _GOLD)):
        b.set(qn("w:" + k), v)
    bdr.append(b)
    ppr.append(bdr)
    t = d.add_table(rows=0, cols=2)
    t.style = "Table Grid"
    for label, code in (("Client", "{{client_name}}"), ("Period end", "{{period_end}}"), ("Engagement", "{{engagement_title}}"),
                        ("Reporting framework", "{{reporting_framework}}"), ("Partner", "{{partner_name}}"), ("Manager", "{{manager_name}}"),
                        ("Revenue", "{{revenue}}"), ("Profit before tax", "{{profit_before_tax}}")):
        row = t.add_row().cells
        row[0].text, row[1].text = label, code
        for run in row[0].paragraphs[0].runs:
            run.bold = True
    d.add_paragraph()
    d.add_paragraph("Objective: ")
    d.add_paragraph("Work performed: ")
    d.add_paragraph("Conclusion: ")
    d.add_page_break()
    p = d.add_paragraph()
    rr = p.add_run("Merge fields you can use (delete this page before saving the template)")
    rr.bold = True
    rr.font.color.rgb = RGBColor.from_string(_NAVY)
    tb = d.add_table(rows=1, cols=3)
    tb.style = "Table Grid"
    for c, txt in zip(tb.rows[0].cells, ("Field name (put it between double curly brackets)", "Fills in", "Group")):
        c.text = txt
    for name, group, what in FIELDS:
        cells = tb.add_row().cells
        cells[0].text, cells[1].text, cells[2].text = name, what, group
    buf = io.BytesIO()
    d.save(buf)
    buf.seek(0)
    return buf


def starter_xlsx():
    import io
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Working paper"
    ws["A1"] = "Working paper title"
    ws["A1"].font = Font(name="Georgia", size=16, bold=True, color=_NAVY)
    rows = [("Client", "{{client_name}}"), ("Period end", "{{period_end}}"), ("Engagement", "{{engagement_title}}"),
            ("Prepared by", "{{prepared_by}}"), ("Date prepared", "{{today}}"), ("Revenue", "{{revenue}}"),
            ("Profit before tax", "{{profit_before_tax}}"), ("Total assets", "{{total_assets}}")]
    for i, (a, b) in enumerate(rows, start=3):
        ws.cell(row=i, column=1, value=a).font = Font(bold=True, color=_NAVY)
        ws.cell(row=i, column=2, value=b)
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 42
    fs = wb.create_sheet("Merge fields")
    for c, txt in enumerate(("Field name (put it between double curly brackets)", "Fills in", "Group"), start=1):
        cell = fs.cell(row=1, column=c, value=txt)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=_NAVY)
    for i, (name, group, what) in enumerate(FIELDS, start=2):
        fs.cell(row=i, column=1, value=name)
        fs.cell(row=i, column=2, value=what)
        fs.cell(row=i, column=3, value=group)
    fs.column_dimensions["A"].width = 48
    fs.column_dimensions["B"].width = 60
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
