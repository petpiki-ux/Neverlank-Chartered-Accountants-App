"""Planned audit procedures: the second step of the Audit Engine.

The APP does all of this itself (no AI, nothing leaves the system):
1. From every ACCEPTED risk on the register (risk_engine.py) it builds the procedures that respond to it, from the firm's procedure library below,
   matched on the risk's area, the assertions it relates to and whether it is a significant / fraud risk.
2. It works out the sample size for each test of details from the balance, the engagement's materiality and the risk rating (monetary-unit sampling
   formula, adjustable constants below) and says how it got there.
3. It checks the plan against the audit standard's own rules: every accepted risk has a response; a significant or fraud risk has a test of details
   (not analytics alone); every assertion the risk relates to is covered; work is assigned, dated, concluded and reviewed.
4. The team assigns, dates, performs, concludes and reviews each procedure; a finished procedure is reviewed by someone other than the preparer
   (a Partner or Admin may review their own, as everywhere else in the app).

Re-running "Build from accepted risks" only ADDS what is missing; it never edits or removes work that has been done. The library, the sampling
constants and the checks are the firm's methodology - adjust them here.
"""
import io
import math
from datetime import date, datetime

from flask import Blueprint, abort, flash, redirect, request, send_file, url_for
from flask_login import current_user, login_required

from extensions import db

procplan_bp = Blueprint("procplan", __name__, url_prefix="/engagements")

# ---- sampling constants (the firm's judgement - change here) ----
# Monetary-unit sampling, no errors expected: sample size = population x confidence factor / tolerable misstatement.
CONFIDENCE_FACTOR = {"High": 3.0, "Medium": 2.3, "Low": 1.6}     # about 5%, 10% and 20% risk of incorrect acceptance
SIGNIFICANT_FACTOR = 3.0                                          # significant and fraud risks always use the top factor
PERFORMANCE_FRACTION = 0.75        # tolerable misstatement as a share of overall materiality when performance materiality is not stored
FALLBACK_TM_SHARE = 0.005          # when no materiality is set: tolerable misstatement as a share of the larger of revenue / total assets
MIN_SAMPLE, MAX_SAMPLE = 5, 120
CUTOFF_SAMPLE = 20                 # items either side of the year end
PAYROLL_SAMPLE = 25

STATUSES = ["Not Started", "In Progress", "Done", "N/A"]
CONCLUSIONS = ["", "Satisfactory", "Satisfactory after adjustment", "Exceptions noted - unresolved", "Unable to conclude"]
KINDS = ["Test of details", "External confirmation", "Observation", "Inspection", "Recalculation", "Analytical procedure", "Inquiry", "Planning"]
EVIDENCE_KINDS = {"Test of details", "External confirmation", "Observation", "Inspection", "Recalculation"}   # not analytics or inquiry alone

