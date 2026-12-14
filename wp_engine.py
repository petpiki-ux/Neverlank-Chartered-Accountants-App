"""Working papers built straight from the Audit Engine's own data - no AI, no template needed.

* Risk assessment & audit plan (Word): objective and scope, materiality, key figures, flags, the risk register and the planned procedures.
* Risk assessment & audit plan (Excel): the same as sheets with live formulas (ratings, counts, progress, margins recalculate when edited).
* Lead schedules (Excel): one sheet per audit area built from the trial balance, with prior year, movement, audit adjustments, a final balance,
  a flag where the movement exceeds performance materiality, tick-mark and comment columns, and a check that every account is on a schedule.

Each is filed under Working Papers like the other generated papers (versioned, review and partner sign-off) and the Word paper opens in the
in-app editor. This module also supplies the repeating-table data ("collections") that the firm's own Word/Excel templates can use
(see wp_merge.COLLECTIONS), and lives next to wp_templates.py, which installs the firm's starter template set.
"""
import io
from datetime import date, datetime

from flask import Blueprint, abort, flash, redirect, request, url_for
from flask_login import current_user, login_required

from extensions import db

wpgen_bp = Blueprint("wpgen", __name__)

KIND_RISK_DOCX, KIND_RISK_XLSX, KIND_LEAD_XLSX = "risk_plan_docx", "risk_plan_xlsx", "lead_schedules_xlsx"
GENERATED_KINDS = (KIND_RISK_DOCX, KIND_RISK_XLSX, KIND_LEAD_XLSX)

# The audit areas of the lead schedules: (sheet name, firm reference, the statement-line categories that belong on it).
LEAD_AREAS = [
    ("Cash and Bank", "N3100", ("cash",)),
    ("Trade Receivables", "N3200", ("trade_receivables", "other_current_assets")),
    ("Inventories", "N3700", ("inventories",)),
    ("PPE and Intangibles", "N3300", ("ppe", "intangible_assets", "investment_property")),
    ("Investments", "N3500", ("long_term_investments", "other_noncurrent_assets")),
    ("Trade Payables and Accruals", "N4100", ("trade_payables", "other_current_liabilities", "short_term_provisions", "long_term_provisions", "other_noncurrent_liabilities")),
    ("Borrowings and Finance Costs", "N4200", ("short_term_borrowings", "long_term_borrowings", "finance_costs")),
    ("Taxation", "N4300", ("income_tax_expense", "current_tax_payable", "deferred_tax_asset", "deferred_tax_liability")),
    ("Equity and Reserves", "N4600", ("share_capital", "share_premium", "retained_earnings", "other_reserves", "dividends_paid", "oci_items")),
    ("Revenue", "N5100", ("revenue", "other_income")),
    ("Costs and Expenses", "N5200", ("cost_of_sales", "distribution_costs", "admin_expenses", "other_expenses", "depreciation_amortisation")),
]


def _norm(name):
    return " ".join((name or "").lower().split())


# ------------------------------------------------------------------ data
def _risk_data(engagement):
    """Everything the risk papers need: the app's own figures and flags, the accepted risks with their procedures, and the plan checks."""
    from risk_engine import analyse, RISK_TYPES
    from procedure_plan import review_plan
    data = analyse(engagement)
    plan = review_plan(engagement)
    types = dict(RISK_TYPES)
    groups = []
    for i, g in enumerate(plan["groups"], start=1):
        r = g["risk"]
        procs = []
        for j, p in enumerate(g["procedures"], start=1):
            procs.append({"ref": f"R{i}.{j}", "p": p})
        groups.append({"ref": f"R{i}", "risk": r, "type": types.get(r.risk_type, r.risk_type), "procedures": procs, "gaps": g["gaps"],
                       "done": g["done"], "live": g["live"], "progress": g["progress"]})
    return {"data": data, "plan": plan, "groups": groups}


