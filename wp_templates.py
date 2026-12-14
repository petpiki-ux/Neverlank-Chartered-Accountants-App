"""The firm's ready-made audit working-paper templates (Word and Excel), built with merge fields and repeating tables.

One button on the Document Templates page ("Add the ready-made audit templates") adds the whole set to the library. Each template is an ordinary
template afterwards: edit it, restyle it or delete it. Pressing Generate on an engagement fills in the {{merge fields}} and makes one table row
(Word) or sheet row (Excel) for every item of a repeating collection (risks, procedures, flags, trial balance accounts, key people); see wp_merge.
Adding the set again does nothing for a template that is already there (matched on its reference code and its title).

The wording is a starting point: it names no rates, thresholds or legal references, so check it against the current standards and firm policy.
"""
import io
import os

from flask import Blueprint, flash, redirect, url_for
from flask_login import current_user, login_required

from extensions import db

wptpl_bp = Blueprint("wptpl", __name__, url_prefix="/document-templates")

_NAVY, _GOLD = "0F2942", "B8934A"


# ------------------------------------------------------------------ Word helpers
def _shade(cell, hex_fill):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    tcpr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    for k, v in (("val", "clear"), ("color", "auto"), ("fill", hex_fill)):
        shd.set(qn("w:" + k), v)
    tcpr.append(shd)


def _doc(title, ref, details=True):
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor
    d = Document()
    st = d.styles["Normal"]
    st.font.name = "Calibri"
    st.font.size = Pt(10.5)
    sec = d.sections[0]
    sec.header.paragraphs[0].text = "{{firm_name}}  |  {{engagement_title}}"
    sec.footer.paragraphs[0].text = f"Ref. {ref}  |  Prepared by {{{{prepared_by}}}} on {{{{today}}}}"
    p = d.add_paragraph()
    r = p.add_run(title)
    r.bold = True
    r.font.size = Pt(18)
    r.font.name = "Georgia"
    r.font.color.rgb = RGBColor.from_string(_NAVY)
    bdr = OxmlElement("w:pBdr")
    b = OxmlElement("w:bottom")
    for k, v in (("val", "single"), ("sz", "8"), ("space", "3"), ("color", _GOLD)):
        b.set(qn("w:" + k), v)
    bdr.append(b)
    p._p.get_or_add_pPr().append(bdr)
    if details:
        t = d.add_table(rows=0, cols=4)
        t.style = "Table Grid"
        for (a, x), (b2, y) in ((("Client", "{{client_name}}"), ("Period end", "{{period_end}}")),
                                (("Engagement", "{{engagement_title}}"), ("Framework", "{{reporting_framework}}")),
                                (("Partner", "{{partner_name}}"), ("Manager", "{{manager_name}}"))):
            cells = t.add_row().cells
            for c, txt, bold in zip(cells, (a, x, b2, y), (True, False, True, False)):
                c.text = txt
                if bold:
                    for run in c.paragraphs[0].runs:
                        run.bold = True
                    _shade(c, "F3F5F9")
        d.add_paragraph()
    return d


def _h(d, text):
    from docx.shared import Pt, RGBColor
    p = d.add_paragraph()
    r = p.add_run(text)
    r.bold = True
    r.font.size = Pt(12.5)
    r.font.name = "Georgia"
    r.font.color.rgb = RGBColor.from_string(_NAVY)
    p.paragraph_format.space_before = Pt(10)
    p.paragraph_format.space_after = Pt(3)
    return p


def _p(d, text, bold=False, italic=False):
    p = d.add_paragraph()
    r = p.add_run(text)
    r.bold, r.italic = bold, italic
    return p


def _lines(d, label_lines):
    """Prompts to complete: each line is a label followed by a blank line to type in."""
    for text in label_lines:
        _p(d, text, bold=True)
        d.add_paragraph("")