# ---- the procedure library ----
# (key, risk area, rule-built risk keys it applies to or None for any risk in the area, assertions or [] for all, kind, text, sampling, balance key)
#   sampling: None | "mus" (size from the balance) | "cutoff" | "payroll" | ("all", "words") | ("text", "words")
LIB = [
    # Revenue & receivables
    ("REV_01", "Revenue & receivables", ("AREA_REVENUE",), ["Occurrence", "Accuracy / valuation"], "Test of details",
     "Select a sample of revenue transactions across the year and agree each to the customer order or contract, delivery or completion evidence, the invoice and the subsequent receipt.", "mus", "revenue"),
    ("REV_02", "Revenue & receivables", ("AREA_REVENUE",), ["Cut-off"], "Test of details",
     "Cut-off: agree a sample of sales invoices and delivery documents either side of the year end to the correct period, and review credit notes and returns issued after the year end.", "cutoff", None),
    ("REV_03", "Revenue & receivables", ("AREA_REVENUE",), ["Occurrence", "Completeness"], "Analytical procedure",
     "Analyse revenue by month, product and customer against the prior year, budget and the auditor's expectation; investigate and corroborate every unusual movement.", None, None),
    ("REV_04", "Revenue & receivables", ("AREA_REVENUE",), ["Completeness"], "Test of details",
     "Trace a sample of despatch or delivery records for the last weeks of the year to the sales ledger to confirm completeness of revenue.", "cutoff", None),
    ("REV_05", "Revenue & receivables", ("AREA_REVENUE",), ["Occurrence"], "Test of details",
     "Presumed fraud risk in revenue: review manual journals to revenue, round-sum or unusual sales, bill-and-hold arrangements, side agreements and sales to related parties near the year end.", ("all", "all journals to revenue meeting the criteria"), None),
    ("REC_01", "Revenue & receivables", ("AREA_RECEIVABLES",), ["Existence"], "External confirmation",
     "Circularise a sample of trade receivables (positive confirmation); follow up non-replies with alternative procedures (subsequent receipts, invoices and delivery evidence).", "mus", "receivables"),
    ("REC_02", "Revenue & receivables", ("AREA_RECEIVABLES",), ["Accuracy / valuation"], "Test of details",
     "Test subsequent receipts against year-end receivable balances and review credit notes issued after the year end.", "mus", "receivables"),
    ("REC_03", "Revenue & receivables", ("AREA_RECEIVABLES",), ["Accuracy / valuation"], "Inspection",
     "Review the aged receivables listing and the basis of the impairment / expected-credit-loss allowance under the reporting framework; challenge the inputs and recompute.", None, None),
    # Inventory
    ("INV_01", "Inventory", ("AREA_INVENTORIES",), ["Existence", "Completeness"], "Observation",
     "Attend and observe the year-end stock count; evaluate management's count instructions, test counts both ways between the floor and the count sheets, and record cut-off information.", ("all", "all count locations"), None),
    ("INV_02", "Inventory", ("AREA_INVENTORIES",), ["Existence", "Completeness"], "Test of details",
     "Agree test counts to the final stock listing, and a sample from the listing back to the physical stock.", "mus", "inventories"),
    ("INV_03", "Inventory", ("AREA_INVENTORIES",), ["Accuracy / valuation"], "Test of details",
     "Test the cost of a sample of inventory lines to supplier invoices and the costing method, and recompute the extensions and totals.", "mus", "inventories"),
    ("INV_04", "Inventory", ("AREA_INVENTORIES",), ["Accuracy / valuation"], "Inspection",
     "Review slow-moving and obsolete lines and compare carrying cost with net realisable value using post-year-end selling prices.", None, None),
    ("INV_05", "Inventory", ("AREA_INVENTORIES",), ["Cut-off"], "Test of details",
     "Cut-off: agree the last goods-received and goods-despatched documents before and the first after the year end to the correct period.", "cutoff", None),
    # Property, plant & equipment
    ("PPE_01", "Property, plant & equipment", ("AREA_PPE",), ["Existence", "Rights & obligations"], "Test of details",
     "Vouch additions to invoices and proof of ownership; inspect a sample of major assets on the register and trace a sample of physical assets back to the register.", "mus", "ppe"),
    ("PPE_02", "Property, plant & equipment", ("AREA_PPE",), ["Accuracy / valuation"], "Recalculation",
     "Recalculate the depreciation charge by class against the stated policy, useful lives and residual values; review disposals and the profit or loss on them.", None, None),
    ("PPE_03", "Property, plant & equipment", ("AREA_PPE",), ["Accuracy / valuation"], "Inquiry",
     "Consider indicators of impairment and, where revalued, the basis and date of the valuation and its disclosure.", None, None),
    # Cash & bank
    ("CASH_01", "Cash & bank", ("AREA_CASH",), ["Existence", "Completeness"], "External confirmation",
     "Obtain bank confirmations for every bank account held during the year, including any closed during it, and facilities; agree balances to the ledger.", ("all", "all bank accounts"), None),
    ("CASH_02", "Cash & bank", ("AREA_CASH",), ["Existence", "Accuracy / valuation"], "Test of details",
     "Test the year-end bank reconciliations and trace reconciling items to subsequent bank statements; review transfers around the year end for window dressing.", ("all", "all bank accounts"), None),
    # Payables & accruals
    ("PAY_01", "Payables & accruals", ("AREA_PAYABLES",), ["Completeness"], "Test of details",
     "Search for unrecorded liabilities: test payments made and invoices received after the year end and trace them to the correct period.", "mus", "payables"),
    ("PAY_02", "Payables & accruals", ("AREA_PAYABLES",), ["Completeness", "Accuracy / valuation"], "Test of details",
     "Reconcile a sample of supplier statements to the ledger and investigate differences; test the basis of material accruals.", "mus", "payables"),
    ("PAY_03", "Payables & accruals", ("AREA_PAYABLES",), ["Cut-off"], "Test of details",
     "Cut-off: agree goods and services received either side of the year end to the period in which the liability is recorded.", "cutoff", None),
    # Borrowings & financing
    ("BOR_01", "Borrowings & financing", ("AREA_BORROWINGS",), ["Completeness", "Existence"], "External confirmation",
     "Confirm balances, terms, security and covenants directly with every lender.", ("all", "all lenders"), None),
    ("BOR_02", "Borrowings & financing", ("AREA_BORROWINGS",), ["Accuracy / valuation"], "Recalculation",
     "Recompute interest and finance costs for the year and check the capitalisation or expensing of costs.", None, None),
    ("BOR_03", "Borrowings & financing", ("AREA_BORROWINGS",), ["Classification", "Presentation & disclosure"], "Inspection",
     "Test the split between current and non-current against repayment terms; review covenant compliance and the disclosures.", None, None),
    # Taxation
    ("TAX_01", "Taxation", ("AREA_TAX",), ["Accuracy / valuation", "Completeness"], "Recalculation",
     "Recompute the current tax charge and deferred tax from the audited profit, testing disallowable items and allowances against the legislation in force.", None, None),
    ("TAX_02", "Taxation", ("AREA_TAX",), ["Completeness"], "Inspection",
     "Agree tax payments and balances to the tax authority's statements and returns; review correspondence for open queries, assessments and penalties.", None, None),
    # Equity & dividends
    ("EQ_01", "Equity & dividends", ("AREA_EQUITY",), [], "Inspection",
     "Agree dividends and other equity movements to board and shareholder approvals and the constitution; confirm share capital to the register and test the legality of distributions.", None, None),
    # Related parties
    ("REL_01", "Related parties", ("FLAG_RELATED",), ["Completeness"], "Inquiry",
     "Obtain a list of related parties and their transactions and balances from management and those charged with governance; compare with the previous year and with the accounts flagged in the ledger.", None, None),
    ("REL_02", "Related parties", ("FLAG_RELATED",), ["Completeness"], "Inspection",
     "Review the ledger, minutes, bank statements and confirmations for related-party transactions not on management's list.", ("all", "all flagged accounts"), None),
    ("REL_03", "Related parties", ("FLAG_RELATED",), ["Accuracy / valuation", "Presentation & disclosure"], "External confirmation",
     "Confirm balances with the related parties, test the terms and commercial rationale, and agree the disclosures.", ("all", "all related-party balances"), None),
    # Going concern
    ("GC_01", "Going concern", ("FLAG_GOING_CONCERN",), [], "Inquiry",
     "Obtain management's going-concern assessment and cash-flow forecast covering at least twelve months from the date of approval; discuss plans and the period assessed.", None, None),
    ("GC_02", "Going concern", ("FLAG_GOING_CONCERN",), [], "Recalculation",
     "Test the arithmetic and key assumptions of the forecast against history and post-year-end results; run sensitivities on the main assumptions.", None, None),
    ("GC_03", "Going concern", ("FLAG_GOING_CONCERN",), [], "Inspection",
     "Review post-year-end trading, facilities, covenants and any written support from shareholders or lenders; consider the disclosure and the effect on the audit report.", None, None),
    # Journals & management override
    ("JE_01", "Journals & management override", ("STD_OVERRIDE",), ["Occurrence", "Accuracy / valuation", "Classification"], "Test of details",
     "Obtain the full journal listing and agree it to the trial balance; select journals by risk criteria (unusual accounts, round sums, period-end and post-closing entries, entries by senior management, little-used accounts) and vouch them to support.", ("all", "all journals meeting the risk criteria"), None),
    ("JE_02", "Journals & management override", ("STD_OVERRIDE",), ["Accuracy / valuation"], "Inspection",
     "Review accounting estimates for bias and perform a retrospective review of last year's significant estimates against outcomes.", None, None),
    ("JE_03", "Journals & management override", ("STD_OVERRIDE",), ["Occurrence", "Classification"], "Inquiry",
     "For significant transactions outside the normal course of business, understand and document the business rationale.", None, None),
    # Laws, regulations & compliance
    ("COMP_01", "Laws, regulations & compliance", ("STD_COMPLIANCE",), [], "Inquiry",
     "Enquire of management and those charged with governance about compliance with laws and regulations that affect the statements and about any known or suspected non-compliance.", None, None),
    ("COMP_02", "Laws, regulations & compliance", ("STD_COMPLIANCE",), [], "Inspection",
     "Inspect correspondence with regulators and the tax authority and the minutes; consider the effect of any non-compliance on the statements.", None, None),
    # Presentation & disclosure
    ("PRES_01", "Presentation & disclosure", ("FLAG_PRESENTATION",), [], "Inspection",
     "Resolve every unbalanced and unmapped trial-balance item before the statements are drawn; agree the statements and notes to the final trial balance.", None, None),
    ("PRES_02", "Presentation & disclosure", ("FLAG_PRESENTATION", "FLAG_OPENING"), [], "Inspection",
     "Complete the disclosure checklist for the reporting framework and agree comparatives to the prior-year signed statements.", None, None),
    ("OPEN_01", "Presentation & disclosure", ("FLAG_OPENING",), [], "Inspection",
     "Agree opening balances to the prior-year signed financial statements and working papers; where there is no prior auditor's work or no comparatives, obtain other evidence of the opening position.", None, None),
    # Estimates & provisions
    ("EST_01", "Estimates & provisions", ("FLAG_ESTIMATES",), [], "Inspection",
     "Obtain an analysis of the large 'other' balances, vouch the material items to support, and reclassify where they belong elsewhere.", "mus", "other_expenses"),
    ("EST_02", "Estimates & provisions", ("FLAG_ESTIMATES",), [], "Inquiry",
     "Test the basis, judgements and consistency of provisions and accruals and evaluate them for management bias.", None, None),
    # Areas the app does not build risks for from the figures: used for risks the team or the AI adds
    ("PAYR_01", "Payroll & employee costs", None, ["Occurrence", "Accuracy / valuation"], "Test of details",
     "Agree a sample of employees from the payroll to personnel files, contracts and payment, and a sample from personnel files to payroll (existence and completeness).", "payroll", None),
    ("PAYR_02", "Payroll & employee costs", None, ["Completeness", "Accuracy / valuation"], "Recalculation",
     "Reconcile payroll totals to the ledger and to the statutory returns and recompute a sample of gross-to-net calculations.", None, None),
    ("IT_01", "IT & systems", None, [], "Inquiry",
     "Understand the IT systems relevant to financial reporting and the controls over access and change; decide whether reliance on system reports is possible.", None, None),
    ("IT_02", "IT & systems", None, ["Accuracy / valuation", "Completeness"], "Test of details",
     "Test the completeness and accuracy of system reports used as audit evidence (information produced by the entity).", None, None),
]
SIGNIFICANT_PROC = ("SIG_01", "Planning",
                    "Significant risk: document the specific response designed for it, include a test of details responsive to it (analytical procedures alone are not enough), and have the engagement partner review the work.")