def collections_for(engagement):
    """The repeating-table data for the merge engine (keys start with @): see wp_merge.COLLECTIONS."""
    out = {"@risks": [], "@procedures": [], "@flags": [], "@tb": [], "@people": []}
    try:
        rd = _risk_data(engagement)
        for g in rd["groups"]:
            r = g["risk"]
            out["@risks"].append({"ref": g["ref"], "area": r.area, "description": r.description, "assertions": ", ".join(r.assertion_list), "type": g["type"],
                                  "likelihood": r.likelihood, "impact": r.impact, "score": r.score, "rating": r.rating, "response": r.response or "",
                                  "evidence": ((r.rationale or "") + ("\n" if r.rationale and r.evidence else "") + (r.evidence or "")).strip()})
            for pr in g["procedures"]:
                p = pr["p"]
                out["@procedures"].append({"ref": pr["ref"], "risk": r.description, "area": r.area, "procedure": p.text, "kind": p.kind, "assertions": p.assertions or "",
                                           "sample": p.sample_size, "sample_basis": p.sample_basis or "", "assigned_to": p.assigned_to.name if p.assigned_to else "",
                                           "due": p.due_date, "status": p.status, "conclusion": p.conclusion or "", "note": p.conclusion_note or "",
                                           "wp_ref": p.workpaper_ref or "", "prepared_by": p.prepared_by.name if p.prepared_by else "",
                                           "reviewed_by": p.reviewed_by.name if p.reviewed_by else ""})
        data = rd["data"]
        if data.get("ok"):
            labels = {"high": "Serious", "attention": "Attention", "info": "Note"}
            out["@flags"] = [{"area": f["area"], "severity": labels.get(f["severity"], f["severity"]), "text": f["text"]} for f in data["flags"]]
    except Exception:
        db.session.rollback()
    try:
        from models import TrialBalance
        import financials as fin
        tb = TrialBalance.query.filter_by(engagement_id=engagement.id).first()
        for ln in (tb.lines if tb else []):
            dr, cr = ln.current_debit or 0.0, ln.current_credit or 0.0
            out["@tb"].append({"code": ln.account_code or "", "account": ln.account_name, "category": fin.category_label(ln.fs_category) if ln.fs_category else "Unmapped",
                               "debit": dr, "credit": cr, "net": dr - cr, "prior_net": (ln.prior_debit or 0.0) - (ln.prior_credit or 0.0),
                               "change": (dr - cr) - ((ln.prior_debit or 0.0) - (ln.prior_credit or 0.0))})
    except Exception:
        db.session.rollback()
    try:
        from models import ClientKeyPerson
        out["@people"] = [{"name": p.full_name, "role": p.role} for p in
                          ClientKeyPerson.query.filter_by(client_id=engagement.client_id, status="Confirmed").order_by(ClientKeyPerson.id).all()]
    except Exception:
        db.session.rollback()
    return out


def engine_fields(engagement):
    """The single-value merge fields that come from the Audit Engine (materiality, counts of risks and procedures)."""
    out = {}
    try:
        rd = _risk_data(engagement)
        mat = rd["data"].get("materiality") if rd["data"].get("ok") else None
        if mat:
            out["materiality_overall"], out["materiality_performance"], out["materiality_trivial"] = mat.get("overall"), mat.get("performance"), mat.get("trivial")
        t = rd["plan"]["totals"]
        out["risks_count"] = t["risks"] or None
        out["significant_risks_count"] = sum(1 for g in rd["groups"] if g["risk"].is_significant) or None
        out["procedures_count"] = t["procedures"] or None
        out["procedures_done"] = t["done"] if t["procedures"] else None
    except Exception:
        db.session.rollback()
    return out


# ------------------------------------------------------------------ Word: risk assessment & audit plan
def _money(v):
    return "—" if v is None else (f"({abs(v):,.0f})" if v < 0 else f"{v:,.0f}")


