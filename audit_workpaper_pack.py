"""Audit Vault -> a Working Paper Pack in Excel, laid out like the firm's Heron workbook. No AI - the app builds it from the Vault.

Sheets:
  Index          the engagement, the basis of the pack, a live summary (formulas), every working paper with its term of reference, purpose and
                 status, the tick-mark conventions and the sign-off block.
  A Programme    each item of the audit objective and scope with the evidence on file, the working papers that hold it, the procedures the
                 firm's Filing Index names for those sections, and whether the item is covered.
  B Sources      the source register: every document filed (E-ref, supplier, dates, pages, whether it was read, scope result, working paper).
  C1, C2 ...     one working paper for each Filing Index section that has evidence: the documents with the dates, figures and reference numbers
                 found in them, the figures that appear in more than one document, the procedures for the section, observations the app made
                 itself, and a box for the preparer's reading of the result.
  G Issues       the issues register (findings, terms, authority, the documents each rests on).
  H Requests     the requests for documents, with status.
  I Exceptions   what the app found wrong or missing (scope items without a document, unreadable files, duplicates, documents outside the period,
                 findings without evidence, open requests) for the team to clear or carry to the report.
  J Cross-check  every figure found in more than one document, with the documents and their categories (an invoice amount that is also on a bank statement).

Figures, dates and references are transcribed from the documents by pattern (blue = input from source, per source and unverified); totals are
formulas. Nothing in the pack is a finding until the auditor has corroborated it; the preparer completes the reading of each result.
"""
import io
import re
from datetime import date, datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

import audit_evidence_report as rep

KIND = "audit_workpaper_pack"
REFERENCE = "N0101"
FILE_STEM = "Audit_Working_Paper_Pack"

NAVY, GOLD, BAND, GREY = "1F2A44", "C9A227", "FBF3D5", "7F7F7F"
F = "Arial"
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
INPUT_FILL = PatternFill("solid", fgColor="FFFFE5")
MAX_CROSS = 400
_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _v(x):
    return _BAD.sub("", x) if isinstance(x, str) else x