FALLBACK_PROC = ("GEN_01", "Planning",
                 "Design and document specific procedures for this risk (nature, timing and extent), linked to the assertions it relates to.")


# ------------------------------------------------------------------ models
class RiskProcedure(db.Model):
    __tablename__ = "risk_procedure"
    id = db.Column(db.Integer, primary_key=True)
    engagement_id = db.Column(db.Integer, db.ForeignKey("engagement.id"), nullable=False, index=True)
    risk_id = db.Column(db.Integer, db.ForeignKey("audit_risk.id"), nullable=False, index=True)
    lib_key = db.Column(db.String(20))
    kind = db.Column(db.String(30), default="Test of details")
    assertions = db.Column(db.String(300))
    text = db.Column(db.Text, nullable=False)
    sample_size = db.Column(db.Integer)
    sample_basis = db.Column(db.Text)
    source = db.Column(db.String(10), default="Library")           # Library / Manual
    assigned_to_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    due_date = db.Column(db.Date)
    status = db.Column(db.String(20), default="Not Started")
    conclusion = db.Column(db.String(40))
    conclusion_note = db.Column(db.Text)
    workpaper_ref = db.Column(db.String(60))
    prepared_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    prepared_at = db.Column(db.DateTime)
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    reviewed_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    risk = db.relationship("AuditRisk", backref=db.backref("procedures", lazy=True))
    assigned_to = db.relationship("User", foreign_keys=[assigned_to_id])
    prepared_by = db.relationship("User", foreign_keys=[prepared_by_id])
    reviewed_by = db.relationship("User", foreign_keys=[reviewed_by_id])

    @property
    def assertion_list(self):
        return [a.strip() for a in (self.assertions or "").split(",") if a.strip()]

    @property
    def is_closed(self):
        return self.status in ("Done", "N/A")

    @property
    def is_overdue(self):
        return bool(self.due_date and not self.is_closed and self.due_date < date.today())