def _table(d, headers, token_row=None, rows=(), widths=None):
    """A branded table. token_row is the one row holding {{collection.field}} tokens (it is repeated once per item)."""
    from docx.shared import Cm, RGBColor
    t = d.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    for c, h in zip(t.rows[0].cells, headers):
        c.text = h
        _shade(c, _NAVY)
        for run in c.paragraphs[0].runs:
            run.bold = True
            run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
    for row in ([token_row] if token_row else []) + list(rows):
        cells = t.add_row().cells
        for c, v in zip(cells, row):
            c.text = v
    if widths:
        t.autofit = False
        for col, w in zip(t.columns, widths):
            col.width = Cm(w)
        for row in t.rows:
            for c, w in zip(row.cells, widths):
                c.width = Cm(w)
    d.add_paragraph()
    return t


def _save(d):
    buf = io.BytesIO()
    d.save(buf)
    buf.seek(0)
    return buf


def _signoff(d, rows=("Prepared by", "Reviewed by", "Partner")):
    t = d.add_table(rows=0, cols=3)
    t.style = "Table Grid"
    for label in rows:
        cells = t.add_row().cells
        cells[0].text, cells[1].text, cells[2].text = label, "", "Date:"
        for run in cells[0].paragraphs[0].runs:
            run.bold = True
        _shade(cells[0], "F3F5F9")


# ------------------------------------------------------------------ Word templates
def planning_memorandum():
    d = _doc("Audit Planning Memorandum", "AT-01")
    _h(d, "1. Objective and scope")
    _p(d, "Objective: {{audit_objective}}")
    _p(d, "Scope: {{audit_scope}}")
    _p(d, "Limitations and exclusions: {{audit_limitations}}")
    _h(d, "2. The entity")
    _p(d, "Principal activities: {{client_activities}}")
    _p(d, "Industry: {{client_industry}}.  Jurisdiction: {{client_jurisdiction}}.  Reporting currency: {{client_currency}}.")
    _p(d, "Bankers: {{client_bankers}}")
    _p(d, "Key people of the client:")
    _table(d, ["Name", "Role"], ["{{people.name}}", "{{people.role}}"], widths=[8, 8])
    _h(d, "3. Materiality")
    _table(d, ["Measure", "Amount"], None, [("Overall materiality", "{{materiality_overall}}"), ("Performance materiality", "{{materiality_performance}}"),
                                            ("Clearly trivial threshold", "{{materiality_trivial}}")], widths=[9, 7])
    _p(d, "Basis chosen and why (benchmark, percentage, qualitative factors):")
    d.add_paragraph("")
    _h(d, "4. Key figures from the trial balance")
    _table(d, ["Item", "Amount"], None, [("Revenue", "{{revenue}}"), ("Profit before tax", "{{profit_before_tax}}"), ("Total assets", "{{total_assets}}"),
                                         ("Current assets", "{{current_assets}}"), ("Current liabilities", "{{current_liabilities}}"),
                                         ("Gross margin (%)", "{{gross_margin}}"), ("Current ratio", "{{current_ratio}}")], widths=[9, 7])
    _h(d, "5. Matters flagged by the app's review of the trial balance")
    _table(d, ["Level", "Area", "What was found"], ["{{flags.severity}}", "{{flags.area}}", "{{flags.text}}"], widths=[2.5, 4, 10])
    _h(d, "6. Risks of material misstatement and our response")
    _p(d, "{{risks_count}} accepted risk(s), of which {{significant_risks_count}} significant or fraud risk(s).")
    _table(d, ["Ref", "Area", "Risk", "Rating", "Planned response"], ["{{risks.ref}}", "{{risks.area}}", "{{risks.description}}", "{{risks.rating}}", "{{risks.response}}"],
           widths=[1.2, 2.6, 5.5, 1.8, 5.5])
    _h(d, "7. Team, timetable and fees")
    _p(d, "Partner: {{partner_name}}.  Manager: {{manager_name}}.  Deadline: {{deadline}}.")
    _lines(d, ["Team and roles:", "Key dates (planning, interim, final fieldwork, review, sign-off):", "Use of experts, component auditors or internal audit:",
               "Other planning matters (new standards, group or related-party arrangements, going concern, subsequent events):"])
    _h(d, "Sign-off")
    _signoff(d)
    return _save(d)


