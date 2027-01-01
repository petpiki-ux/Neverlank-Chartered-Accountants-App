"""Audit Vault -> Working Papers: where each document belongs, and the running evidence report. No AI - the app does all of it.

1. Placing evidence in the working papers. When a Vault document has been read, the app decides which section of the firm's Filing Index
   (N3100 Cash & Bank, N4500 Share Capital, N6400 Litigation & Claims ...) it supports, from its file name, title, category and the words on
   its pages, and keeps the phrase and the passage (with page) that put it there. A person can change the section on the document's page;
   a section chosen by hand is never overwritten by the app.

2. The running report. collect() gathers, straight from the database, the evidence by working paper section, how well the scope is covered
   (and which scope items have no document yet), what could not be read, the requests still open and the findings with no evidence behind
   them. The Vault's "Running report" tab shows it and refreshes itself while documents are being read. file_schedule() builds the same
   thing as a Word working paper ("Audit Evidence Schedule") and files it under the engagement's Working Papers: the current version is
   rewritten in place each time documents are read; once someone has reviewed or signed a version it is left as it was and the next refresh
   files a new version, so signed work is never changed underneath the reviewer.
"""
import io
import json
import logging
import os
import re
import uuid
from datetime import date, datetime, timedelta

from extensions import db

log = logging.getLogger(__name__)

KIND = "audit_evidence_schedule"
REFERENCE = "N0100"
CATEGORY_LABEL = "Audit Evidence"
FILE_STEM = "Audit_Evidence_Schedule"
UNALLOCATED = "N0000"
UNALLOCATED_LABEL = "Not yet placed in a working paper section"

READ_LABELS = {"extracted": "Read", "pending": "Waiting to be read", "no_text_found": "No text found", "error": "Could not be read",
               "unsupported_format": "Format not readable", "not_configured": "Scan reader not set up"}