def build_risk_plan_docx(engagement):
    import workpapers as wp
    from engagement_brief import get_brief
    ref = _filing_ref()
    rd = _risk_data(engagement)
    data, plan = rd["data"], rd["plan"]
    doc = wp._new_document("Risk Assessment & Audit Plan", engagement, subtitle=f"Ref. {ref}")

    def table(headers, rows, fractions, numeric_from=None):
        t = doc.add_table(rows=1, cols=len(headers))
        for i, h in enumerate(headers):
            t.rows[0].cells[i].text = h
        for row in rows:
            cells = t.add_row().cells
            for i, v in enumerate(row):
                cells[i].text = "" if v is None else str(v)
        wp.brand.style_table(t, numeric_from=numeric_from)
        wp._col_widths(doc, t, fractions)
        return t

    wp._add_heading(doc, "1. Objective, scope and basis", level=1)
    framework = engagement.reporting_framework or ""
    try:
        from models import REPORTING_FRAMEWORK_LABELS
        framework = REPORTING_FRAMEWORK_LABELS.get(framework, framework)
    except Exception:
        pass
    brief = None
    try:
        brief = get_brief(engagement.id)
    except Exception:
        db.session.rollback()
    rows = [("Engagement", f"{engagement.type} — {engagement.title}"), ("Reporting framework", framework or "—"),
            ("Objective", (brief.objective or "—") if brief else "—"), ("Scope", (brief.scope or "—") if brief else "—"),
            ("Limitations and exclusions", (brief.limitations or "—") if brief else "—")]
    table(["", ""], rows, [0.28, 0.72])
    doc.tables[-1]._tbl.remove(doc.tables[-1].rows[0]._tr)          # a two-column details table has no header row

    wp._add_heading(doc, "2. Materiality", level=1)
    mat = data.get("materiality") if data.get("ok") else None
    if mat:
        table(["Measure", "Amount"], [("Overall materiality", _money(mat.get("overall"))), ("Performance materiality", _money(mat.get("performance"))),
                                      ("Clearly trivial threshold", _money(mat.get("trivial")))], [0.6, 0.4], numeric_from=1)
    else:
        doc.add_paragraph("Materiality has not been set on this engagement yet (Planning tab); sample sizes and impact scores in this paper use the fallback described in the plan.")

    if data.get("ok"):
        wp._add_heading(doc, "3. Key figures and ratios from the trial balance", level=1)
        cur, pri, rc, rp = data["cur"], data["pri"], data["ratios"]["cur"], data["ratios"]["pri"]
        has_prior = data["has_prior"]
        def pair(label, key):
            return (label, _money(cur[key]), _money(pri[key]) if has_prior else "—")
        figs = [pair("Revenue", "revenue"), pair("Gross profit", "gross_profit"), pair("Profit before tax", "profit_before_tax"), pair("Profit after tax", "profit_after_tax"),
                pair("Trade and other receivables", "receivables"), pair("Inventories", "inventories"), pair("Cash and bank", "cash"),
                pair("Property, plant and equipment", "ppe"), pair("Total assets", "total_assets"), pair("Trade and other payables", "payables"),
                pair("Borrowings", "borrowings"), pair("Net assets", "net_assets")]
        def ratio(label, key, fmt):
            a, b = rc[key], rp[key]
            return (label, fmt(a) if a is not None else "n/a", (fmt(b) if b is not None else "n/a") if has_prior else "—")
        figs += [ratio("Gross margin", "gross_margin", lambda v: f"{v:.1f}%"), ratio("Net margin", "net_margin", lambda v: f"{v:.1f}%"),
                 ratio("Current ratio", "current_ratio", lambda v: f"{v:.2f}"), ratio("Receivable days", "receivable_days", lambda v: f"{v:.0f}"),
                 ratio("Inventory days", "inventory_days", lambda v: f"{v:.0f}"), ratio("Payable days", "payable_days", lambda v: f"{v:.0f}")]
        table(["Item", "Current year", "Prior year"], figs, [0.5, 0.25, 0.25], numeric_from=1)

        wp._add_heading(doc, "4. Matters flagged by the app's review of the trial balance", level=1)
        labels = {"high": "Serious", "attention": "Attention", "info": "Note"}
        if data["flags"]:
            table(["Level", "Area", "What was found"], [(labels.get(f["severity"], f["severity"]), f["area"], f["text"]) for f in data["flags"]], [0.13, 0.22, 0.65])
        else:
            doc.add_paragraph("No flags were raised.")
    else:
        wp._add_heading(doc, "3. Key figures", level=1)
        doc.add_paragraph(data.get("reason") or "No trial balance is loaded yet.")

    wp._add_heading(doc, "5. Risk register", level=1)
    if rd["groups"]:
        table(["Ref", "Area", "Risk of material misstatement", "Assertions", "L", "I", "Rating", "Planned response"],
              [(g["ref"], g["risk"].area, g["risk"].description, ", ".join(g["risk"].assertion_list), g["risk"].likelihood, g["risk"].impact,
                f"{g['risk'].rating} ({g['risk'].score})" + ("\n" + g["type"] if g["risk"].risk_type != "ordinary" else ""), g["risk"].response or "") for g in rd["groups"]],
              [0.05, 0.11, 0.21, 0.16, 0.03, 0.03, 0.1, 0.31])
    else:
        doc.add_paragraph("No risks have been accepted on the register yet.")

    wp._add_heading(doc, "6. Planned audit procedures", level=1)
    if not rd["groups"]:
        doc.add_paragraph("The procedures are built from the accepted risks.")
    for g in rd["groups"]:
        wp._add_heading(doc, f"{g['ref']}  {g['risk'].area} — {g['risk'].rating} risk ({g['risk'].score})", level=2)
        doc.add_paragraph(g["risk"].description)
        if g["procedures"]:
            table(["Ref", "Procedure", "Kind", "Sample", "Who", "Due", "Status", "Conclusion"],
                  [(x["ref"], x["p"].text, x["p"].kind, (str(x["p"].sample_size) if x["p"].sample_size else (x["p"].sample_basis or "—")),
                    x["p"].assigned_to.name if x["p"].assigned_to else "—", wp._fmt_date(x["p"].due_date) if x["p"].due_date else "—", x["p"].status, x["p"].conclusion or "—")
                   for x in g["procedures"]], [0.06, 0.34, 0.1, 0.13, 0.09, 0.08, 0.08, 0.12])
        else:
            doc.add_paragraph("No procedure responds to this risk yet.")
        for gap in g["gaps"]:
            p = doc.add_paragraph()
            r = p.add_run("Gap: " + gap)
            r.italic = True

    wp._add_heading(doc, "7. Completeness of the plan", level=1)
    t = plan["totals"]
    doc.add_paragraph(f"{t['risks']} accepted risk(s); {t['procedures']} planned procedure(s), {t['done']} done ({t['progress']}%); {t['unassigned']} unassigned, "
                      f"{t['overdue']} overdue, {t['awaiting_review']} awaiting review, {t['unresolved']} with unresolved exceptions.")
    if plan["issues"]:
        for i in plan["issues"]:
            doc.add_paragraph(f"{i['risk'].area}: {i['text']}", style="List Bullet")
    else:
        doc.add_paragraph("Every accepted risk has a response, significant risks have a test of details, and every assertion is covered.")

    wp._add_heading(doc, "Sign-off", level=1)
    sign = doc.add_table(rows=3, cols=3)
    for r, label in enumerate(("Prepared by", "Reviewed by", "Partner")):
        sign.rows[r].cells[0].text = label
        sign.rows[r].cells[1].text = current_user.name if (r == 0 and current_user.is_authenticated) else ""
        sign.rows[r].cells[2].text = wp._fmt_date(date.today()) if r == 0 else "Date:"
    wp.brand.style_table(sign, header_rows=0)
    return wp._finish(doc)