def going_concern_memo():
    d = _doc("Going Concern Assessment", "AT-02")
    _h(d, "1. Indicators in the trial balance")
    _p(d, "The app's review raised these matters (see the Audit Engine). Add any others found in the audit.")
    _table(d, ["Level", "Area", "What was found"], ["{{flags.severity}}", "{{flags.area}}", "{{flags.text}}"], widths=[2.5, 4, 10])
    _h(d, "2. Key figures")
    _table(d, ["Item", "Amount"], None, [("Revenue", "{{revenue}}"), ("Profit before tax", "{{profit_before_tax}}"), ("Profit for the year", "{{profit_for_year}}"),
                                         ("Current assets", "{{current_assets}}"), ("Current liabilities", "{{current_liabilities}}"), ("Current ratio", "{{current_ratio}}"),
                                         ("Current ratio, prior year", "{{current_ratio_prior}}")], widths=[9, 7])
    _lines(d, ["3. Management's assessment: the period covered, the forecasts and cash-flow projections obtained, and how reliable they are:",
               "4. Events or conditions that may cast significant doubt (financing, covenants, supplier and customer concentration, legal or regulatory matters):",
               "5. Management's plans and whether they are feasible (cite the evidence obtained):",
               "6. Further procedures performed and evidence obtained:",
               "7. Disclosure in the financial statements:"])
    _h(d, "8. Conclusion")
    _p(d, "Tick one:   [  ] no material uncertainty    [  ] material uncertainty exists and is adequately disclosed    [  ] material uncertainty exists and is not adequately disclosed    [  ] going concern basis is not appropriate")
    d.add_paragraph("")
    _signoff(d)
    return _save(d)


def _letter(title, ref, to_lines, subject, body, table=None, closing=None, signer=None):
    d = _doc(title, ref, details=False)
    _p(d, "{{today}}")
    for line in to_lines:
        _p(d, line)
    d.add_paragraph("")
    _p(d, "Dear Sir / Madam")
    _p(d, subject, bold=True)
    for para in body:
        _p(d, para)
    if table:
        _table(d, table[0], None, table[1], widths=table[2])
    for para in (closing or []):
        _p(d, para)
    d.add_paragraph("")
    _p(d, "Yours faithfully")
    d.add_paragraph("")
    for i, line in enumerate(signer or ["{{partner_name}}", "{{firm_name}}", "{{firm_address}}"]):
        _p(d, line, bold=(i == 0))
    return _save(d)


def bank_confirmation():
    return _letter("Bank Confirmation Request", "AT-03", ["The Manager", "{{client_bankers}}"],
                   "Re: {{client_name}} - confirmation of balances and facilities as at {{period_end}}",
                   ["We are the auditors of {{client_name}}. In connection with our audit of its financial statements for the period ended {{period_end}}, and with the authority of the company (its signed authority is enclosed), "
                    "please send us direct, at the address above, the following information as at {{period_end}}:",
                    "1. The balance on every account the company holds with you (current, savings, call, foreign-currency and any account closed during the period), with the account numbers.\n"
                    "2. Loans, overdrafts, guarantees, letters of credit and other facilities: limits, amounts drawn, interest rates, repayment terms, security held and any covenants.\n"
                    "3. Any assets held by you as custodian or as security, and any right of set-off.\n"
                    "4. Signing mandates and any changes to them during the period."],
                   table=(["Account / facility", "Account number", "Currency", "Balance / amount at {{period_end}}"], [("", "", "", ""), ("", "", "", "")], [5, 4, 2.5, 5.5]),
                   closing=["Please reply directly to us, and mark the envelope 'Audit confirmation'. A reply by the date shown on our request would be appreciated. Thank you for your assistance."])