class _Sheet:
    """Small helper: writes the firm's standard head block, section bands, tables and notes, tracking the row."""

    def __init__(self, wb, title, ref, heading, subtitle, ncols, widths, ctx, first=False):
        self.ws = wb.active if first else wb.create_sheet()
        self.ws.title = title[:31]
        self.ncols, self.row, self.ctx = ncols, 1, ctx
        ws = self.ws
        ws.sheet_view.showGridLines = False
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        self._line(f"NEVERLANK CHARTERED ACCOUNTANTS  |  {ctx['client']}  |  {ctx['engagement']}", size=8, colour=GREY)
        self._line(heading, size=14, bold=True, colour=NAVY)
        if subtitle:
            self._line(subtitle, size=9, colour="595959", wrap=True, height=max(15, 13 * (1 + len(subtitle) // (sum(widths) * 1.05))))
        self._line(f"WP ref: {ref}   |   Status: DRAFT   |   Prepared: ____ / ____  Reviewed: ____ / ____   |   Date opened: {ctx['opened']}", size=8, colour=GREY)
        self.row += 1
        self.head_end = self.row

    def _line(self, text, size=9, bold=False, colour=None, wrap=False, height=None):
        c = self.ws.cell(self.row, 1, _v(text))
        c.font = Font(name=F, size=size, bold=bold, color=colour)
        if wrap:
            self.ws.merge_cells(start_row=self.row, start_column=1, end_row=self.row, end_column=self.ncols)
            c.alignment = Alignment(wrap_text=True, vertical="top")
            if height:
                self.ws.row_dimensions[self.row].height = min(height, 200)
        self.row += 1

    def band(self, text):
        ws = self.ws
        ws.merge_cells(start_row=self.row, start_column=1, end_row=self.row, end_column=self.ncols)
        c = ws.cell(self.row, 1, _v(text))
        c.font, c.fill = Font(name=F, size=10, bold=True, color=NAVY), PatternFill("solid", fgColor=BAND)
        self.row += 1

    def table(self, headers, rows, *, inputs=(), numeric=(), formats=None, totals=None, heights=True):
        """rows: list of lists. inputs: column indexes (0-based) transcribed from sources (blue). totals: {col_index: 'sum'|'count'|'counta'|text}.
        Returns (first_data_row, last_data_row)."""
        ws = self.ws
        for i, h in enumerate(headers, 1):
            c = ws.cell(self.row, i, h)
            c.font, c.fill, c.border = Font(name=F, size=9, bold=True, color="FFFFFF"), PatternFill("solid", fgColor=NAVY), BORDER
            c.alignment = Alignment(wrap_text=True, vertical="center")
        hdr = self.row
        self.row += 1
        first = self.row
        for r in rows:
            longest = 1
            for i, val in enumerate(r, 1):
                c = ws.cell(self.row, i, _v(val))
                c.font = Font(name=F, size=9, color="0000FF" if (i - 1) in inputs and val not in (None, "") else None)
                c.border, c.alignment = BORDER, Alignment(wrap_text=True, vertical="top", horizontal="right" if (i - 1) in numeric else None)
                if formats and (i - 1) in formats and isinstance(val, (int, float)):
                    c.number_format = formats[i - 1]
                if isinstance(val, str) and not val.startswith("="):
                    width = ws.column_dimensions[get_column_letter(i)].width or 12
                    longest = max(longest, sum(1 + len(p) // max(int(width * 1.1), 1) for p in val.split("\n")))
            if heights and longest > 1:
                ws.row_dimensions[self.row].height = min(12.5 * longest, 190)
            self.row += 1
        last = self.row - 1
        if totals and rows:
            for i in range(1, len(headers) + 1):
                c = ws.cell(self.row, i)
                c.border, c.font = BORDER, Font(name=F, size=9, bold=True)
            ws.cell(self.row, 1, "Total")
            for ci, kind in totals.items():
                col = get_column_letter(ci + 1)
                if kind == "sum":
                    ws.cell(self.row, ci + 1, f"=SUM({col}{first}:{col}{last})").number_format = "#,##0.00"
                elif kind == "count":
                    ws.cell(self.row, ci + 1, f"=COUNT({col}{first}:{col}{last})")
                elif kind == "counta":
                    ws.cell(self.row, ci + 1, f"=COUNTA({col}{first}:{col}{last})")
                else:
                    ws.cell(self.row, ci + 1, kind)
                ws.cell(self.row, ci + 1).alignment = Alignment(horizontal="right" if kind in ("sum", "count", "counta") else None, wrap_text=True, vertical="top")
            self.row += 1
        if not rows:
            ws.cell(self.row, 1, "None.").font = Font(name=F, size=9, italic=True, color=GREY)
            self.row += 1
        self.row += 1
        if hdr == self.head_end:
            ws.freeze_panes = ws.cell(hdr + 1, 1)
        return first, last

    def note(self, text, bold_lead=None, height=None):
        ws = self.ws
        ws.merge_cells(start_row=self.row, start_column=1, end_row=self.row, end_column=self.ncols)
        c = ws.cell(self.row, 1, _v((bold_lead + " " if bold_lead else "") + text))
        c.font, c.alignment = Font(name=F, size=9), Alignment(wrap_text=True, vertical="top")
        width = sum((ws.column_dimensions[get_column_letter(i)].width or 12) for i in range(1, self.ncols + 1))
        ws.row_dimensions[self.row].height = height or min(200, 12.5 * (1 + len(text) // int(width * 1.05)) + 4)
        self.row += 2

    def box(self, label, lines=5, text=None):
        """A bordered box for the preparer to write in; `text` (a reading already written or drafted) goes in the box under its label."""
        ws = self.ws
        ws.merge_cells(start_row=self.row, start_column=1, end_row=self.row, end_column=self.ncols)
        c = ws.cell(self.row, 1, _v(label + ("\n\n" + text if text else "")))
        c.font, c.fill, c.alignment = Font(name=F, size=9, italic=not text, color=GREY if not text else None), INPUT_FILL, Alignment(wrap_text=True, vertical="top")
        if text:
            width = sum((ws.column_dimensions[get_column_letter(i)].width or 12) for i in range(1, self.ncols + 1))
            lines = max(lines, 3 + sum(1 + len(p) // int(width * 1.0) for p in (label + "\n\n" + text).split("\n")))
        for col in range(1, self.ncols + 1):
            ws.cell(self.row, col).border = BORDER
            ws.cell(self.row, col).fill = INPUT_FILL
        ws.row_dimensions[self.row].height = min(13 * lines, 400)
        self.row += 2


# ------------------------------------------------------------------------------------------------------------------ data
def _item_label(text, n):
    m = re.match(r"\s*\(?([a-zA-Z]|\d{1,2})[\).:]\s", text or "")
    return f"({m.group(1).lower()})" if m else f"S{n}"


def _crosscheck(data):
    """Figures found in two or more documents: [{'amount','cur','docs':[row,...],'cats':[...]}] ordered by how many categories they cross.
    Matched on the number itself: a figure with a currency beside it in one document and none in another is still the same figure."""
    by = {}
    for s in data["sections"]:
        for d in s["docs"]:
            for a in (d["facts"] or {}).get("amounts", []):
                cur, _, num = a.rpartition(" ")
                by.setdefault(num, {"curs": set(), "docs": {}})
                if cur:
                    by[num]["curs"].add(cur)
                by[num]["docs"][d["ref"]] = d
    out = []
    for num, e in by.items():
        uniq = e["docs"]
        if not 2 <= len(uniq) <= 8:
            continue
        cats = sorted({d["category"] or "Other" for d in uniq.values()})
        wps = sorted({d["code"] for d in uniq.values()})
        out.append({"key": num, "amount": float(num), "cur": " / ".join(sorted(e["curs"])), "docs": sorted(uniq.values(), key=lambda x: x["ref"]), "cats": cats, "wps": wps})
    out.sort(key=lambda x: (-len(x["cats"]), -len(x["docs"]), -x["amount"]))
    return out[:MAX_CROSS]


def _exceptions(engagement, data):
    """What the app itself found wrong or missing: [(wp, observation, action, status)]."""
    rows = []
    if data["has_scope"]:
        for i in data["gaps"]:
            rows.append(("A", f"No document on file covers: {i['text'][:240]}", "Request the document from the client, or record a limitation.", "Open"))
    else:
        rows.append(("A", "No audit objective or scope has been written on the Overview tab, so coverage of the scope cannot be tested.", "Write the objective and scope.", "Open"))
    for d in data["problems"]:
        rows.append(("B", f"{d['ref']} {d['file']}: {d['error'] or d['read']}", "Obtain a readable copy, or read it by hand and record what it shows.", "Open"))
    seen = {}
    for s in data["sections"]:
        for d in s["docs"]:
            if d["sha"]:
                seen.setdefault(d["sha"], []).append(d)
    for docs in seen.values():
        if len(docs) > 1:
            rows.append(("B", "Identical files filed more than once: " + ", ".join(d["ref"] for d in docs) + f" ({docs[0]['file']}).", "Keep one; reference the others to it.", "Open"))
    for s in data["sections"]:
        for d in s["docs"]:
            if d["scope_warning"]:
                rows.append((s["wpref"], f"{d['ref']} {d['file']}: {d['scope_warning']}", "Confirm the period before relying on it.", "Open"))
            if d["scope"] == "excluded":
                rows.append((s["wpref"], f"{d['ref']} {d['file']} matches an item excluded from the scope.", "Confirm whether it is needed at all.", "Open"))
    for i in data["issues_without_evidence"]:
        rows.append(("G", f"Finding {i['ref']} has no document linked: {i['title']}", "Link the document it rests on, or withdraw it.", "Open"))
    for r in data["open_requests"]:
        rows.append(("H", f"Request {r['seq']} still open" + (f" ({r['to']})" if r["to"] else "") + f": {r['text'][:200]}", "Chase; record a limitation if no reply.", "Open"))
    if data["unplaced"]:
        rows.append(("B", f"{data['unplaced']} document(s) are not yet placed in a working paper section.", "Place them on the document's page.", "Open"))
    return rows


def _context(engagement, data):
    import brand_docs as brand
    client = engagement.client.name if getattr(engagement, "client", None) else ""
    title = getattr(engagement, "title", "") or getattr(engagement, "type", "") or "Audit"
    brief = None
    try:
        from engagement_brief import EngagementBrief
        brief = EngagementBrief.query.filter_by(engagement_id=engagement.id).first()
    except Exception:
        pass
    return {"client": client, "engagement": title, "opened": date.today().strftime("%d %b %Y"), "brief": brief,
            "partner": f"{getattr(brand, 'MP_NAME', 'Petros Piki')} {getattr(brand, 'MP_CREDENTIALS', '')}".strip(), "ref": f"NCA/{engagement.id}/{date.today().year}"}


# ------------------------------------------------------------------------------------------------------------------ the workbook
def build_pack(engagement, data=None):
    """The Working Paper Pack as an .xlsx in the firm's layout. Returns a BytesIO."""
    from models import AuditIssue, AuditRequest, REQUEST_STATUS_LABELS
    data = data or rep.collect(engagement)
    ctx = _context(engagement, data)
    contents = rep.section_contents()
    labels = rep.section_labels()
    wb = Workbook()
    for n, s in enumerate([s for s in data["sections"]], 1):
        s["wpref"] = f"C{n}"
    cross = _crosscheck(data)
    cross_by_ref = {}
    for c in cross:
        for d in c["docs"]:
            cross_by_ref.setdefault(d["ref"], []).append(c)
    exc = _exceptions(engagement, data)
    import audit_reading
    readings = audit_reading.readings_by_code(engagement.id)

    # ---- Index (built last for the counts; created first so it is the first tab)
    idx = _Sheet(wb, "Index", "Index", f"AUDIT WORKPAPERS: {ctx['client'].upper()}", None, 5, [10, 40, 18, 62, 14], ctx, first=True)
    ws = idx.ws
    ws["A2"].font = Font(name=F, size=16, bold=True, color=NAVY)
    ws["A1"].font = Font(name=F, size=9, bold=True, color=GOLD)
    ws["A1"].value = "NEVERLANK CHARTERED ACCOUNTANTS"
    ws["A3"].value = f"{ctx['engagement']}" + (f" ({engagement.period_start.strftime('%d %b %Y')} to {engagement.period_end.strftime('%d %b %Y')})" if getattr(engagement, "period_start", None) and getattr(engagement, "period_end", None) else "")
    ws["A3"].font = Font(name=F, size=9)
    ws["A4"].value = f"Engagement partner: {ctx['partner']}   |   Our ref: {ctx['ref']}   |   Status: DRAFT, generated {data['generated_at'].strftime('%d %b %Y %H:%M')} from the Audit Vault"
    ws["A4"].font = Font(name=F, size=9)
    idx.row = 6
    limits = (ctx["brief"].limitations or "").strip() if ctx["brief"] is not None else ""
    objective = (ctx["brief"].objective or "").strip() if ctx["brief"] is not None else ""
    basis = (f"Basis of these workpapers. They are built from the {data['total']} documents filed in the Audit Vault for this engagement. None of them is audit evidence "
             "in itself: every figure, date and reference is carried as \"per source, unverified\" (blue) until it has been agreed to Company records, bank statements and "
             "third-party confirmations. The pack is refreshed automatically as documents are read; the preparer completes the reading of each result and the review "
             "sign-off. Nothing here is a finding until it has been corroborated and put to the parties." + (f" Objective: {objective[:400]}" if objective else "")
             + (f" Limitations: {limits[:400]}" if limits else ""))
    idx.note(basis, height=92)
    summary_row = idx.row
    idx.row += 9          # the summary block is filled below once the Sources sheet rows are known
    wp_rows = [["A", "Scope and audit programme", "All", "Each item of the objective and scope against the evidence on file", "Draft"],
               ["B", "Source register and reliance", "All", f"{data['total']} documents filed, with what was read and where each sits", "Draft"]]
    for s in data["sections"]:
        figs = sum(1 for d in s["docs"] for c in cross_by_ref.get(d["ref"], []))
        unread = sum(1 for d in s["docs"] if d["status"] != "extracted")
        wp_rows.append([s["wpref"], f"{s['code']} {s['label']}", "", f"{len(s['docs'])} document(s), {s['read']} read; {figs} figure(s) also found in other documents" + (f"; {unread} not read" if unread else ""),
                        "Open" if unread else "Draft"])
    wp_rows += [["G", "Issues register", "All", "Findings, terms of reference and the documents each rests on", "Draft"],
                ["H", "Evidence requests", "All", f"{len(data['open_requests'])} open", "Draft"],
                ["I", "Exceptions and observations log", "All", f"{len(exc)} matter(s) noted by the app", "Open" if exc else "Draft"],
                ["J", "Cross-check of figures", "All", f"{len(cross)} figure(s) found in more than one document", "Draft"]]
    # term of reference per section: the scope items its documents matched
    labels_of_items = {i["text"][:300]: _item_label(i["text"], n) for n, i in enumerate(data["items"], 1)}
    for r in wp_rows:
        if r[0].startswith("C"):
            s = next(x for x in data["sections"] if x["wpref"] == r[0])
            hits = set()
            for d in s["docs"]:
                if d["scope_top"] and d["scope"] in ("in_scope", "related"):
                    for k, lab in labels_of_items.items():
                        if k.startswith(d["scope_top"][:150]):
                            hits.add(lab)
            r[2] = " ".join(sorted(hits)) or "-"
    idx_first, _ = idx.table(["WP ref", "Title", "Term of reference", "Purpose", "Status"], wp_rows)
    idx.band("Tickmarks and conventions")
    for t in ["Blue text = transcribed from the source documents by the app (dates, figures, reference numbers). All totals are formulas.",
              "\"Per source\" = as it appears in the supplied files, not verified.",
              "Currency is shown as found; do not add across currencies. A figure with no currency shown had none beside it in the document.",
              "Open items are listed on tab I and tab H. Relevance, section and conclusions remain the auditor's judgement; the app matches words, not meaning."]:
        idx.note(t, height=16)
    idx.band("Sign-off")
    idx.table(["Role", "Name", "Initials", "Comment", "Date"], [["Preparer", "Neverlank audit team", "", "", ""], ["Manager review", "", "", "", ""], ["Engagement partner", ctx["partner"], "", "", ""]])

    # ---- A Programme
    a = _Sheet(wb, "A Programme", "A", "A. Scope and audit programme", "Each item of the audit objective and scope (Overview tab), with the evidence on file and where it is held", 7,
               [8, 46, 20, 30, 44, 16, 12], ctx)
    rows = []
    sec_of_ref = {d["ref"]: s for s in data["sections"] for d in s["docs"]}
    for n, it in enumerate(data["items"], 1):
        refs = it["full"] + it["partly"]
        wps = sorted({sec_of_ref[r]["wpref"] for r in refs if r in sec_of_ref})
        procs = []
        for r in refs:
            code = sec_of_ref[r]["code"] if r in sec_of_ref else None
            if code and contents.get(code) and contents[code] not in procs:
                procs.append(contents[code])
        state = {"covered": "Covered", "partly": "Partly", "gap": "No document yet"}[it["state"]]
        rows.append([_item_label(it["text"], n), it["text"][:600], it["source"],
                     ("Inspect: " + "; ".join(procs[:2])) if procs else "Obtain the documents that cover this item",
                     ", ".join(it["full"][:15]) + (f" (+{len(it['full']) - 15})" if len(it["full"]) > 15 else "") + (("\nPossibly related: " + ", ".join(it["partly"][:10])) if it["partly"] else ""),
                     " ".join(wps), state])
    if not rows:
        a.note("No audit objective or scope has been written on the engagement's Overview tab, so there is nothing to test the evidence against yet.")
    a.table(["Ref", "Objective / scope item", "Source", "Principal procedures", "Evidence on file", "WP", "Status"], rows)

    # ---- B Sources
    b = _Sheet(wb, "B Sources", "B", "B. Source register and reliance", "Every document filed in the Audit Vault. Reliance is for the preparer to complete once the document is agreed to an independent source.", 11,
               [9, 34, 22, 12, 16, 7, 14, 16, 9, 22, 30], ctx)
    docs = [d for s in data["sections"] for d in s["docs"]]
    docs.sort(key=lambda d: d["ref"])
    wpref_of = {d["ref"]: sec_of_ref[d["ref"]]["wpref"] for d in docs}
    src_rows = [[d["ref"], d["title"] or d["file"], d["supplied_by"], d["received"], d["category"], d["pages"] or "", d["read"], d["scope_label"], wpref_of[d["ref"]],
                 "", d["error"] or (d["notes"][:200] if d["notes"] else "")] for d in docs]
    b_first, b_last = b.table(["Ref", "Document", "Supplied by", "Received", "Category", "Pages", "Read", "Scope", "WP", "Reliance", "Note"], src_rows, numeric=(5,), totals={0: "counta", 5: "sum"})
    for r in range(b_first, b_last + 1):
        b.ws.cell(r, 10).fill = INPUT_FILL

    # summary block on the Index, as formulas over B Sources
    rng = lambda col: f"'B Sources'!{col}{b_first}:{col}{max(b_last, b_first)}"
    r0 = summary_row
    idx.ws.cell(r0, 1, "Summary (live)").font = Font(name=F, size=10, bold=True, color=NAVY)
    summ = [("Documents filed", f"=COUNTA({rng('A')})"), ("Read (text available)", f"=COUNTIF({rng('G')},\"Read\")"),
            ("Waiting to be read", f"=COUNTIF({rng('G')},\"Waiting to be read\")"),
            ("In scope", f"=COUNTIF({rng('H')},\"In scope\")"), ("Possibly related", f"=COUNTIF({rng('H')},\"Possibly related\")"),
            ("No link to scope found", f"=COUNTIF({rng('H')},\"No link to scope found\")"), ("Pages in the file", f"=SUM({rng('F')})"),
            ("Scope items with no document", len(data["gaps"]) if data["has_scope"] else "No scope written")]
    for i, (k, f) in enumerate(summ, 1):
        idx.ws.cell(r0 + i, 2, k).font = Font(name=F, size=9)
        c = idx.ws.cell(r0 + i, 3, f)
        c.font, c.alignment = Font(name=F, size=9, bold=True), Alignment(horizontal="right")

    # ---- C: one working paper per section
    for s in data["sections"]:
        sheet_name = f"{s['wpref']} {s['label']}"
        sheet_name = re.sub(r"\s+", " ", re.sub(r"[\[\]:*?/\\]", "", sheet_name))
        w = _Sheet(wb, sheet_name, s["wpref"], f"{s['wpref']}. {s['code']} {s['label']}",
                   f"Sources: {len(s['docs'])} document(s) filed in the Audit Vault ({s['docs'][0]['ref']} to {s['docs'][-1]['ref']}). Per source, unverified."
                   + (f" The firm's Filing Index lists for this section: {contents[s['code']]}" if contents.get(s["code"]) else ""), 13,
                   [8, 32, 16, 10, 7, 9, 12, 12, 12, 16, 22, 40, 10], ctx)
        w.band("A. Documents and what was found in them")
        drows = []
        for n, d in enumerate(s["docs"], 1):
            f = d["facts"] or {}
            dts = f.get("dates") or []
            am = f.get("amounts") or []
            nums = [float(x.rsplit(" ", 1)[-1]) for x in am]
            drows.append([d["ref"], d["title"] or d["file"], d["supplied_by"], d["date"], d["pages"] or "", d["read"],
                          (dts[0] if dts else ""), (dts[1] if dts else ""), len(am) or "", (max(nums) if nums else ""),
                          ", ".join(f.get("refs", [])[:6]), (f"{d['unit']}: " if d["unit"] else "") + (d["passage"] or d["error"] or ""), d["scope_label"]])
        df, dl = w.table(["Ref", "Document", "Supplied by", "Dated", "Pages", "Read", "First date found", "Last date found", "Figures found", "Largest figure", "Reference numbers found", "Key passage (page)", "Scope"],
                         drows, inputs=(6, 7, 8, 9, 10), numeric=(4, 8, 9), formats={9: "#,##0.00"}, totals={0: "counta", 4: "sum", 8: "sum"})
        # cross-check for this section
        mine = {d["ref"] for d in s["docs"]}
        rel = [c for c in cross if any(d["ref"] in mine for d in c["docs"])][:40]
        w.band("B. Figures in these documents that are also found in other documents")
        crows = [[c["cur"], c["amount"], ", ".join(d["ref"] for d in c["docs"]), ", ".join(c["cats"]), ", ".join(c["wps"]), "Agree to both documents"] for c in rel]
        w.table(["Currency", "Amount", "Found in", "Categories", "Sections", "Action"], crows, inputs=(0, 1), numeric=(1,), formats={2: "#,##0.00"}, totals={1: "sum"} if crows else None)
        w.band("C. Procedures for this section")
        procs = [p.strip() for p in re.split(r"[;,]\s*(?![^()]*\))|\.\s+", contents.get(s["code"], "")) if p.strip()]
        prows = [[f"{i}", p.rstrip("."), "", "", "Open"] for i, p in enumerate(procs[:10], 1)]
        prows.append([f"{len(prows) + 1}", "Agree the key figures above to an independent source (bank, ZIMRA, supplier, third-party confirmation)", "", "", "Open"])
        w.table(["No.", "Procedure", "Result", "Tickmark / ref", "Status"], prows)
        w.band("D. Observations made by the app")
        obs = []
        unread = [d for d in s["docs"] if d["status"] != "extracted"]
        if unread:
            obs.append(["1", ", ".join(d["ref"] for d in unread[:12]) + f": {len(unread)} document(s) in this section have no text to read yet", "Obtain a readable copy or record by hand"])
        for d in s["docs"]:
            if d["scope_warning"]:
                obs.append([str(len(obs) + 1), f"{d['ref']}: {d['scope_warning']}", "Confirm the period"])
        dup = {}
        for d in s["docs"]:
            if d["sha"]:
                dup.setdefault(d["sha"], []).append(d["ref"])
        for refs in dup.values():
            if len(refs) > 1:
                obs.append([str(len(obs) + 1), "Identical files: " + ", ".join(refs), "Keep one and reference the others"])
        single = [d for d in s["docs"] if d["status"] == "extracted" and (d["facts"] or {}).get("amounts") and not any(c for c in cross_by_ref.get(d["ref"], []))]
        if single:
            obs.append([str(len(obs) + 1), f"{len(single)} document(s) carry figures that appear in no other document (" + ", ".join(d["ref"] for d in single[:10]) + ("..." if len(single) > 10 else "") + ")", "Find the document that should agree to them"])
        w.table(["No.", "Observation", "Action"], obs)
        w.note(f"{len(s['docs'])} document(s) are filed under this section; {s['read']} were read and {len(rel)} figure(s) were found in more than one document. The app matches words and patterns, so the section, the figures and the dates above are a first sort for the preparer to confirm against the documents themselves.", bold_lead="The app's count.")
        rd = readings.get(s["code"])
        if rd is not None and (rd.text or "").strip():
            w.box("Reading the result. " + audit_reading.label(rd), lines=6, text=rd.text.strip())
        else:
            w.box("Reading the result (preparer): what the evidence shows, what does not agree, and the conclusion for this section.", lines=6)

    # ---- G Issues
    g = _Sheet(wb, "G Issues", "G", "G. Issues register", "Findings, observations and terms of reference recorded in the Audit Vault, with the documents each rests on", 7, [8, 12, 22, 40, 50, 30, 20], ctx)
    irows = []
    for i in AuditIssue.query.filter_by(engagement_id=engagement.id).order_by(AuditIssue.ref_no).all():
        refs = []
        for l in i.links:
            if l.evidence_id:
                ev = next((d for d in docs if d["id"] == l.evidence_id), None)
                refs.append(ev["ref"] if ev else str(l.evidence_id))
        irows.append([i.ref_no, i.kind, i.term or "", i.title, (i.statement or "")[:900], (i.authority or "")[:300], ", ".join(refs)])
    g.table(["Ref", "Kind", "Term of reference", "Title", "Statement", "Authority", "Documents"], irows)

    # ---- H Requests
    h = _Sheet(wb, "H Requests", "H", "H. Evidence requests", "Requests for documents and confirmations. Add new items on the Requests tab of the Audit Vault.", 6, [6, 22, 60, 12, 14, 50], ctx)
    rrows = [[r.seq, r.to_party or "", r.description or "", r.date_raised.strftime("%d %b %Y") if r.date_raised else "", REQUEST_STATUS_LABELS.get(r.status, (r.status or "").replace("_", " ").title()), r.answer_note or ""]
             for r in AuditRequest.query.filter_by(engagement_id=engagement.id).order_by(AuditRequest.seq).all()]
    h.table(["No.", "From", "Document or confirmation", "Raised", "Status", "Note"], rrows, totals={0: "counta"})

    # ---- I Exceptions
    e = _Sheet(wb, "I Exceptions", "I", "I. Exceptions and observations log", "Matters noted by the app while building the pack. None is a finding until corroborated and put to the parties.", 5, [6, 8, 80, 50, 10], ctx)
    e.table(["No.", "WP", "Observation", "Action", "Status"], [[n, r[0], r[1], r[2], r[3]] for n, r in enumerate(exc, 1)], totals={0: "counta"})

    # ---- J Cross-check
    j = _Sheet(wb, "J Cross-check", "J", "J. Figures found in more than one document", "An amount that is on an invoice and also on a bank statement, or in a ledger and in a return, is a lead to agree. Figures found in 2 to 8 documents; those crossing most categories first.", 7,
               [10, 14, 34, 44, 22, 10, 24], ctx)
    jrows = [[c["cur"], c["amount"], ", ".join(d["ref"] for d in c["docs"]), ", ".join(d["title"] or d["file"] for d in c["docs"][:3])[:200], ", ".join(c["cats"]), len(c["docs"]), ", ".join(c["wps"])] for c in cross]
    j.table(["Currency", "Amount", "Found in", "Documents", "Categories", "No. of docs", "Sections"], jrows, inputs=(0, 1), numeric=(1, 5), formats={2: "#,##0.00"}, totals={5: "sum"})

    for wsx in wb.worksheets:
        wsx.page_setup.orientation = "landscape"
        wsx.page_setup.fitToWidth, wsx.page_setup.fitToHeight = 1, 0
        wsx.sheet_properties.pageSetUpPr.fitToPage = True
        wsx.oddFooter.center.text = "Neverlank Chartered Accountants - Page &P of &N"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def file_pack(engagement, *, new_version=False, user_id=None):
    buf = build_pack(engagement)
    return rep.file_generated(engagement, KIND, FILE_STEM, "xlsx", buf, REFERENCE, new_version=new_version, user_id=user_id,
                              notes="Built and refreshed by the Audit Vault as documents are read (index, programme, sources, one working paper per section, registers, cross-check). File a new version to freeze it for review.")