# ------------------------------------------------------------------ Excel: risk assessment & audit plan with live formulas
def build_risk_plan_xlsx(engagement):
    import workpapers as wp
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter
    ref = _filing_ref()
    rd = _risk_data(engagement)
    data = rd["data"]
    wb, ws = wp._new_workbook_sheet(f"Risk Assessment & Audit Plan — Ref. {ref}", engagement, "Summary")
    wrap = Alignment(wrap_text=True, vertical="top")
    bold = Font(bold=True)

    # --- Risks and Procedures first (the summary reads them), then the summary is filled
    rk = wb.create_sheet("Risks")
    wp.brand.xlsx_title_band(rk, "Risk register", [f"{engagement.client.name} — {engagement.title}"], ncols=11)
    wp.brand.xlsx_page_setup(rk)
    row = wp._header_row(rk, 8, ["Ref", "Area", "Risk of material misstatement", "Assertions", "Likelihood (1-5)", "Impact (1-5)", "Score", "Rating", "Type", "Planned response", "Evidence and scoring"])
    first_risk = row
    for g in rd["groups"]:
        r = g["risk"]
        vals = [g["ref"], r.area, r.description, ", ".join(r.assertion_list), r.likelihood, r.impact, None, None, g["type"], r.response or "",
                ((r.rationale or "") + ("\n" if r.rationale and r.evidence else "") + (r.evidence or "")).strip()]
        for c, v in enumerate(vals, start=1):
            cell = rk.cell(row=row, column=c, value=v)
            cell.border = wp._BORDER
            cell.alignment = wrap
        rk.cell(row=row, column=7, value=f"=E{row}*F{row}")
        rk.cell(row=row, column=8, value=f'=IF(G{row}>=Summary!$B$18,"High",IF(G{row}>=Summary!$B$19,"Medium","Low"))')
        row += 1
    last_risk = max(first_risk, row - 1)
    wp._autofit(rk, [6, 24, 48, 22, 11, 10, 8, 10, 14, 55, 55])
    rk.freeze_panes = rk.cell(row=first_risk, column=3)

    pc = wb.create_sheet("Procedures")
    wp.brand.xlsx_title_band(pc, "Planned procedures", [f"{engagement.client.name} — {engagement.title}"], ncols=12)
    wp.brand.xlsx_page_setup(pc)
    prow = wp._header_row(pc, 8, ["Ref", "Risk area", "Procedure", "Kind", "Assertions", "Sample", "Sample basis", "Assigned to", "Due", "Status", "Conclusion", "WP ref", "Done"])
    first_p = prow
    for g in rd["groups"]:
        for x in g["procedures"]:
            p = x["p"]
            vals = [x["ref"], g["risk"].area, p.text, p.kind, p.assertions or "", p.sample_size, p.sample_basis or "", p.assigned_to.name if p.assigned_to else "",
                    p.due_date, p.status, p.conclusion or "", p.workpaper_ref or ""]
            for c, v in enumerate(vals, start=1):
                cell = pc.cell(row=prow, column=c, value=v)
                cell.border = wp._BORDER
                cell.alignment = wrap
                if c == 9 and v:
                    cell.number_format = "dd mmm yyyy"
            pc.cell(row=prow, column=13, value=f'=IF(J{prow}="Done",1,0)').border = wp._BORDER
            prow += 1
    last_p = max(first_p, prow - 1)
    wp._autofit(pc, [8, 24, 60, 18, 24, 8, 44, 16, 12, 12, 24, 10, 6])
    pc.freeze_panes = pc.cell(row=first_p, column=4)

    kf = wb.create_sheet("Key figures")
    wp.brand.xlsx_title_band(kf, "Key figures from the trial balance", [f"{engagement.client.name} — {engagement.title}"], ncols=5)
    wp.brand.xlsx_page_setup(kf)
    frow = wp._header_row(kf, 8, ["Item", "Current year", "Prior year"])
    kf_rows = {}
    if data.get("ok"):
        cur, pri, has_prior = data["cur"], data["pri"], data["has_prior"]
        for label, key in (("Revenue", "revenue"), ("Cost of sales", "cost_of_sales"), ("Profit before tax", "profit_before_tax"), ("Profit after tax", "profit_after_tax"),
                           ("Trade and other receivables", "receivables"), ("Inventories", "inventories"), ("Cash and bank", "cash"), ("Trade and other payables", "payables"),
                           ("Current assets", "current_assets"), ("Current liabilities", "current_liabilities"), ("Total assets", "total_assets"), ("Total liabilities", "total_liabilities")):
            kf.cell(row=frow, column=1, value=label).border = wp._BORDER
            for c, v in ((2, cur[key]), (3, pri[key] if has_prior else None)):
                cell = kf.cell(row=frow, column=c, value=v)
                cell.number_format = "#,##0;(#,##0)"
                cell.border = wp._BORDER
            kf_rows[key] = frow
            frow += 1
        frow += 1
        for label, num, den, fmt, scale in (("Gross margin", "gross", "revenue", "0.0%", None), ("Net margin", "profit_after_tax", "revenue", "0.0%", None),
                                            ("Current ratio", "current_assets", "current_liabilities", "0.00", None),
                                            ("Receivable days", "receivables", "revenue", "0", 365), ("Inventory days", "inventories", "cost_of_sales", "0", 365),
                                            ("Payable days", "payables", "cost_of_sales", "0", 365)):
            kf.cell(row=frow, column=1, value=label).border = wp._BORDER
            for col in ("B", "C"):
                if col == "C" and not has_prior:
                    kf.cell(row=frow, column=3).border = wp._BORDER
                    continue
                n = f"({col}{kf_rows['revenue']}-{col}{kf_rows['cost_of_sales']})" if num == "gross" else f"{col}{kf_rows[num]}"
                d = f"{col}{kf_rows[den]}"
                f = f"=IF({d}=0,\"\",{n}/{d}" + (f"*{scale}" if scale else "") + ")"
                cell = kf.cell(row=frow, column=2 if col == "B" else 3, value=f)
                cell.number_format = fmt
                cell.border = wp._BORDER
            frow += 1
    else:
        kf.cell(row=frow, column=1, value=data.get("reason") or "No trial balance loaded.")
    wp._autofit(kf, [34, 18, 18])

    # --- the summary sheet
    ws.cell(row=8, column=1, value="Summary").font = Font(name="Georgia", bold=True, size=12)
    lines = [
        ("Accepted risks", f"=COUNTA(Risks!A{first_risk}:A{last_risk})" if rd["groups"] else 0),
        ("High-rated risks", f'=COUNTIF(Risks!H{first_risk}:H{last_risk},"High")' if rd["groups"] else 0),
        ("Planned procedures", f"=COUNTA(Procedures!A{first_p}:A{last_p})" if prow > first_p else 0),
        ("Procedures done", f"=SUM(Procedures!M{first_p}:M{last_p})" if prow > first_p else 0),
        ("Progress", "=IF(B11=0,0,B12/B11)"),
        ("Overall materiality", (data.get("materiality") or {}).get("overall") if data.get("ok") else None),
        ("Performance materiality", (data.get("materiality") or {}).get("performance") if data.get("ok") else None),
    ]
    for i, (label, val) in enumerate(lines):
        r = 9 + i
        ws.cell(row=r, column=1, value=label).font = bold
        c = ws.cell(row=r, column=2, value=val)
        c.number_format = "0%" if label == "Progress" else "#,##0"
    ws.cell(row=17, column=1, value="Rating thresholds (change to the firm's own)").font = Font(name="Georgia", bold=True, size=12)
    ws.cell(row=18, column=1, value="High from a score of").font = bold
    ws.cell(row=18, column=2, value=15)
    ws.cell(row=19, column=1, value="Medium from a score of").font = bold
    ws.cell(row=19, column=2, value=8)
    ws.cell(row=21, column=1, value="Sheets: Risks (the register, rating by formula), Procedures (the plan, with progress), Key figures (ratios by formula).").alignment = wrap
    wp._autofit(ws, [34, 18, 10, 10, 10, 10, 10, 10])
    return wp._finish_wb(wb)