def debtor_confirmation():
    return _letter("Debtor Confirmation Request", "AT-04", ["[Customer name and address]"],
                   "Re: {{client_name}} - confirmation of your account as at {{period_end}}",
                   ["Our auditors, {{firm_name}}, are auditing the financial statements of {{client_name}} for the period ended {{period_end}} and have asked us to ask you to confirm the balance of your account with us.",
                    "Our records show that at {{period_end}} you owed us:"],
                   table=(["Customer account", "Amount owing at {{period_end}}", "Currency"], [("", "", "")], [7, 6, 3]),
                   closing=["Please confirm below whether this agrees with your records and return this letter DIRECTLY to {{firm_name}}, {{firm_address}}, not to us. If it does not agree, please show the amount and give details of the difference.",
                            "[  ] The balance agrees.      [  ] The balance does not agree. Our records show: ____________    Reason: ____________________________",
                            "Customer's reply - signed: ________________    Name and position: ________________    Date: ____________    Company stamp: "],
                   signer=["[Authorised signatory]", "{{client_name}}"])


def creditor_confirmation():
    return _letter("Supplier Statement Request", "AT-05", ["[Supplier name and address]"],
                   "Re: {{client_name}} - statement of account as at {{period_end}}",
                   ["We are the auditors of {{client_name}}. For our audit of its financial statements for the period ended {{period_end}}, please send us DIRECTLY a statement of the account of {{client_name}} with you as at {{period_end}}, "
                    "showing the balance owing, any amounts in dispute, any goods or services invoiced but not yet delivered or received, and any security or guarantee you hold.",
                    "Please also confirm the main terms of supply (credit period and any discount) and any purchase commitments outstanding at that date."],
                   closing=["Please address your reply to {{firm_name}} at the address above, marked 'Audit confirmation'. Thank you for your assistance."])


def legal_confirmation():
    return _letter("Legal Confirmation Request", "AT-06", ["[Name of legal advisers and address]"],
                   "Re: {{client_name}} - information for the audit for the period ended {{period_end}}",
                   ["We are the auditors of {{client_name}}. With the authority of the company, please give us direct, at the address above, information on the following matters as at {{period_end}} and up to the date of your reply:",
                    "1. Litigation, claims and assessments pending or threatened against the company, with your assessment of the likely outcome and the amount involved.\n"
                    "2. Contingent liabilities, and unasserted claims you have been asked to advise on.\n"
                    "3. Fees outstanding to you at {{period_end}}.\n"
                    "4. Title deeds, share certificates, wills or other documents of the company that you hold, and any security registered over its assets."],
                   closing=["The company's signed authority is enclosed. If you are unable to reply on any matter because of professional confidentiality, please say so in your reply. Thank you for your assistance."])


def completion_memorandum():
    d = _doc("Audit Completion Memorandum", "AT-08")
    _h(d, "1. Summary of the engagement")
    _p(d, "Objective: {{audit_objective}}")
    _p(d, "Scope: {{audit_scope}}")
    _h(d, "2. Risks and the work done on them")
    _p(d, "{{risks_count}} accepted risk(s); {{procedures_done}} of {{procedures_count}} planned procedure(s) completed.")
    _table(d, ["Ref", "Area", "Risk", "Rating"], ["{{risks.ref}}", "{{risks.area}}", "{{risks.description}}", "{{risks.rating}}"], widths=[1.4, 3.5, 9, 2.1])
    _table(d, ["Ref", "Procedure", "Status", "Conclusion", "Done by", "Reviewed by"],
           ["{{procedures.ref}}", "{{procedures.procedure}}", "{{procedures.status}}", "{{procedures.conclusion}}", "{{procedures.prepared_by}}", "{{procedures.reviewed_by}}"],
           widths=[1.4, 6.5, 2, 2.8, 2, 2])
    _lines(d, ["3. Significant matters arising and how they were resolved:",
               "4. Summary of unadjusted misstatements (attach AT-07) and whether they are material alone or together with {{materiality_overall}} overall materiality:",
               "5. Going concern (refer to AT-02):",
               "6. Subsequent events reviewed up to the date of the report:",
               "7. Written representations obtained, related parties and laws and regulations:",
               "8. Communication with those charged with governance (matters to report, deficiencies in internal control, independence):"])
    _h(d, "9. Overall conclusion and recommended opinion")
    _p(d, "Tick one:   [  ] unmodified    [  ] qualified    [  ] adverse    [  ] disclaimer       Emphasis of matter / other matter:  [  ] none   [  ] yes (describe)")
    d.add_paragraph("")
    _p(d, "Basis for the opinion:")
    d.add_paragraph("")
    _signoff(d)
    return _save(d)