# ------------------------------------------------------------------ sampling
def _tolerable_misstatement(data):
    mat = data.get("materiality") or {}
    if mat.get("performance"):
        return mat["performance"], "performance materiality"
    if mat.get("overall"):
        return mat["overall"] * PERFORMANCE_FRACTION, f"{int(PERFORMANCE_FRACTION * 100)}% of overall materiality"
    base = max(abs(data["cur"]["revenue"]), abs(data["cur"]["total_assets"]), 1.0)
    return base * FALLBACK_TM_SHARE, "materiality not set: 0.5% of the larger of revenue and total assets"


def _money(v):
    return f"{round(v):,}"


def sample_for(spec, bal, risk, data):
    """(sample_size | None, basis text) for one library entry on one risk."""
    if spec is None:
        return None, ""
    if spec == "cutoff":
        return CUTOFF_SAMPLE, f"{CUTOFF_SAMPLE} items on each side of the year end."
    if spec == "payroll":
        return PAYROLL_SAMPLE, f"{PAYROLL_SAMPLE} employees in each direction, selected across the year."
    if isinstance(spec, tuple):
        return None, spec[1][0].upper() + spec[1][1:] + "."
    if spec == "mus":
        pop = abs(data["cur"].get(bal, 0.0) or 0.0)
        tm, tm_why = _tolerable_misstatement(data)
        factor = SIGNIFICANT_FACTOR if risk.is_significant else CONFIDENCE_FACTOR.get(risk.rating, 2.3)
        label = bal.replace("_", " ")
        if pop <= 0:
            return None, f"No {label} balance on the trial balance; no sample needed."
        if pop <= tm:
            return None, f"The {label} balance of {_money(pop)} is below tolerable misstatement of {_money(tm)} ({tm_why}): no sample needed beyond analytical review."
        n = min(MAX_SAMPLE, max(MIN_SAMPLE, math.ceil(pop * factor / tm)))
        capped = " (capped at the firm's maximum)" if math.ceil(pop * factor / tm) > MAX_SAMPLE else ""
        return n, (f"About {n} items{capped} by monetary-unit sampling: {label} {_money(pop)} x confidence factor {factor} / tolerable misstatement {_money(tm)} ({tm_why}); "
                   f"{risk.rating} risk. Test every item above {_money(tm)} individually as well.")
    return None, ""