# ------------------------------------------------------------------ Excel: lead schedules with live formulas
def build_lead_schedules_xlsx(engagement):
    import workpapers as wp
    from models import TrialBalance
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    import financials as fin
    tb = TrialBalance.query.filter_by(engagement_id=engagement.id).first()
    lines = list(tb.lines) if tb else []

    # Audit adjustments that land in the current-year column (current-year journals, and prior-year journals that carry to the current year:
    # their balance sheet lines repeat in the current column and their profit and loss lines go to retained earnings brought forward),
    # as (account name, statement line, debit minus credit). A line whose account is on the trial balance is added to that line; the rest get a row of their own.
    adj_items = _current_adjustment_items(tb)
    names_in_tb = {_norm(l.account_name) for l in lines}
    adj_by_name, adj_extra = {}, {}
    for name, cat, net in adj_items:
        if _norm(name) in names_in_tb:
            adj_by_name[_norm(name)] = adj_by_name.get(_norm(name), 0.0) + net
        else:
            adj_extra.setdefault((_norm(name), cat), [name, cat, 0.0])[2] += net

    by_cat = {}
    for l in lines:
        by_cat.setdefault(l.fs_category or "", []).append(l)
    category_area = {c: area for area in LEAD_AREAS for c in area[2]}
    unmapped = [l for l in lines if (l.fs_category or "") not in category_area]

    pm = None
    try:
        from risk_engine import analyse
        d = analyse(engagement)
        pm = (d.get("materiality") or {}).get("performance") if d.get("ok") else None
    except Exception:
        db.session.rollback()

    wb, idx = wp._new_workbook_sheet(f"Lead schedules — {engagement.title}", engagement, "Index")
    wb_title_details = f"{engagement.client.name} — {engagement.title}"
    headers = ["Account code", "Account", "Statement line", "Current year Dr", "Current year Cr", "Balance (Dr + / Cr -)", "Prior year balance", "Movement", "Movement %",
               "Audit adjustments (Dr + / Cr -)", "Final balance", "Review flag", "Tick-mark", "Comment / WP ref"]
    widths = [12, 38, 28, 15, 15, 17, 16, 15, 11, 17, 16, 13, 10, 36]
    thin_fill = PatternFill("solid", fgColor="F3F5F9")
    bold = Font(bold=True)
    sheets = []          # (sheet title, ref, total row, first row, last row)

    def make_sheet(title, ref, rows, adjust_only_rows=()):
        ws = wb.create_sheet(title[:31])
        wp.brand.xlsx_title_band(ws, f"{title} — lead schedule  ·  Ref. {ref}", [wb_title_details], ncols=len(headers))
        wp.brand.xlsx_page_setup(ws)
        ws["A7"] = "Performance materiality"
        ws["A7"].font = bold
        ws["D7"] = "=Index!$B$9"
        ws["D7"].number_format = "#,##0"
        r = wp._header_row(ws, 8, headers)
        first = r
        for l in rows:
            dr, cr = l.current_debit or 0.0, l.current_credit or 0.0
            prior = (l.prior_debit or 0.0) - (l.prior_credit or 0.0)
            vals = [l.account_code or "", l.account_name, fin.category_label(l.fs_category) if l.fs_category else "Unmapped", dr, cr, f"=D{r}-E{r}", prior,
                    f"=F{r}-G{r}", f'=IF(G{r}=0,"",H{r}/ABS(G{r}))', adj_by_name.pop(_norm(l.account_name), 0.0), f"=F{r}+J{r}",
                    f'=IF(AND($D$7<>"",ABS(H{r})>=$D$7,$D$7>0),"Investigate","")', "", ""]
            _put_row(ws, r, vals, wp)
            r += 1
        for name, cat, amount in adjust_only_rows:
            vals = ["", name + " (adjustment only)", _cat_label(fin, cat), 0.0, 0.0, f"=D{r}-E{r}", 0.0, f"=F{r}-G{r}", f'=IF(G{r}=0,"",H{r}/ABS(G{r}))', amount,
                    f"=F{r}+J{r}", f'=IF(AND($D$7<>"",ABS(H{r})>=$D$7,$D$7>0),"Investigate","")', "", "Account added by an audit adjustment"]
            _put_row(ws, r, vals, wp)
            r += 1
        last = max(first, r - 1)
        total = r
        ws.cell(row=total, column=2, value="Total").font = bold
        for c in (4, 5, 6, 7, 8, 10, 11):
            col = get_column_letter(c)
            cell = ws.cell(row=total, column=c, value=f"=SUM({col}{first}:{col}{last})")
            cell.font = bold
            cell.number_format = "#,##0;(#,##0)"
            cell.fill = thin_fill
            cell.border = wp._BORDER
        for c in range(1, len(headers) + 1):
            ws.cell(row=total, column=c).fill = thin_fill
        ws.cell(row=total + 2, column=2, value="Prepared by / date").font = bold
        ws.cell(row=total + 3, column=2, value="Reviewed by / date").font = bold
        ws.cell(row=total + 5, column=2, value="Conclusion: the balance is fairly stated / not fairly stated (delete one) — explain below.").alignment = Alignment(wrap_text=True)
        wp._autofit(ws, widths)
        ws.freeze_panes = ws.cell(row=first, column=3)
        return first, last, total

    for title, ref, cats in LEAD_AREAS:
        rows = [l for c in cats for l in by_cat.get(c, [])]
        extras = [tuple(v) for v in adj_extra.values() if v[1] in cats]
        if not rows and not extras:
            continue
        first, last, total = make_sheet(title, ref, rows, extras)
        sheets.append((title[:31], title, ref, first, last, total))
    known_cats = {c for _t, _r, cats in LEAD_AREAS for c in cats}
    unmapped_extras = [tuple(v) for v in adj_extra.values() if v[1] not in known_cats]
    if unmapped or unmapped_extras:
        first, last, total = make_sheet("Unmapped", "—", unmapped, unmapped_extras)
        sheets.append(("Unmapped", "Accounts not mapped to a statement line", "—", first, last, total))

    # --- Index
    idx["A8"] = "Lead schedules by audit area"
    idx["A8"].font = Font(name="Georgia", bold=True, size=12)
    idx["A9"] = "Performance materiality (flag threshold)"
    idx["A9"].font = bold
    idx["B9"] = pm if pm else None
    idx["B9"].number_format = "#,##0"
    idx["C9"] = "" if pm else "Not set: set materiality on the Planning tab, or type a figure here."
    r = wp._header_row(idx, 11, ["Area", "Ref", "Accounts", "Balance (current)", "Prior year", "Movement", "Audit adjustments", "Final balance", "Flagged", "Prepared", "Reviewed"])
    first_i = r
    for sheet, title, ref, first, last, total in sheets:
        q = f"'{sheet}'"
        idx.cell(row=r, column=1, value=title).hyperlink = f"#{q}!A1"
        idx.cell(row=r, column=1).font = Font(color="0563C1", underline="single")
        idx.cell(row=r, column=2, value=ref)
        idx.cell(row=r, column=3, value=f"=COUNTA({q}!B{first}:B{last})")
        idx.cell(row=r, column=4, value=f"={q}!F{total}")
        idx.cell(row=r, column=5, value=f"={q}!G{total}")
        idx.cell(row=r, column=6, value=f"={q}!H{total}")
        idx.cell(row=r, column=7, value=f"={q}!J{total}")
        idx.cell(row=r, column=8, value=f"={q}!K{total}")
        idx.cell(row=r, column=9, value=f'=COUNTIF({q}!L{first}:L{last},"Investigate")')
        for c in range(1, 12):
            idx.cell(row=r, column=c).border = wp._BORDER
            if 4 <= c <= 8:
                idx.cell(row=r, column=c).number_format = "#,##0;(#,##0)"
        r += 1
    last_i = max(first_i, r - 1)
    idx.cell(row=r, column=1, value="Total of all schedules").font = bold
    for c in (4, 5, 6, 7, 8):
        col = get_column_letter(c)
        cell = idx.cell(row=r, column=c, value=f"=SUM({col}{first_i}:{col}{last_i})" if sheets else 0)
        cell.font = bold
        cell.number_format = "#,##0;(#,##0)"
        cell.border = wp._BORDER
    idx.cell(row=r, column=9, value=f"=SUM(I{first_i}:I{last_i})" if sheets else 0).font = bold
    r += 2
    idx.cell(row=r, column=1, value="Check: every account is on a schedule, and the trial balance balances").font = bold
    idx.cell(row=r, column=4, value=f"=D{r - 2}")
    idx.cell(row=r, column=4).number_format = "#,##0;(#,##0);-"
    idx.cell(row=r, column=5, value=f'=IF(ABS(D{r})<1,"OK: the schedules agree to a balanced trial balance","DIFFERENCE: the trial balance does not balance, or accounts are missing")')
    idx.cell(row=r + 1, column=1, value="Final balance after audit adjustments: the same check on the adjusted balances").font = bold
    idx.cell(row=r + 1, column=4, value=f"=H{r - 2}")
    idx.cell(row=r + 1, column=4).number_format = "#,##0;(#,##0);-"
    idx.cell(row=r + 1, column=5, value=f'=IF(ABS(D{r + 1})<1,"OK","DIFFERENCE: the audit adjustments do not balance")')
    idx.cell(row=r + 3, column=1, value=("Sign convention: debit balances are positive and credit balances negative, so a trial balance that balances adds up to nil. "
                                         "Flags compare the movement with performance materiality in B9. Tick-mark and comment columns are for the working paper."))
    idx.cell(row=r + 3, column=1).alignment = Alignment(wrap_text=True)
    wp._autofit(idx, [40, 10, 10, 18, 16, 16, 16, 16, 10, 12, 12, 14])
    return wp._finish_wb(wb)