# (code, section name used when the Filing Index has no such row, categories of Vault documents that usually belong there, phrases)
# Phrases are matched as whole words/phrases, lower case. The file name and title count three times as much as words inside the document.
WP_RULES = [
    ("N1008", "Terms of Engagement", (), ["engagement letter", "letter of engagement", "letter of instruction", "terms of reference", "terms of engagement", "fee agreement", "appointment letter", "re-appointment"]),
    ("N1007", "Independence & Ethics", (), ["independence declaration", "independence confirmation", "conflict of interest", "code of ethics", "declaration of independence"]),
    ("N1003", "Understanding the Entity", (), ["business overview", "organisation chart", "organization chart", "company profile", "industry overview", "operating environment"]),
    ("N1000", "Trial Balance", ("Financial statements and ledgers",), ["trial balance", "general ledger", "nominal ledger", "ledger", "journal listing", "chart of accounts", "tb"]),
    ("N2003", "IT & General Controls", (), ["access control", "user access", "backup procedure", "it policy", "information systems", "sage", "quickbooks", "pastel"]),
    ("N2001", "Control Environment", (), ["walkthrough", "internal control", "standard operating procedure", "sop", "approval matrix", "delegation of authority", "procurement policy"]),
    ("N3100", "Cash & Bank", ("Bank and payments",), ["bank statement", "bank reconciliation", "bank confirmation", "cash book", "cashbook", "cheque", "cheques", "deposit slip", "remittance", "ecocash", "swift", "rtgs", "petty cash", "cash count", "account balance", "bank charges", "statement of account"]),
    ("N3200", "Accounts Receivable", (), ["debtors", "receivable", "receivables", "customer statement", "aged debtors", "debtors age analysis", "credit note", "customer confirmation", "bad debt", "impairment of receivables"]),
    ("N3300", "Property, Plant & Equipment", (), ["asset register", "fixed asset", "fixed assets", "depreciation", "title deed", "deed of transfer", "vehicle registration", "motor vehicle", "property valuation", "valuation report", "stand number", "capital expenditure"]),
    ("N3400", "Intangible Assets", (), ["software licence", "software license", "intangible", "amortisation", "amortization", "trademark", "patent", "goodwill"]),
    ("N3500", "Investments", (), ["investment schedule", "share certificate of", "dividend received", "unit trust", "investment in subsidiary", "investment property"]),
    ("N3600", "Prepayments & Other Assets", (), ["prepayment", "prepayments", "prepaid", "deposit paid", "sundry debtors", "advance payment"]),
    ("N3700", "Inventories", (), ["inventory", "inventories", "stock count", "stock sheet", "stocktake", "stock take", "goods received note", "grn", "net realisable value", "cost of sales"]),
    ("N4100", "Payables & Accruals", (), ["creditors", "payables", "accounts payable", "supplier statement", "accruals", "accrued", "supplier reconciliation", "purchase order", "supplier invoice"]),
    ("N4200", "Loans & Borrowings", (), ["loan agreement", "director loan", "directors loan", "shareholder loan", "facility letter", "overdraft facility", "loan statement", "repayment schedule", "interest charged", "debenture", "promissory note", "borrowings"]),
    ("N4300", "Taxation", ("Tax and ZIMRA",), ["income tax", "deferred tax", "tax computation", "tax assessment", "notice of assessment", "zimra", "tax clearance", "itf", "capital gains tax", "withholding tax", "tax return", "tax audit", "tax liability"]),
    ("N4400", "Provisions & Contingencies", (), ["provision", "provisions", "contingent liability", "contingent liabilities", "contingency", "onerous contract", "warranty claim"]),
    ("N4500", "Share Capital", ("Registry and statutory",), ["share capital", "share register", "share certificate", "allotment", "share transfer", "cr14", "cr6", "cr2", "cr1", "cr11", "cr 14", "cr 6", "memorandum of association", "articles of association", "memorandum and articles", "certificate of incorporation", "registrar of companies", "shareholders register", "shareholding", "authorised shares", "issued shares"]),
    ("N4600", "Equity & Reserves", (), ["retained earnings", "statement of changes in equity", "reserves", "revaluation reserve", "dividend declared", "dividends declared"]),
    ("N5100", "Revenue", (), ["revenue", "sales invoice", "sales ledger", "turnover", "customer contract", "fee income", "rental income", "sales", "invoice to customer", "tax invoice"]),
    ("N5200", "Payroll & Staff Costs", ("Payroll and staff",), ["payroll", "payslip", "pay slip", "salary", "salaries", "wages", "nssa", "paye", "employment contract", "leave pay", "pension", "staff costs", "employee", "severance", "retrenchment", "gratuity"]),
    ("N5300", "Operating Expenses", (), ["expense claim", "expenses", "receipt", "utility bill", "electricity", "zesa", "water bill", "rent paid", "telephone", "fuel", "repairs and maintenance", "legal fees", "legal costs", "fee note", "fee notes", "advocate", "counsel", "professional fees", "audit fees", "travel", "subsistence", "insurance premium", "advertising"]),
    ("N5400", "Other Income / Expenses & FX", (), ["exchange gain", "exchange loss", "foreign exchange", "forex", "rbz rate", "interbank rate", "other income", "gain on disposal", "loss on disposal"]),
    ("N6100", "Related Parties", (), ["related party", "related parties", "common director", "directors interest", "connected person", "key management", "sole shareholder", "associate company", "holding company", "subsidiary"]),
    ("N6200", "Going Concern", (), ["going concern", "cash flow forecast", "cashflow forecast", "budget and forecast", "insolvency", "liquidation", "judicial management", "business rescue", "material uncertainty"]),
    ("N6300", "Subsequent Events", (), ["subsequent event", "subsequent events", "after the reporting period", "after the reporting date", "post balance sheet", "events after"]),
    ("N6400", "Litigation & Claims", ("Court record",), ["summons", "judgment", "judgement", "high court", "labour court", "magistrates court", "supreme court", "plaintiff", "defendant", "applicant", "respondent", "court order", "case no", "case number", "legal opinion", "letter of demand", "legal confirmation", "litigation", "arbitration", "writ of execution", "attorney", "legal practitioners"]),
    ("N7100", "Companies Act / COBE Act", ("Minutes and resolutions", "Registry and statutory"), ["minutes", "board meeting", "directors meeting", "annual general meeting", "agm", "resolution", "resolved", "companies and other business entities", "company secretary", "statutory register", "register of directors", "register of members", "cr14", "notice of meeting", "quorum"]),
    ("N7200", "Tax Compliance", ("Tax and ZIMRA",), ["vat return", "vat 7", "value added tax", "paye return", "itf16", "itf 16", "quarterly payment date", "qpd", "zimra assessment", "tax compliance", "withholding", "vat registration", "bp number", "tin certificate"]),
    ("N7300", "Other Regulatory", (), ["licence", "license", "regulatory", "permit", "paab", "icaz", "ema", "environmental", "reserve bank", "ipec", "potraz", "sector regulator"]),
    ("N8100", "Draft Financial Statements", ("Financial statements and ledgers",), ["financial statements", "statement of financial position", "statement of comprehensive income", "statement of cash flows", "balance sheet", "income statement", "notes to the financial statements", "annual report"]),
    ("N8300", "Reports to Management", (), ["management letter", "report to management", "report to those charged with governance", "deficiencies in internal control"]),
    ("N9006", "Management Representation Letter", (), ["representation letter", "management representation", "letter of representation"]),
    ("N9008", "Audit Opinion & Sign-off", ("Audit report",), ["independent auditor's report", "independent auditors report", "auditor's report", "audit opinion", "opinion on the financial statements", "basis for opinion"]),
]
_RULE_BY_CODE = {r[0]: r for r in WP_RULES}
_COMPILED = {}
MIN_SCORE = 3
TEXT_SAMPLE_CHARS = 9000          # how much of a document's start is read to place it
PASSAGE_UNITS = 150               # how many pages/sheets are searched for the passage shown
PASSAGE_CHARS = 230