# ------------------------------------------------------------------ building the plan
def matching_entries(risk):
    """The library entries that respond to this risk. A risk the app built itself carries a rule key, and only the entries written for that key apply.
    A risk the team or the AI added has no key: the entries for its area apply when they cover one of its assertions (an entry with no assertions
    applies to all of them)."""
    out = []
    risk_assertions = set(risk.assertion_list)
    for key, area, keys, assertions, kind, text, spec, bal in LIB:
        if area != risk.area:
            continue
        if risk.key is not None:
            if keys is not None and risk.key not in keys:
                continue
        elif assertions and not (set(assertions) & risk_assertions):
            continue
        out.append((key, assertions, kind, text, spec, bal))
    return out


def build_plan(engagement, data):
    """Add the missing procedures for every accepted risk. Returns (added, risks_without_library_match)."""
    from risk_engine import AuditRisk
    risks = AuditRisk.query.filter_by(engagement_id=engagement.id, status="Accepted").order_by(AuditRisk.id).all()
    added, generic = 0, []
    for risk in risks:
        existing = {p.lib_key for p in RiskProcedure.query.filter_by(risk_id=risk.id).all() if p.lib_key}
        entries = matching_entries(risk)
        planned = []
        for key, assertions, kind, text, spec, bal in entries:
            planned.append((key, assertions or risk.assertion_list, kind, text, spec, bal))
        if risk.is_significant:
            planned.append((SIGNIFICANT_PROC[0], risk.assertion_list, SIGNIFICANT_PROC[1], SIGNIFICANT_PROC[2], None, None))
        if not entries:
            generic.append(risk)
            planned.append((FALLBACK_PROC[0], risk.assertion_list, FALLBACK_PROC[1], FALLBACK_PROC[2], None, None))
        for key, assertions, kind, text, spec, bal in planned:
            if key in existing:
                continue
            n, basis = sample_for(spec, bal, risk, data)
            db.session.add(RiskProcedure(engagement_id=engagement.id, risk_id=risk.id, lib_key=key, kind=kind, assertions=", ".join(assertions), text=text,
                                         sample_size=n, sample_basis=basis, source="Library", status="Not Started"))
            added += 1
    return added, generic