def _cat_label(fin, cat):
    try:
        return fin.category_label(cat) if cat else "Unmapped"
    except Exception:
        return cat or "Unmapped"


def _current_adjustment_items(tb):
    if tb is None:
        return []
    out = []
    try:
        import financials as fin
        from models import AuditAdjustment
        for a in AuditAdjustment.query.filter_by(trial_balance_id=tb.id).all():
            prior = (a.applies_to or "current") == "prior"
            if prior and getattr(a, "carry_to_current", True) is False:
                continue
            for al in a.lines:
                cat = fin.CATEGORY_BY_CODE.get(al.fs_category)
                net = (al.debit or 0.0) - (al.credit or 0.0)
                name = (al.account_name or "").strip() or "Adjustment"
                if prior:
                    if not cat or cat["normal"] is None:
                        continue
                    if cat["statement"] == "SFP":
                        out.append((name, al.fs_category, net))
                    else:
                        out.append(("Retained earnings brought forward (restated)", "retained_earnings", net))
                else:
                    out.append((name, al.fs_category or "", net))
    except Exception:
        db.session.rollback()
    return out


def _put_row(ws, r, vals, wp):
    from openpyxl.styles import Alignment
    for c, v in enumerate(vals, start=1):
        cell = ws.cell(row=r, column=c, value=v)
        cell.border = wp._BORDER
        if c in (4, 5, 6, 7, 8, 10, 11):
            cell.number_format = "#,##0;(#,##0)"
        if c == 9:
            cell.number_format = "0.0%"
        if c in (2, 14):
            cell.alignment = Alignment(wrap_text=True, vertical="top")