def _phrase_re(phrase):
    rx = _COMPILED.get(phrase)
    if rx is None:
        rx = _COMPILED[phrase] = re.compile(r"(?<![a-z0-9])" + re.escape(phrase).replace(r"\ ", r"\s+") + r"(?![a-z0-9])", re.I)
    return rx


def section_labels():
    """{code: 'Section name'} from the firm's Filing Index (so a renamed section shows its own name), falling back to the built-in names."""
    out = {r[0]: r[1] for r in WP_RULES}
    out[UNALLOCATED] = UNALLOCATED_LABEL
    try:
        from models import FilingIndexSection
        for row in FilingIndexSection.query.filter(FilingIndexSection.is_permanent.is_(False)).all():
            if row.code:
                out[row.code] = row.section or out.get(row.code, row.code)
    except Exception:
        db.session.rollback()
    return out


def section_contents():
    """{code: 'what the firm says belongs in this section'} from the Filing Index (its 'typical contents' text)."""
    out = {}
    try:
        from models import FilingIndexSection
        for row in FilingIndexSection.query.filter(FilingIndexSection.is_permanent.is_(False)).all():
            if row.code and row.typical_contents:
                out[row.code] = row.typical_contents
    except Exception:
        db.session.rollback()
    return out


def section_choices():
    """[(code, 'N3100 Cash & Bank'), ...] for the drop-down on a document's page: every current-file section of the Filing Index."""
    labels = section_labels()
    codes = []
    try:
        from models import FilingIndexSection
        for row in FilingIndexSection.query.filter(FilingIndexSection.is_permanent.is_(False)).order_by(FilingIndexSection.order, FilingIndexSection.code).all():
            if row.code:
                codes.append(row.code)
    except Exception:
        db.session.rollback()
    if not codes:
        codes = sorted(r[0] for r in WP_RULES)
    return [(c, f"{c} {labels.get(c, c)}") for c in codes]


# ------------------------------------------------------------------------------------------------------------------ facts found in a document
FACT_UNITS = 220                  # pages/sheets read for figures, dates and reference numbers
FACT_CHARS = 300000
MAX_AMOUNTS = 250
_MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
_DATE_TEXT = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?[\s/\-\.]+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?[\s/\-\.,]+((?:19|20)\d{2})\b", re.I)
_DATE_NUM = re.compile(r"(?<![\d/.\-])(\d{1,2})[/\.](\d{1,2})[/\.]((?:19|20)\d{2})(?![\d/])")
_DATE_ISO = re.compile(r"\b((?:19|20)\d{2})-(\d{2})-(\d{2})\b")
_AMOUNT = re.compile(r"(?<![\w.,])(?:(US\$|USD|ZWG|ZiG|ZWL|ZAR|R|\$)\s?)?(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d{3,}\.\d{2})(?![\d,]|\.\d|\s?%)", re.I)
_REF = re.compile(r"\b((?:INV|SIV|PIV|PAY|GRN|PO|RCT|JNL|CR|HCH|HC|HH|SC|LC|ITF|QPD)\s?[-/]?\s?\d[\d/\-]{2,})\b")
_REF_WORDS = re.compile(r"(?:invoice|receipt|case|reference|ref|cheque|chq|voucher)\s*(?:no\.?|number|#)?\s*[:.]?\s*([A-Z0-9][A-Z0-9/\-]{3,})", re.I)


def _valid_date(y, m, d):
    try:
        if 1970 <= y <= 2035:
            return date(y, m, d)
    except ValueError:
        pass
    return None