def recalc_samples(engagement, data):
    """Recompute sample sizes for library procedures that are not yet started or in progress (materiality or balances may have changed)."""
    n_changed = 0
    spec_by_key = {e[0]: (e[6], e[7]) for e in LIB}
    for p in RiskProcedure.query.filter_by(engagement_id=engagement.id, source="Library").all():
        if p.status in ("Done", "N/A") or p.lib_key not in spec_by_key:
            continue
        spec, bal = spec_by_key[p.lib_key]
        n, basis = sample_for(spec, bal, p.risk, data)
        if (n, basis) != (p.sample_size, p.sample_basis):
            p.sample_size, p.sample_basis = n, basis
            n_changed += 1
    return n_changed


# ------------------------------------------------------------------ the checks the app makes itself
def review_plan(engagement):
    """Rule-based checks on the plan. Returns {"groups": [...], "issues": [...], "totals": {...}}."""
    from risk_engine import AuditRisk
    accepted = AuditRisk.query.filter_by(engagement_id=engagement.id, status="Accepted").all()
    accepted.sort(key=lambda r: (-r.score, r.area or ""))
    groups, issues = [], []
    all_procs = RiskProcedure.query.filter_by(engagement_id=engagement.id).all()
    by_risk = {}
    for p in all_procs:
        by_risk.setdefault(p.risk_id, []).append(p)
    accepted_ids = {r.id for r in accepted}
    orphans = [p for p in all_procs if p.risk_id not in accepted_ids]
    for r in accepted:
        procs = sorted(by_risk.get(r.id, []), key=lambda p: p.id)
        live = [p for p in procs if p.status != "N/A"]
        done = [p for p in live if p.status == "Done"]
        gaps = []
        if not live:
            gaps.append("No procedure responds to this risk yet.")
        else:
            if r.is_significant and not any(p.kind in EVIDENCE_KINDS for p in live):
                gaps.append("A significant or fraud risk needs a test of details (or other direct evidence), not analytical procedures or inquiry alone.")
            covered = set()
            for p in live:
                covered |= set(p.assertion_list)
            missing = [a for a in r.assertion_list if a not in covered]
            if missing and any(p.assertion_list for p in live):
                gaps.append("No procedure covers: " + ", ".join(missing) + ".")
        for p in procs:
            if p.status == "Done" and not p.conclusion:
                gaps.append(f"A finished procedure has no conclusion ({p.lib_key or 'manual'}).")
        groups.append({"risk": r, "procedures": procs, "gaps": gaps, "progress": (round(100 * len(done) / len(live)) if live else 0),
                       "done": len(done), "live": len(live)})
        for g in gaps:
            issues.append({"risk": r, "text": g})
    flat = [p for p in all_procs if p.risk_id in accepted_ids]
    live_all = [p for p in flat if p.status != "N/A"]
    totals = {"risks": len(accepted), "procedures": len(live_all), "done": sum(1 for p in live_all if p.status == "Done"),
              "unassigned": sum(1 for p in live_all if not p.assigned_to_id and not p.is_closed), "overdue": sum(1 for p in live_all if p.is_overdue),
              "awaiting_review": sum(1 for p in live_all if p.status == "Done" and not p.reviewed_by_id),
              "unresolved": sum(1 for p in live_all if p.conclusion == "Exceptions noted - unresolved"),
              "uncovered": sum(1 for g in groups if not g["live"]), "orphans": len(orphans)}
    totals["progress"] = round(100 * totals["done"] / totals["procedures"]) if totals["procedures"] else 0
    return {"groups": groups, "issues": issues, "totals": totals, "orphans": orphans}


# ------------------------------------------------------------------ routes
def _engagement_or_403(engagement_id):
    from models import Engagement
    import engagements as eng
    engagement = Engagement.query.get_or_404(engagement_id)
    eng._ensure_engagement_access(engagement)
    return engagement


def _back(engagement_id):
    return redirect(url_for("engagements.view_engagement", engagement_id=engagement_id, tab="risks") + "#planned-procedures")


def _proc_or_404(engagement_id, pid):
    p = RiskProcedure.query.filter_by(id=pid, engagement_id=engagement_id).first()
    if p is None:
        abort(404)
    return p