def _filing_ref():
    try:
        from models import filing_reference
        return filing_reference("risks") or "C"
    except Exception:
        return "N1004"


# ------------------------------------------------------------------ routes
def _eng(engagement_id):
    from models import Engagement
    import engagements as eng
    engagement = Engagement.query.get_or_404(engagement_id)
    eng._ensure_engagement_access(engagement)
    return engagement, eng


def _register_kinds():
    """Teach the filing screens where the new kinds live (they open on the Risks tab)."""
    try:
        import engagements as eng
        for k in GENERATED_KINDS:
            eng.WORKPAPER_KIND_TABS.setdefault(k, "risks")
    except Exception:
        pass


@wpgen_bp.route("/engagements/<int:engagement_id>/workpapers/risk-plan-docx/generate", methods=["POST"])
@login_required
def generate_risk_plan_docx(engagement_id):
    engagement, eng = _eng(engagement_id)
    _register_kinds()
    from risk_engine import AuditRisk
    if not AuditRisk.query.filter_by(engagement_id=engagement_id, status="Accepted").count():
        flash("Accept at least one risk on the register before filing the risk assessment & audit plan.", "warning")
        return redirect(url_for("engagements.view_engagement", engagement_id=engagement_id, tab="risks") + "#wp-engine")
    buf = build_risk_plan_docx(engagement)
    doc = eng._file_generated_workpaper(engagement, KIND_RISK_DOCX, "Risk Assessment & Audit Plan", None, "Risk_Assessment_and_Audit_Plan", "docx", buf,
                                        reference_override=_filing_ref(), in_app=True)
    flash(f"Risk assessment & audit plan (Word) filed (v{doc.version}). Use Edit in app to adjust it.", "success")
    return redirect(url_for("engagements.view_engagement", engagement_id=engagement_id, tab="risks") + "#wp-engine")