def extract_facts(text):
    """Dates, money amounts and reference numbers found in a document's text (no AI). -> {"dates": [first, last, n], "amounts": ["USD 3000.00", ...], "refs": [...]}"""
    text = (text or "")[:FACT_CHARS]
    dates = []
    for m in _DATE_TEXT.finditer(text):
        d = _valid_date(int(m.group(3)), _MONTHS[m.group(2).lower()[:3]], int(m.group(1)))
        if d:
            dates.append(d)
    for m in _DATE_NUM.finditer(text):
        d = _valid_date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if d:
            dates.append(d)
    for m in _DATE_ISO.finditer(text):
        d = _valid_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d:
            dates.append(d)
    counts = {}
    for m in _AMOUNT.finditer(text):
        cur = (m.group(1) or "").upper().replace("US$", "USD").replace("$", "USD").replace("ZIG", "ZWG")
        cur = "USD" if cur in ("USD",) else ("ZAR" if cur == "R" else cur)
        num = m.group(2).replace(",", "")
        try:
            v = float(num)
        except ValueError:
            continue
        if v < 100 or (1990 <= v <= 2035 and "." not in num):
            continue
        key = (cur + " " if cur else "") + f"{v:.2f}"
        counts[key] = counts.get(key, 0) + 1
    amounts = [k for k, _n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))][:MAX_AMOUNTS]
    refs = []
    for rx in (_REF, _REF_WORDS):
        for m in rx.finditer(text):
            r = re.sub(r"\s+", "", m.group(1)).upper()
            if r not in refs and len(r) <= 24 and any(ch.isdigit() for ch in r) and not re.fullmatch(r"(19|20)\d{2}", r):
                refs.append(r)
            if len(refs) >= 14:
                break
    out = {"amounts": amounts, "refs": refs[:14]}
    out["dates"] = [min(dates).isoformat(), max(dates).isoformat(), len(dates)] if dates else []
    return out


def _fact_text(ev):
    from models import AuditEvidenceText
    parts, n = [], 0
    for t in AuditEvidenceText.query.filter_by(evidence_id=ev.id).order_by(AuditEvidenceText.id).limit(FACT_UNITS).all():
        s = t.text or ""
        parts.append(s)
        n += len(s)
        if n >= FACT_CHARS:
            break
    return "\n".join(parts)


# ------------------------------------------------------------------------------------------------------------------ placing a document
def _sample_text(ev, chars=TEXT_SAMPLE_CHARS):
    from models import AuditEvidenceText
    parts, n = [], 0
    for t in AuditEvidenceText.query.filter_by(evidence_id=ev.id).order_by(AuditEvidenceText.id).limit(20).all():
        s = (t.text or "")[:chars]
        parts.append(s)
        n += len(s)
        if n >= chars:
            break
    return "\n".join(parts)[:chars]


def score_document(filename, title, category, body):
    """-> (code, score, [phrases that matched]) for the best section, or (None, 0, []) when nothing reaches the minimum."""
    head = f"{(filename or '').replace('_', ' ').replace('-', ' ')} {title or ''}"
    best = (None, 0, [])
    for code, _label, cats, phrases in WP_RULES:
        score, why = 0.0, []
        for p in phrases:
            rx = _phrase_re(p)
            in_head = bool(rx.search(head))
            in_body = bool(body) and bool(rx.search(body))
            if in_head:
                score += 3
            if in_body:
                score += 1
            if in_head or in_body:
                why.append(p)
        score = min(score, 12.0)
        if category and category in cats:
            score += 2
        if score > best[1] and score >= MIN_SCORE and why:
            best = (code, score, why[:6])
    return best