# ------------------------------------------------------------------ Excel templates
def _xl_base(title, ref, sheet="Working paper"):
    import openpyxl
    from openpyxl.styles import Font
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    ws["A1"] = title
    ws["A1"].font = Font(name="Georgia", size=16, bold=True, color=_NAVY)
    ws["A2"] = f"{{{{client_name}}}}  |  {{{{engagement_title}}}}  |  Period end {{{{period_end}}}}  |  Ref. {ref}"
    ws["A2"].font = Font(color="666666")
    ws["A3"] = "Prepared by {{prepared_by}} on {{today}}"
    ws["A3"].font = Font(color="666666")
    return wb, ws


def _xl_header(ws, row, headers, widths):
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    for c, (h, w) in enumerate(zip(headers, widths), start=1):
        cell = ws.cell(row=row, column=c, value=h)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=_NAVY)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(c)].width = w


def _xl_save(wb):
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def _xl_style_row(ws, row, ncols, money_cols=(), wrap_cols=()):
    from openpyxl.styles import Alignment, Border, Side
    thin = Side(style="thin", color="C8CDD6")
    for c in range(1, ncols + 1):
        cell = ws.cell(row=row, column=c)
        cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)
        if c in money_cols:
            cell.number_format = "#,##0;(#,##0)"
        cell.alignment = Alignment(wrap_text=c in wrap_cols, vertical="top")


def lead_schedule():
    from openpyxl.styles import Font
    wb, ws = _xl_base("Lead schedule - trial balance by account", "AT-10", "Lead schedule")
    ws["A4"] = "Performance materiality"
    ws["A4"].font = Font(bold=True)
    ws["C4"] = "{{materiality_performance}}"
    ws["C4"].number_format = "#,##0"
    _xl_header(ws, 6, ["Code", "Account", "Statement line", "Balance (Dr + / Cr -)", "Prior year", "Movement", "Movement %", "Audit adjustments", "Final balance", "Flag", "Tick-mark", "Comment"],
               [10, 36, 26, 16, 16, 16, 11, 16, 16, 13, 10, 34])
    ws["A7"], ws["B7"], ws["C7"], ws["D7"], ws["E7"] = "{{tb.code}}", "{{tb.account}}", "{{tb.category}}", "{{tb.net}}", "{{tb.prior_net}}"
    ws["F7"], ws["G7"], ws["H7"], ws["I7"] = "=D7-E7", '=IF(E7=0,"",F7/ABS(E7))', 0, "=D7+H7"
    ws["J7"] = '=IF(AND(ISNUMBER($C$4),ABS(F7)>=$C$4),"Investigate","")'
    _xl_style_row(ws, 7, 12, money_cols=(4, 5, 6, 8, 9), wrap_cols=(2, 3, 12))
    ws["G7"].number_format = "0.0%"
    ws["B8"] = "Total"
    ws["B8"].font = Font(bold=True)
    for col in "DEFHI":
        ws[f"{col}8"] = f"=SUM({col}7:{col}7)"
        ws[f"{col}8"].font = Font(bold=True)
        ws[f"{col}8"].number_format = "#,##0;(#,##0)"
    ws["B10"] = "The balances add up to nil when the trial balance balances. Debit balances are positive, credit balances negative. Enter audit adjustments in column H."
    ws["B10"].font = Font(italic=True, color="666666")
    ws.freeze_panes = "C7"
    return _xl_save(wb)