@wpgen_bp.route("/engagements/<int:engagement_id>/workpapers/risk-plan-xlsx/generate", methods=["POST"])
@login_required
def generate_risk_plan_xlsx(engagement_id):
    engagement, eng = _eng(engagement_id)
    _register_kinds()
    from risk_engine import AuditRisk
    if not AuditRisk.query.filter_by(engagement_id=engagement_id, status="Accepted").count():
        flash("Accept at least one risk on the register before filing the risk assessment & audit plan.", "warning")
        return redirect(url_for("engagements.view_engagement", engagement_id=engagement_id, tab="risks") + "#wp-engine")
    buf = build_risk_plan_xlsx(engagement)
    doc = eng._file_generated_workpaper(engagement, KIND_RISK_XLSX, "Risk Assessment & Audit Plan", None, "Risk_Assessment_and_Audit_Plan", "xlsx", buf, reference_override=_filing_ref())
    flash(f"Risk assessment & audit plan (Excel) filed (v{doc.version}).", "success")
    return redirect(url_for("engagements.view_engagement", engagement_id=engagement_id, tab="risks") + "#wp-engine")


@wpgen_bp.route("/engagements/<int:engagement_id>/workpapers/lead-schedules-xlsx/generate", methods=["POST"])
@login_required
def generate_lead_schedules_xlsx(engagement_id):
    engagement, eng = _eng(engagement_id)
    _register_kinds()
    from models import TrialBalance
    tb = TrialBalance.query.filter_by(engagement_id=engagement_id).first()
    if tb is None or not tb.lines:
        flash("Load the trial balance first; the lead schedules are built from it.", "warning")
        return redirect(url_for("engagements.view_engagement", engagement_id=engagement_id, tab="risks") + "#wp-engine")
    buf = build_lead_schedules_xlsx(engagement)
    doc = eng._file_generated_workpaper(engagement, KIND_LEAD_XLSX, "Lead Schedules", None, "Lead_Schedules", "xlsx", buf, reference_override="N3000")
    flash(f"Lead schedules (Excel) filed (v{doc.version}).", "success")
    return redirect(url_for("engagements.view_engagement", engagement_id=engagement_id, tab="risks") + "#wp-engine")