def _passage(ev, needles):
    """The most telling passage of the document for the given words/phrases: (unit label, snippet) or (None, None)."""
    needles = [n for n in dict.fromkeys(n for n in needles if n)][:14]
    if not needles:
        return None, None
    rxs = [_phrase_re(n.lower()) for n in needles]
    from models import AuditEvidenceText
    best = None
    for t in AuditEvidenceText.query.filter_by(evidence_id=ev.id).order_by(AuditEvidenceText.id).limit(PASSAGE_UNITS).all():
        text = (t.text or "")[:40000]
        if not text:
            continue
        hits, first = 0, None
        for rx in rxs:
            m = rx.search(text)
            if m:
                hits += 1
                first = m.start() if first is None else min(first, m.start())
        if hits and (best is None or hits > best[0]):
            best = (hits, t.unit, text, first)
            if hits >= 4:
                break
    if best is None:
        return None, None
    _hits, unit, text, pos = best
    a, b = max(0, pos - PASSAGE_CHARS // 3), min(len(text), pos + PASSAGE_CHARS)
    snippet = re.sub(r"\s+", " ", text[a:b]).strip()
    return unit, ("..." if a else "") + snippet + ("..." if b < len(text) else "")


def classify_evidence(ev, commit=True, force=False):
    """Place one document in a working paper section and keep the reason and a passage. A section chosen by hand (wp_source 'manual') is kept."""
    body = _sample_text(ev)
    manual = (ev.wp_source or "") == "manual" and ev.wp_code and not force
    if manual:
        code, score, why = ev.wp_code, 0, []
        rule = _RULE_BY_CODE.get(code)
        if rule:
            why = [p for p in rule[3] if _phrase_re(p).search(body or "")][:6]
    else:
        code, score, why = score_document(ev.original_filename, ev.title, ev.category, body)
    scope_words = []
    try:
        matches = (json.loads(ev.scope_note or "{}") or {}).get("matches") or []
        if matches and (ev.scope_status in ("in_scope", "related")):
            scope_words = list(matches[0].get("words") or [])
    except Exception:
        pass
    unit, snippet = (None, None)
    if (ev.text_status or "") == "extracted":
        unit, snippet = _passage(ev, why + scope_words)
    facts = {}
    if (ev.text_status or "") == "extracted":
        try:
            facts = extract_facts(_fact_text(ev))
        except Exception:
            log.exception("audit evidence: could not extract facts from %s", getattr(ev, "ref_no", "?"))
    ev.wp_code = code or UNALLOCATED
    ev.wp_source = "manual" if manual else "auto"
    ev.wp_note = json.dumps({"why": why, "score": score, "passage": snippet, "unit": unit, "facts": facts})
    if commit:
        db.session.commit()
    return ev.wp_code


def set_section(ev, code):
    """Choose the section by hand (blank code = give it back to the app to place). Returns the code now in force."""
    code = (code or "").strip()
    if not code:
        ev.wp_source = "auto"
        classify_evidence(ev, commit=True, force=True)
    else:
        ev.wp_code, ev.wp_source = code, "manual"
        classify_evidence(ev, commit=True)
    return ev.wp_code


def classify_engagement(engagement_id, only_unplaced=False):
    from models import AuditEvidence
    q = AuditEvidence.query.filter_by(engagement_id=engagement_id)
    if only_unplaced:
        q = q.filter(AuditEvidence.wp_code.is_(None))
    n = 0
    for ev in q.order_by(AuditEvidence.id).all():
        if (ev.text_status or "") == "pending":
            continue
        try:
            classify_evidence(ev, commit=False)
        except Exception:
            db.session.rollback()
            log.exception("audit evidence: could not place %s", getattr(ev, "ref_no", "?"))
            continue
        n += 1
        if n % 25 == 0:
            db.session.commit()
    db.session.commit()
    return n


# ------------------------------------------------------------------------------------------------------------------ the report data
def _cat_now():
    return datetime.utcnow() + timedelta(hours=2)        # Central Africa Time


def _fmt_date(d):
    try:
        return d.strftime("%d %b %Y") if d else ""
    except Exception:
        return ""


def _doc_row(ev, labels):
    try:
        wn = json.loads(ev.wp_note or "{}") or {}
    except Exception:
        wn = {}
    try:
        sn = json.loads(ev.scope_note or "{}") or {}
    except Exception:
        sn = {}
    import audit_scope
    top = (sn.get("matches") or [None])[0]
    return {
        "id": ev.id, "ref": ev.ref_no, "file": ev.original_filename, "title": ev.title or "", "category": ev.category or "",
        "supplied_by": ev.supplied_by or "", "date": _fmt_date(ev.doc_date or ev.date_received), "pages": ev.page_count or "",
        "status": ev.text_status or "", "read": READ_LABELS.get(ev.text_status or "", "-"), "error": ev.text_error or "",
        "scope": ev.scope_status or "", "scope_label": audit_scope.STATUS_LABELS.get(ev.scope_status or "", "Not checked"),
        "scope_score": ev.scope_score or 0, "scope_top": (top or {}).get("text", "")[:160], "code": ev.wp_code or UNALLOCATED,
        "wp_manual": (ev.wp_source or "") == "manual", "why": wn.get("why") or [], "passage": wn.get("passage") or "", "unit": wn.get("unit") or "",
        "is_report": bool(ev.is_report), "uploaded_at": ev.uploaded_at, "received": _fmt_date(ev.date_received), "sha": ev.sha256 or "",
        "scope_warning": (sn.get("note") or "") if (ev.scope_status or "") in ("in_scope", "related", "no_link", "excluded") else "", "facts": wn.get("facts") or {}, "notes": ev.notes or "", "ext": ev.ext or "",
    }


def collect(engagement):
    """Everything the running report shows, from the database only (fast: no document text is loaded)."""
    from models import AuditEvidence, AuditIssue, AuditRequest
    import audit_scope
    labels = section_labels()
    evs = AuditEvidence.query.filter_by(engagement_id=engagement.id).order_by(AuditEvidence.ref_no).all()
    docs = [_doc_row(e, labels) for e in evs]
    by = {}
    for d in docs:
        by.setdefault(d["code"], []).append(d)
    sections = []
    for code in sorted(by, key=lambda c: (c == UNALLOCATED, c)):
        rows = by[code]
        sections.append({"code": code, "label": labels.get(code, code), "docs": rows, "read": sum(1 for r in rows if r["status"] == "extracted"),
                         "with_passage": sum(1 for r in rows if r["passage"])})
    # scope coverage
    prof = audit_scope.build_profile(engagement)
    cov = {}
    for it in prof["items"]:
        cov[it["text"][:300]] = {"text": it["text"], "source": it["source"], "full": [], "partly": []}
    for d, e in zip(docs, evs):
        if e.scope_status not in ("in_scope", "related"):
            continue
        try:
            ms = (json.loads(e.scope_note or "{}") or {}).get("matches") or []
        except Exception:
            ms = []
        for m in ms:
            c = cov.get((m.get("text") or "")[:300])
            if c is None:
                continue
            (c["full"] if (m.get("pct") or 0) >= audit_scope.IN_SCOPE_AT else c["partly"]).append(d["ref"])
    items = []
    for c in cov.values():
        c["state"] = "covered" if c["full"] else ("partly" if c["partly"] else "gap")
        items.append(c)
    counts = {}
    for d in docs:
        counts[d["status"] or "unknown"] = counts.get(d["status"] or "unknown", 0) + 1
    sc = {}
    for d in docs:
        sc[d["scope"] or "unchecked"] = sc.get(d["scope"] or "unchecked", 0) + 1
    problems = [d for d in docs if d["status"] in ("error", "no_text_found", "unsupported_format", "not_configured")]
    cutoff = datetime.utcnow() - timedelta(hours=24)
    recent = [d for d in docs if d["uploaded_at"] and d["uploaded_at"] >= cutoff]
    open_requests = AuditRequest.query.filter(AuditRequest.engagement_id == engagement.id, AuditRequest.status == "open").order_by(AuditRequest.seq).all()
    no_reply = AuditRequest.query.filter(AuditRequest.engagement_id == engagement.id, AuditRequest.status == "no_reply").order_by(AuditRequest.seq).all()
    bare = []
    for i in AuditIssue.query.filter_by(engagement_id=engagement.id).order_by(AuditIssue.ref_no).all():
        if i.status in ("closed", "withdrawn"):
            continue
        if not any(l.evidence_id for l in i.links):
            bare.append({"ref": i.ref_no, "title": i.title, "kind": i.kind})
    return {
        "generated_at": _cat_now(), "total": len(docs), "counts": counts, "scope_counts": sc, "sections": sections, "items": items,
        "gaps": [i for i in items if i["state"] == "gap"], "problems": problems, "recent": sorted(recent, key=lambda d: d["ref"])[-15:],
        "recent_count": len(recent), "unplaced": len(by.get(UNALLOCATED, [])), "passages": sum(1 for d in docs if d["passage"]),
        "open_requests": [{"seq": r.seq, "to": r.to_party or "", "text": (r.description or "")[:220], "raised": _fmt_date(r.date_raised)} for r in open_requests],
        "no_reply": [{"seq": r.seq, "to": r.to_party or "", "text": (r.description or "")[:220]} for r in no_reply],
        "issues_without_evidence": bare, "has_scope": not prof["empty"], "excluded": [d for d in docs if d["scope"] == "excluded"],
    }


# ------------------------------------------------------------------------------------------------------------------ Word working paper
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]")