def _team(engagement):
    seen, out = set(), []
    for u in [engagement.partner, engagement.manager] + list(engagement.team_members or []):
        if u is not None and u.id not in seen and getattr(u, "is_active_flag", True) is not False:
            seen.add(u.id)
            out.append(u)
    return out


def _parse_date(text):
    try:
        return datetime.strptime((text or "").strip(), "%Y-%m-%d").date() if (text or "").strip() else None
    except ValueError:
        return None


@procplan_bp.app_context_processor
def _inject():
    def procplan_ctx(engagement):
        plan = review_plan(engagement)
        return {"plan": plan, "team": _team(engagement), "statuses": STATUSES, "conclusions": CONCLUSIONS, "kinds": KINDS,
                "today": date.today(), "can_review_own": current_user.role in ("admin", "partner")}
    return {"procplan_ctx": procplan_ctx}


@procplan_bp.route("/<int:engagement_id>/procedures/build", methods=["POST"])
@login_required
def build(engagement_id):
    engagement = _engagement_or_403(engagement_id)
    from risk_engine import analyse, AuditRisk
    if not AuditRisk.query.filter_by(engagement_id=engagement_id, status="Accepted").count():
        flash("Accept at least one risk on the register first; the procedures are built from the accepted risks.", "warning")
        return _back(engagement_id)
    data = analyse(engagement)
    if not data.get("ok"):
        flash(data.get("reason") or "Nothing to plan from yet.", "warning")
        return _back(engagement_id)
    added, generic = build_plan(engagement, data)
    db.session.commit()
    msg = f"{added} procedure(s) added to the plan." if added else "Nothing new to add: every accepted risk already has its procedures."
    if generic:
        msg += f" {len(generic)} risk(s) had no library match, so a placeholder was added: write their procedures in."
    flash(msg, "success" if added else "info")
    return _back(engagement_id)


@procplan_bp.route("/<int:engagement_id>/procedures/recalc", methods=["POST"])
@login_required
def recalc(engagement_id):
    engagement = _engagement_or_403(engagement_id)
    from risk_engine import analyse
    data = analyse(engagement)
    if not data.get("ok"):
        flash(data.get("reason") or "No trial balance.", "warning")
        return _back(engagement_id)
    n = recalc_samples(engagement, data)
    db.session.commit()
    flash(f"Sample sizes recalculated: {n} changed (finished procedures are never changed)." if n else "Sample sizes are already up to date.", "info")
    return _back(engagement_id)


@procplan_bp.route("/<int:engagement_id>/procedures/assign", methods=["POST"])
@login_required
def assign_bulk(engagement_id):
    engagement = _engagement_or_403(engagement_id)
    uid = request.form.get("user_id", type=int)
    if uid not in {u.id for u in _team(engagement)}:
        flash("Choose someone on the engagement team.", "danger")
        return _back(engagement_id)
    due = _parse_date(request.form.get("due_date"))
    n = 0
    for p in RiskProcedure.query.filter_by(engagement_id=engagement_id).all():
        if p.risk.status == "Accepted" and not p.assigned_to_id and not p.is_closed:
            p.assigned_to_id = uid
            if due and not p.due_date:
                p.due_date = due
            n += 1
    db.session.commit()
    flash(f"{n} unassigned procedure(s) assigned.", "success")
    return _back(engagement_id)


@procplan_bp.route("/<int:engagement_id>/procedures/<int:pid>/save", methods=["POST"])
@login_required
def save(engagement_id, pid):
    engagement = _engagement_or_403(engagement_id)
    p = _proc_or_404(engagement_id, pid)
    f = request.form
    was = p.status
    if f.get("text", "").strip():
        p.text = f["text"].strip()
    status = f.get("status")
    if status in STATUSES:
        p.status = status
    uid = f.get("assigned_to_id", type=int)
    p.assigned_to_id = uid if uid in {u.id for u in _team(engagement)} else None
    p.due_date = _parse_date(f.get("due_date"))
    n = f.get("sample_size", type=int)
    p.sample_size = n if (n and n > 0) else None
    p.conclusion = f.get("conclusion") if f.get("conclusion") in CONCLUSIONS else p.conclusion
    p.conclusion_note = (f.get("conclusion_note") or "").strip()
    p.workpaper_ref = (f.get("workpaper_ref") or "").strip()[:60]
    if p.status == "Done" and was != "Done":
        p.prepared_by_id, p.prepared_at = current_user.id, datetime.utcnow()
    if p.status == "Done" and not p.conclusion:
        flash("Marked done, but it still needs a conclusion before it can be reviewed.", "warning")
    p.reviewed_by_id = p.reviewed_at = None          # any change clears the review, as everywhere else in the app
    db.session.commit()
    return _back(engagement_id)