def misstatements_summary():
    from openpyxl.styles import Font
    wb, ws = _xl_base("Summary of unadjusted misstatements", "AT-07", "Misstatements")
    ws["A4"], ws["C4"] = "Overall materiality", "{{materiality_overall}}"
    ws["A5"], ws["C5"] = "Performance materiality", "{{materiality_performance}}"
    ws["E4"], ws["G4"] = "Clearly trivial", "{{materiality_trivial}}"
    for a in ("A4", "A5", "E4"):
        ws[a].font = Font(bold=True)
    for a in ("C4", "C5", "G4"):
        ws[a].number_format = "#,##0"
    _xl_header(ws, 7, ["Ref", "Description of the misstatement", "Account", "Debit", "Credit", "Effect on profit (+ increase / - decrease)", "Effect on net assets", "Factual / judgemental / projected", "Management's response"],
               [8, 44, 28, 14, 14, 20, 18, 20, 34])
    for r in range(8, 18):
        _xl_style_row(ws, r, 9, money_cols=(4, 5, 6, 7), wrap_cols=(2, 3, 9))
    ws["B18"] = "Total"
    ws["B18"].font = Font(bold=True)
    for col in "DEFG":
        ws[f"{col}18"] = f"=SUM({col}8:{col}17)"
        ws[f"{col}18"].font = Font(bold=True)
        ws[f"{col}18"].number_format = "#,##0;(#,##0)"
    ws["B20"] = "Total effect on profit compared with overall materiality"
    ws["F20"] = '=IF(NOT(ISNUMBER($C$4)),"",IF(ABS(F18)>=$C$4,"Exceeds materiality","Below materiality"))'
    ws["B21"] = "Total effect on net assets compared with overall materiality"
    ws["F21"] = '=IF(NOT(ISNUMBER($C$4)),"",IF(ABS(G18)>=$C$4,"Exceeds materiality","Below materiality"))'
    ws["B23"] = "Misstatements below the clearly trivial threshold need not be listed. Consider qualitative factors as well as the amounts."
    ws["B23"].font = Font(italic=True, color="666666")
    return _xl_save(wb)


def audit_plan_tracker():
    from openpyxl.styles import Font
    wb, ws = _xl_base("Audit plan and procedures tracker", "AT-09", "Summary")
    ws["A5"], ws["B5"] = "Accepted risks", "{{risks_count}}"
    ws["A6"], ws["B6"] = "Planned procedures", "{{procedures_count}}"
    ws["A7"], ws["B7"] = "Procedures done", '=COUNTIF(Procedures!J:J,"Done")'
    ws["A8"], ws["B8"] = "Progress", '=IF(OR(B6="",B6=0),0,B7/B6)'
    ws["B8"].number_format = "0%"
    for a in ("A5", "A6", "A7", "A8"):
        ws[a].font = Font(bold=True)
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 14
    rk = wb.create_sheet("Risks")
    rk["A1"] = "Risk register"
    rk["A1"].font = Font(name="Georgia", size=14, bold=True, color=_NAVY)
    _xl_header(rk, 5, ["Ref", "Area", "Risk", "Assertions", "Type", "L", "I", "Score", "Rating", "Planned response"], [7, 24, 50, 24, 14, 5, 5, 8, 10, 56])
    rk["A6"], rk["B6"], rk["C6"], rk["D6"], rk["E6"] = "{{risks.ref}}", "{{risks.area}}", "{{risks.description}}", "{{risks.assertions}}", "{{risks.type}}"
    rk["F6"], rk["G6"], rk["H6"], rk["I6"], rk["J6"] = "{{risks.likelihood}}", "{{risks.impact}}", "=F6*G6", '=IF(H6>=15,"High",IF(H6>=8,"Medium","Low"))', "{{risks.response}}"
    _xl_style_row(rk, 6, 10, wrap_cols=(2, 3, 4, 10))
    pr = wb.create_sheet("Procedures")
    pr["A1"] = "Planned procedures"
    pr["A1"].font = Font(name="Georgia", size=14, bold=True, color=_NAVY)
    _xl_header(pr, 5, ["Ref", "Area", "Procedure", "Kind", "Sample", "Assigned to", "Due", "WP ref", "Conclusion", "Status", "Done"],
               [8, 24, 60, 18, 8, 16, 12, 10, 24, 12, 7])
    for col, tok in zip("ABCDEFGHIJ", ("ref", "area", "procedure", "kind", "sample", "assigned_to", "due", "wp_ref", "conclusion", "status")):
        pr[f"{col}6"] = "{{procedures." + tok + "}}"
    pr["K6"] = '=IF(J6="Done",1,0)'
    _xl_style_row(pr, 6, 11, wrap_cols=(2, 3, 9))
    return _xl_save(wb)