def _t(v, n=None):
    s = _BAD_XML.sub("", "" if v is None else str(v))
    return s[:n] if n else s


def build_docx(engagement, data):
    """The Audit Evidence Schedule as a Word working paper in the firm's design. Returns a BytesIO."""
    from docx import Document as WordDoc
    from docx.shared import Pt
    import brand_docs as brand
    doc = WordDoc()
    brand.setup_document(doc)
    brand.branded_footer(doc)
    brand.letterhead_band(doc, "Audit Evidence Schedule", sub=f"Ref. {REFERENCE}")
    client_name = engagement.client.name if getattr(engagement, "client", None) else ""
    brand.meta_strip(doc, [("Client", client_name), ("Engagement", getattr(engagement, "title", "") or getattr(engagement, "type", "")),
                           ("Period ended", _fmt_date(getattr(engagement, "period_end", None))),
                           ("Up to", data["generated_at"].strftime("%d %b %Y %H:%M"))])

    def para(text, size=10, bold=False, italic=False):
        p = doc.add_paragraph()
        r = p.add_run(_t(text))
        r.font.size, r.bold, r.italic = Pt(size), bold, italic
        return p

    def table(headers, rows, fractions):
        t = doc.add_table(rows=1, cols=len(headers))
        for i, h in enumerate(headers):
            t.rows[0].cells[i].text = h
        for row in rows:
            cells = t.add_row().cells
            for i, v in enumerate(row):
                cells[i].text = _t(v)
        brand.style_table(t)
        _col_widths(doc, t, fractions)
        return t

    def _col_widths(d, t, fractions):
        from docx.shared import Inches
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        total = brand.usable_width_in(d)
        widths = [total * f for f in fractions]
        t.autofit = False
        layout = OxmlElement("w:tblLayout")
        layout.set(qn("w:type"), "fixed")
        t._tbl.tblPr.append(layout)
        for i, w in enumerate(widths):
            t.columns[i].width = Inches(w)
        for row in t.rows:
            for c, w in zip(row.cells, widths):
                c.width = Inches(w)

    c = data["counts"]
    para("This schedule is kept by the Audit Vault and refreshed as documents are read. It lists the evidence on the file by working paper section, "
         "shows how far it covers the scope of the audit, and what is still outstanding. The app placed each document by the words in its name and "
         "on its pages; the section can be changed on the document's page, and relevance remains the auditor's judgement.", size=9.5, italic=True)
    brand.heading(doc, "1. Summary", level=1)
    sc = data["scope_counts"]
    table(["Measure", "Number"], [
        ("Documents on the file", data["total"]), ("Read (text available for search)", c.get("extracted", 0)),
        ("Waiting to be read", c.get("pending", 0)),
        ("Could not be read or no text found", sum(c.get(k, 0) for k in ("error", "no_text_found", "unsupported_format", "not_configured"))),
        ("Working paper sections with evidence", len([s for s in data["sections"] if s["code"] != UNALLOCATED])),
        ("Documents not yet placed in a section", data["unplaced"]),
        ("In scope / possibly related / no link / excluded", f"{sc.get('in_scope', 0)} / {sc.get('related', 0)} / {sc.get('no_link', 0)} / {sc.get('excluded', 0)}"),
        ("Scope items with no supporting document yet", len(data["gaps"]) if data["has_scope"] else "No scope written"),
        ("Requests still open", len(data["open_requests"])),
        ("Findings with no evidence linked", len(data["issues_without_evidence"])),
    ], [0.72, 0.28])

    brand.heading(doc, "2. Evidence by working paper section", level=1)
    if not data["sections"]:
        para("No documents have been filed yet.")
    for s in data["sections"]:
        brand.heading(doc, f"{s['code']}  {s['label']}  ({len(s['docs'])})", level=2)
        rows = []
        for d in s["docs"]:
            what = d["title"] or d["file"]
            if d["title"] and d["title"] != d["file"] and d["title"] != os.path.splitext(d["file"])[0]:
                what += f"\n{d['file']}"
            src = " ".join(x for x in (d["supplied_by"], d["date"]) if x)
            passage = (f"{d['unit']}: " if d["unit"] else "") + d["passage"] if d["passage"] else (d["error"] or "")
            rows.append((d["ref"], _t(what, 150), src, f"{d['read']}" + (f" ({d['pages']} pp)" if d["pages"] else ""), d["scope_label"], _t(passage, 260)))
        table(["Ref", "Document", "Supplied / dated", "Read", "Scope", "Key passage (page)"], rows, [0.07, 0.24, 0.14, 0.11, 0.11, 0.33])

    brand.heading(doc, "3. Coverage of the scope", level=1)
    if not data["has_scope"]:
        para("No audit objective or scope has been written on the engagement's Overview tab, so coverage cannot be shown yet.")
    else:
        state = {"covered": "Covered", "partly": "Partly", "gap": "NO DOCUMENT YET"}
        table(["Scope item", "Source", "Documents in scope", "Possibly related", "Position"],
              [(_t(i["text"], 240), i["source"], ", ".join(i["full"][:12]) + (f" (+{len(i['full']) - 12})" if len(i["full"]) > 12 else ""),
                ", ".join(i["partly"][:10]) + (f" (+{len(i['partly']) - 10})" if len(i["partly"]) > 10 else ""), state[i["state"]]) for i in data["items"]],
              [0.40, 0.14, 0.17, 0.15, 0.14])
        if data["gaps"]:
            para(f"{len(data['gaps'])} scope item(s) have no document that covers them yet. These are the items to ask the client for, or to record as limitations.", size=9.5, bold=True)

    brand.heading(doc, "4. Documents not yet usable", level=1)
    if data["problems"]:
        table(["Ref", "Document", "Why"], [(d["ref"], _t(d["file"], 120), _t(d["error"] or d["read"], 200)) for d in data["problems"]], [0.08, 0.42, 0.50])
    else:
        para("Every document filed so far has been read.")

    brand.heading(doc, "5. Requests and limitations", level=1)
    if data["open_requests"]:
        table(["No.", "To", "Request", "Raised"], [(r["seq"], r["to"], _t(r["text"]), r["raised"]) for r in data["open_requests"]], [0.07, 0.2, 0.60, 0.13])
    else:
        para("No requests are open.")
    if data["no_reply"]:
        para("Requests recorded as unanswered (limitations of scope):", bold=True)
        table(["No.", "To", "Request"], [(r["seq"], r["to"], _t(r["text"])) for r in data["no_reply"]], [0.07, 0.23, 0.70])

    brand.heading(doc, "6. Findings with no evidence linked", level=1)
    if data["issues_without_evidence"]:
        table(["Issue", "Kind", "Title"], [(i["ref"], i["kind"], _t(i["title"], 200)) for i in data["issues_without_evidence"]], [0.10, 0.15, 0.75])
    else:
        para("Every open finding rests on at least one document.")
    if data["excluded"]:
        brand.heading(doc, "7. Documents that match an exclusion", level=1)
        table(["Ref", "Document", "Excluded item it matches"], [(d["ref"], _t(d["file"], 120), _t(d["scope_top"], 160)) for d in data["excluded"]], [0.08, 0.42, 0.50])
    try:
        brand.fix_document(doc)
    except Exception:
        pass
    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf


# ------------------------------------------------------------------------------------------------------------------ filing as a working paper
def current_doc(engagement_id, kind=KIND):
    from models import Document
    return Document.query.filter_by(engagement_id=engagement_id, workpaper_kind=kind, is_current_version=True).order_by(Document.version.desc()).first()


def current_schedule(engagement_id):
    return current_doc(engagement_id, KIND)


def _register_tab(kind=KIND):
    try:
        import engagements as eng
        eng.WORKPAPER_KIND_TABS.setdefault(kind, "documents")
    except Exception:
        pass


def file_generated(engagement, kind, stem, ext, buf, reference, category=CATEGORY_LABEL, new_version=False, user_id=None, notes=None):
    """File a generated working paper. Rewrites the current version in place unless it has been reviewed or signed (or new_version is asked
    for), in which case a new version is filed and the signed one stays as it was. Returns the Document."""
    from flask import current_app
    from models import Document
    _register_tab(kind)
    folder = current_app.config["UPLOAD_FOLDER"]
    cur = current_doc(engagement.id, kind)
    frozen = cur is not None and bool(getattr(cur, "reviewed_by_id", None) or getattr(cur, "partner_signed_by_id", None))
    if cur is not None and not new_version and not frozen:
        with open(os.path.join(folder, cur.stored_filename), "wb") as f:
            f.write(buf.getvalue())
        cur.uploaded_at = datetime.utcnow()
        db.session.commit()
        return cur
    prior = Document.query.filter_by(engagement_id=engagement.id, workpaper_kind=kind).all()
    for p in prior:
        p.is_current_version = False
    stored = f"eng{engagement.id}_wp_{kind}_{uuid.uuid4().hex[:10]}.{ext}"
    with open(os.path.join(folder, stored), "wb") as f:
        f.write(buf.getvalue())
    doc = Document(engagement_id=engagement.id, original_filename=f"{stem}.{ext}", stored_filename=stored, category=category, reference=reference,
                   version=len(prior) + 1, uploaded_by_id=user_id, uploaded_at=datetime.utcnow(), is_generated=True, workpaper_kind=kind, is_current_version=True,
                   notes=notes or "Built and refreshed by the Audit Vault as documents are read. File a new version to freeze it for review.")
    db.session.add(doc)
    db.session.commit()
    return doc


def file_schedule(engagement, *, new_version=False, user_id=None):
    """Build the Audit Evidence Schedule (Word) and file it under the engagement's Working Papers. Returns the Document."""
    buf = build_docx(engagement, collect(engagement))
    return file_generated(engagement, KIND, FILE_STEM, "docx", buf, REFERENCE, new_version=new_version, user_id=user_id)