@procplan_bp.route("/<int:engagement_id>/procedures/<int:pid>/review", methods=["POST"])
@login_required
def review(engagement_id, pid):
    _engagement_or_403(engagement_id)
    p = _proc_or_404(engagement_id, pid)
    if p.status != "Done" or not p.conclusion:
        flash("Only a finished procedure with a conclusion can be reviewed.", "danger")
    elif p.prepared_by_id == current_user.id and current_user.role not in ("admin", "partner"):
        flash("A procedure must be reviewed by someone other than the person who did it.", "danger")
    else:
        p.reviewed_by_id, p.reviewed_at = current_user.id, datetime.utcnow()
        db.session.commit()
    return _back(engagement_id)


@procplan_bp.route("/<int:engagement_id>/procedures/<int:pid>/unreview", methods=["POST"])
@login_required
def unreview(engagement_id, pid):
    _engagement_or_403(engagement_id)
    p = _proc_or_404(engagement_id, pid)
    p.reviewed_by_id = p.reviewed_at = None
    db.session.commit()
    return _back(engagement_id)


@procplan_bp.route("/<int:engagement_id>/procedures/<int:pid>/delete", methods=["POST"])
@login_required
def delete(engagement_id, pid):
    _engagement_or_403(engagement_id)
    db.session.delete(_proc_or_404(engagement_id, pid))
    db.session.commit()
    flash("Procedure removed.", "info")
    return _back(engagement_id)


@procplan_bp.route("/<int:engagement_id>/procedures/add", methods=["POST"])
@login_required
def add(engagement_id):
    _engagement_or_403(engagement_id)
    from risk_engine import AuditRisk
    risk = AuditRisk.query.filter_by(id=request.form.get("risk_id", type=int), engagement_id=engagement_id, status="Accepted").first()
    text = (request.form.get("text") or "").strip()
    if risk is None or not text:
        flash("Choose an accepted risk and describe the procedure.", "danger")
        return _back(engagement_id)
    kind = request.form.get("kind") if request.form.get("kind") in KINDS else "Test of details"
    n = request.form.get("sample_size", type=int)
    db.session.add(RiskProcedure(engagement_id=engagement_id, risk_id=risk.id, kind=kind, text=text, assertions=", ".join(risk.assertion_list),
                                 sample_size=n if (n and n > 0) else None, source="Manual", status="Not Started"))
    db.session.commit()
    flash("Procedure added.", "success")
    return _back(engagement_id)


@procplan_bp.route("/<int:engagement_id>/procedures/export.xlsx")
@login_required
def export_xlsx(engagement_id):
    engagement = _engagement_or_403(engagement_id)
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    plan = review_plan(engagement)
    wb = Workbook()
    ws = wb.active
    ws.title = "Audit plan"
    ws.append([f"{engagement.client.name} - {engagement.title}: planned audit procedures by risk"])
    ws["A1"].font = Font(bold=True, size=13, color="0F2942")
    ws.append([])
    head = ["Risk", "Area", "Rating", "Type", "Assertions", "Procedure", "Kind", "Sample", "Sample basis", "Assigned to", "Due", "Status", "Conclusion", "Prepared by", "Reviewed by", "WP ref"]
    ws.append(head)
    for c in ws[3]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="0F2942")
    for g in plan["groups"]:
        r = g["risk"]
        for p in g["procedures"]:
            ws.append([r.description, r.area, f"{r.rating} ({r.score})", r.risk_type, p.assertions, p.text, p.kind, p.sample_size, p.sample_basis,
                       p.assigned_to.name if p.assigned_to else "", p.due_date, p.status, p.conclusion or "",
                       p.prepared_by.name if p.prepared_by else "", p.reviewed_by.name if p.reviewed_by else "", p.workpaper_ref or ""])
    for col, w in zip("ABCDEFGHIJKLMNOP", (40, 22, 12, 12, 24, 60, 18, 8, 50, 16, 12, 12, 22, 16, 16, 12)):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=4):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A4"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"Planned procedures - {engagement.client.name}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