# ------------------------------------------------------------------ the library
# (reference, title, description, builder, extension)
LIBRARY = [
    ("AT-01", "Audit planning memorandum", "Objective and scope, materiality, key figures, flags and the risk register with responses, filled in from the Audit Engine.", planning_memorandum, "docx"),
    ("AT-02", "Going concern assessment", "Indicators from the app's review, key ratios and the assessment steps, with a conclusion to tick.", going_concern_memo, "docx"),
    ("AT-03", "Bank confirmation request", "Letter to the client's bankers asking for balances, facilities, security and mandates at the period end.", bank_confirmation, "docx"),
    ("AT-04", "Debtor confirmation request", "Positive confirmation letter to a customer, to be returned direct to the firm.", debtor_confirmation, "docx"),
    ("AT-05", "Supplier statement request", "Letter asking a supplier for a statement of the account at the period end.", creditor_confirmation, "docx"),
    ("AT-06", "Legal confirmation request", "Letter to the client's legal advisers on litigation, claims, fees and documents held.", legal_confirmation, "docx"),
    ("AT-07", "Summary of unadjusted misstatements", "Excel schedule of misstatements with totals checked against overall materiality.", misstatements_summary, "xlsx"),
    ("AT-08", "Audit completion memorandum", "Risks and the work done on them (from the plan), matters to conclude on, overall conclusion and recommended opinion.", completion_memorandum, "docx"),
    ("AT-09", "Audit plan and procedures tracker", "Excel risk register and planned procedures, one row each, with progress by formula.", audit_plan_tracker, "xlsx"),
    ("AT-10", "Lead schedule by account", "Excel trial balance by account with prior year, movement, adjustments, final balance and a flag against performance materiality.", lead_schedule, "xlsx"),
]
ENG_TYPE = "Audit"


def _tpl_dir():
    from config import Config
    from models import template_folder
    directory = os.path.join(Config.DOCUMENT_TEMPLATES_DATA_DIR, template_folder(ENG_TYPE))
    os.makedirs(directory, exist_ok=True)
    return directory


def install_library(user_id=None):
    """Adds every ready-made template that is not in the library yet. Returns (added titles, skipped titles)."""
    from models import DocumentTemplate
    added, skipped = [], []
    for i, (ref, title, desc, build, ext) in enumerate(LIBRARY):
        exists = DocumentTemplate.query.filter_by(type=ENG_TYPE, ref_code=ref).first() or DocumentTemplate.query.filter_by(type=ENG_TYPE, title=title).first()
        if exists:
            skipped.append(title)
            continue
        tpl = DocumentTemplate(type=ENG_TYPE, ref_code=ref, title=title, description=desc, filename="pending", order=50 + i, updated_by_id=user_id)
        db.session.add(tpl)
        db.session.flush()
        stored = f"tpl{tpl.id}_{ref}_{title.replace(' ', '_').replace('/', '-')}.{ext}"
        with open(os.path.join(_tpl_dir(), stored), "wb") as fh:
            fh.write(build().getvalue())
        tpl.filename = stored
        added.append(title)
    db.session.commit()
    return added, skipped


@wptpl_bp.route("/install-ready-made", methods=["POST"])
@login_required
def install_ready_made():
    return _install()


def _install():
    from flask import abort
    from models import user_has_permission
    if not user_has_permission(current_user, "manage_document_templates"):
        abort(403)
    added, skipped = install_library(current_user.id)
    if added:
        flash(f"{len(added)} ready-made audit template(s) added: " + ", ".join(added) + ("." if not skipped else f". Already in the library: {len(skipped)}."), "success")
    else:
        flash("All the ready-made audit templates are already in the library.", "info")
    return redirect(url_for("doc_templates.list_templates"))
