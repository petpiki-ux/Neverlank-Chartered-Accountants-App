"""Cyber and AI governance for clients.

1. On an engagement (Overview tab): the IT and cyber section an auditor needs under ISA 315 (how the client uses IT and what could go
   wrong), and the cyber-incident impact checklist for the financial statements (IAS 37, IAS 10, impairment, going concern, ISA 250 ...).
   "Add to risk register" turns the weak answers into suggested risks on the Risks tab (they arrive as Suggested; the team accepts or
   rejects them like any other).
2. A client cyber-readiness review: the article's seven board questions and 90-day plan as a scored questionnaire per client, with a
   Word report for the client.

Everything here is arithmetic and wording the app does itself. No AI is used, so nothing leaves the system.
"""
import io
import json
from collections import OrderedDict
from datetime import date, datetime

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from extensions import db

cyberclient_bp = Blueprint("cyberclient", __name__)

ANSWERS = ["Yes", "Partly", "No", "Unknown"]
SCORES = {"Yes": 1.0, "Partly": 0.5, "No": 0.0, "Unknown": 0.0}


# ------------------------------------------------------------------ models
class EngagementCyber(db.Model):
    __tablename__ = "cyber_engagement"
    id = db.Column(db.Integer, primary_key=True)
    engagement_id = db.Column(db.Integer, db.ForeignKey("engagement.id"), nullable=False, unique=True, index=True)
    it_json = db.Column(db.Text)
    impact_json = db.Column(db.Text)
    incident_occurred = db.Column(db.Date)
    incident_discovered = db.Column(db.Date)
    incident_note = db.Column(db.Text)
    updated_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_by = db.relationship("User", foreign_keys=[updated_by_id])

    @property
    def it(self):
        return _loads(self.it_json)

    @property
    def impact(self):
        return _loads(self.impact_json)


class ClientCyberReview(db.Model):
    __tablename__ = "cyber_client_review"
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("client.id"), nullable=False, index=True)
    assessed_on = db.Column(db.Date, default=date.today)
    assessed_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    answers_json = db.Column(db.Text)
    notes = db.Column(db.Text)
    score = db.Column(db.Float)
    rating = db.Column(db.String(12))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    client = db.relationship("Client")
    assessed_by = db.relationship("User", foreign_keys=[assessed_by_id])

    @property
    def answers(self):
        return _loads(self.answers_json)


def _loads(text):
    try:
        return json.loads(text) if text else {}
    except ValueError:
        return {}


# ------------------------------------------------------------------ engagement: ISA 315 IT and cyber section
# key, question, key control?, concern when answered Yes (reliance / incident) instead of when answered No
IT_QUESTIONS = [
    ("it_mfa", "Two-factor sign-in is on for accounting, payroll, e-mail and online banking.", True, False),
    ("it_access", "Access to key systems is approved, reviewed, and removed when someone leaves (interns and contractors included).", True, False),
    ("it_priv", "Administrator access is limited to a few named people and their activity is monitored.", False, False),
    ("it_change", "Changes to the accounting system and to spreadsheets used for reporting are authorised and tested.", True, False),
    ("it_backup", "Backups are taken, one copy is kept offline, and a restore has been tested.", False, False),
    ("it_third", "Where systems are run by others (cloud, outsourced IT), management obtains assurance about them.", False, False),
    ("it_patch", "Systems and the website receive security updates promptly.", False, False),
    ("it_bank", "Changes to bank details are confirmed by call-back and payments need a second approver.", True, False),
    ("it_ai", "Any AI tools used in finance work have an owner, a policy and human review of their output.", False, False),
    ("it_law", "Data protection duties are met (licence, Data Protection Officer, breach notification plan).", True, False),
    ("it_reports", "Management relies on system-generated reports for key figures (debtors, stock, payroll, revenue).", False, True),
    ("it_incident", "A cyber incident happened during the period or since the year end.", False, True),
]

IMPACT_ITEMS = [
    ("ias37", "Provisions and contingent liabilities (IAS 37)", "Claims, fines and customer compensation may need a provision or disclosure. Future operating losses are not provided for."),
    ("ias37r", "Insurance reimbursement (IAS 37)", "A reimbursement is recognised only when receipt is virtually certain, so a submitted claim is not yet an asset."),
    ("ias10", "Events after the reporting period (IAS 10)", "Adjusting or non-adjusting? See the dates guidance above."),
    ("ias36", "Impairment (IAS 36, IFRS 9)", "Lost customers, damaged systems or a long outage can affect asset values and receivables."),
    ("gc", "Going concern (IAS 1, ISA 570)", "Length of outage, cash effect and ability to trade. Consider management's assessment."),
    ("isa250", "Laws and regulations (ISA 250)", "Breach notification to POTRAZ and other regulators, licence conditions, possible fines."),
    ("isa240", "Fraud risk and reliance on system reports (ISA 240, ISA 315)", "Could the attack have changed records or payments? Can system reports still be relied on?"),
    ("disc", "Disclosure", "Nature of the incident, estimated financial effect, uncertainties."),
]
IMPACT_STATUSES = ["Not considered", "No impact", "Impact - see note"]


def it_assessment(it):
    """{'level', 'concerns': [(question, answer)], 'reliance', 'incident', 'response'} from the saved answers."""
    concerns, score = [], 0.0
    reliance = (it.get("it_reports") or {}).get("a") == "Yes"
    incident = (it.get("it_incident") or {}).get("a") == "Yes"
    key_weak = False
    for key, text, is_key, invert in IT_QUESTIONS:
        if invert:
            continue
        a = (it.get(key) or {}).get("a") or "Unknown"
        if a in ("No", "Unknown"):
            score += 1.0
            concerns.append((text, a))
            key_weak = key_weak or (is_key and key in ("it_access", "it_change"))
        elif a == "Partly":
            score += 0.5
            concerns.append((text, a))
    answered = any((it.get(k) or {}).get("a") for k, *_ in IT_QUESTIONS)
    if not answered:
        level = "Not assessed"
    elif score >= 4 or (reliance and key_weak):
        level = "Elevated"
    elif score >= 2:
        level = "Moderate"
    else:
        level = "Low"
    if level == "Not assessed":
        response = "Answer the questions above to see the suggested approach."
    elif reliance and level in ("Elevated", "Moderate"):
        response = ("Management relies on system reports and the IT controls over them are not all in place: test the IT general controls (access, change, operations) "
                    "before relying on those reports, or plan to test the reports' completeness and accuracy directly (ISA 315, ISA 330).")
    elif reliance:
        response = "Management relies on system reports: obtain evidence that access and change controls worked in the period, then rely on the reports."
    elif level in ("Elevated", "Moderate"):
        response = "Plan substantive procedures that do not depend on system reports, and consider the effect on the fraud risk assessment (ISA 240)."
    else:
        response = "No special IT response indicated by these answers."
    if incident:
        response += " An incident is reported: complete the impact checklist below and consider ISA 250 and ISA 570."
    return {"level": level, "concerns": concerns, "reliance": reliance, "incident": incident, "response": response}


def ias10_guidance(occurred, discovered, period_end):
    """Plain-words guidance on how an incident sits against the year end. Guidance, not a conclusion."""
    if not period_end:
        return "Set the engagement's period end to see how the incident dates compare with it."
    if not occurred and not discovered:
        return "Enter the dates below to see how the incident sits against the year end."
    occ = occurred or discovered
    disc = discovered or occurred
    if occ > period_end:
        return ("The incident happened after the period end. This is normally a non-adjusting event: disclose its nature and an estimate of its financial effect if it is material (IAS 10). "
                "Do not adjust the figures, but consider going concern if the effect is serious.")
    if disc > period_end:
        return ("The incident happened before the period end but was found afterwards. Information found after the period end can give evidence of conditions that existed at the period end, "
                "so adjustment may be needed (IAS 10): consider provisions, impairment and cut-off, and ask when management first had any warning.")
    return "The incident was known within the period, so it is part of the period's results: consider provisions, contingencies, impairment and disclosure."


def december_year_end(engagement):
    pe = getattr(engagement, "period_end", None)
    return bool(pe and pe.month == 12 and pe.day == 31 and date.today().month in (12, 1, 2, 3))


def get_cyber(engagement_id, create=False):
    row = EngagementCyber.query.filter_by(engagement_id=engagement_id).first()
    if row is None and create:
        row = EngagementCyber(engagement_id=engagement_id)
        db.session.add(row)
        db.session.flush()
    return row


@cyberclient_bp.app_context_processor
def _inject():
    def cyber_ctx(engagement):
        row = get_cyber(engagement.id)
        it = row.it if row else {}
        return {"row": row, "it": it, "questions": IT_QUESTIONS, "answers": ANSWERS, "assessment": it_assessment(it),
                "impact_items": IMPACT_ITEMS, "impact": row.impact if row else {}, "impact_statuses": IMPACT_STATUSES,
                "ias10": ias10_guidance(row.incident_occurred if row else None, row.incident_discovered if row else None, engagement.period_end),
                "dec_year_end": december_year_end(engagement)}
    return {"cyber_ctx": cyber_ctx}


def _engagement_or_403(engagement_id):
    from models import Engagement
    import engagements as eng
    engagement = Engagement.query.get_or_404(engagement_id)
    eng._ensure_engagement_access(engagement)
    return engagement


def _back(engagement_id):
    return redirect(url_for("engagements.view_engagement", engagement_id=engagement_id, tab="overview") + "#cyber-it")


def _d(text):
    try:
        return datetime.strptime((text or "").strip(), "%Y-%m-%d").date() if text else None
    except ValueError:
        return None


@cyberclient_bp.route("/engagements/<int:engagement_id>/cyber/save-it", methods=["POST"])
@login_required
def save_it(engagement_id):
    _engagement_or_403(engagement_id)
    row = get_cyber(engagement_id, create=True)
    it = {}
    for key, *_ in IT_QUESTIONS:
        a = request.form.get(key + "_a")
        if a in ANSWERS or a == "":
            it[key] = {"a": a, "c": (request.form.get(key + "_c") or "").strip()[:500]}
    row.it_json = json.dumps(it)
    row.updated_by_id, row.updated_at = current_user.id, datetime.utcnow()
    db.session.commit()
    flash("IT and cyber section saved.", "success")
    return _back(engagement_id)


@cyberclient_bp.route("/engagements/<int:engagement_id>/cyber/save-impact", methods=["POST"])
@login_required
def save_impact(engagement_id):
    _engagement_or_403(engagement_id)
    row = get_cyber(engagement_id, create=True)
    imp = {}
    for key, *_ in IMPACT_ITEMS:
        st = request.form.get(key + "_s")
        imp[key] = {"s": st if st in IMPACT_STATUSES else "Not considered", "n": (request.form.get(key + "_n") or "").strip()[:800]}
    row.impact_json = json.dumps(imp)
    row.incident_occurred = _d(request.form.get("incident_occurred"))
    row.incident_discovered = _d(request.form.get("incident_discovered"))
    row.incident_note = (request.form.get("incident_note") or "").strip()[:2000]
    row.updated_by_id, row.updated_at = current_user.id, datetime.utcnow()
    db.session.commit()
    flash("Cyber-incident impact saved.", "success")
    return _back(engagement_id)


@cyberclient_bp.route("/engagements/<int:engagement_id>/cyber/to-risks", methods=["POST"])
@login_required
def to_risks(engagement_id):
    """Suggest risks on the Risks tab from the weak answers. They arrive as Suggested; nothing is accepted for the team."""
    _engagement_or_403(engagement_id)
    from risk_engine import AuditRisk
    row = get_cyber(engagement_id)
    it = row.it if row else {}
    a = it_assessment(it)
    wanted = []
    weak_text = "; ".join(f"{t} ({ans})" for t, ans in a["concerns"][:6]) or "none"
    if a["level"] in ("Moderate", "Elevated"):
        wanted.append(("cyber_it_env", "IT and cyber", "ordinary", 4 if a["level"] == "Elevated" else 3, 3,
                       "Weaknesses in the client's IT environment may let records or reports be wrong or altered, or reduce reliance on system-generated information.",
                       f"IT environment rated {a['level']} from the ISA 315 section. Weak points: {weak_text}.", a["response"],
                       "Occurrence, Completeness, Accuracy"))
    bank = (it.get("it_bank") or {}).get("a")
    if bank in ("No", "Unknown", "Partly"):
        wanted.append(("cyber_payment_fraud", "Payments", "fraud", 3, 4,
                       "A fraudulent change of supplier bank details or a diverted payment (e-mail or voice impersonation) could cause a loss or misstatement of payables and cash.",
                       f"Answer on bank-detail call-back and dual approval: {bank}.",
                       "Test a sample of supplier bank-detail changes for call-back evidence; examine payments to recently changed accounts; review dual approval in the bank mandate.",
                       "Occurrence, Existence"))
    if a["incident"]:
        wanted.append(("cyber_incident", "Cyber incident", "significant", 3, 4,
                       "A cyber incident may need a provision or disclosure, affect asset values, post year-end events and going concern, and may have altered records.",
                       "The IT section records an incident in or after the period.",
                       "Obtain management's incident log and assessment; complete the cyber-incident impact checklist; consider ISA 250, IAS 10, IAS 37 and going concern.",
                       "Completeness, Valuation, Presentation"))
    existing = {r.key for r in AuditRisk.query.filter_by(engagement_id=engagement_id).filter(AuditRisk.key.like("cyber_%")).all()}
    added = 0
    for key, area, rtype, lk, im, desc, why, response, assertions in wanted:
        if key in existing:
            continue
        db.session.add(AuditRisk(engagement_id=engagement_id, area=area, assertions=assertions, description=desc, risk_type=rtype, likelihood=lk, impact=im,
                                 rationale=why, response=response, source="Cyber", key=key, status="Suggested"))
        added += 1
    db.session.commit()
    if added:
        flash(f"{added} risk(s) added to the Risks tab as Suggested. Accept, edit or reject them there.", "success")
    elif wanted:
        flash("Those risks are already on the Risks tab.", "info")
    else:
        flash("The answers do not point to any extra risk. Complete the section first if it is still blank.", "info")
    return redirect(url_for("engagements.view_engagement", engagement_id=engagement_id, tab="risks"))


# ------------------------------------------------------------------ client cyber-readiness review
# id, group, question, weight, action when not fully in place
READY = [
    ("r_2fa", "Access and identity", "Two-factor sign-in is on for e-mail, banking, accounting, payroll and website administration.", 3,
     "Turn on two-factor sign-in on those five first; it stops most account take-overs."),
    ("r_leavers", "Access and identity", "Leavers' access (staff, interns, contractors) is removed on their last day.", 3,
     "Keep a leaver checklist and remove access on the last day, including bank portals, e-mail and shared passwords."),
    ("r_priv", "Access and identity", "Few people have administrator rights, and the list is reviewed at least once a year.", 2,
     "List who has administrator rights and remove what is not needed."),
    ("r_review", "Access and identity", "Someone reviews who has access to key systems at least every six months.", 2,
     "Hold a six-monthly access review and keep the signed result."),
    ("r_callback", "Payments", "Changes to supplier or customer bank details are confirmed by phoning a number already on file.", 3,
     "Make a call-back to a known number compulsory for every bank-detail change; a familiar voice is no longer proof."),
    ("r_dual", "Payments", "Payments need a second approver, and no one person can create a supplier, approve the invoice and release the payment.", 3,
     "Separate creating suppliers, approving invoices and releasing payments, and require two approvers on the bank mandate."),
    ("r_alerts", "Payments", "Payment alerts go to someone other than the person who releases payments.", 2,
     "Send bank alerts to a second person."),
    ("r_backup", "Resilience", "A backup has been restored in a test within the last 12 months and the time it took is known.", 3,
     "Restore a backup to a test machine, time it and record the result."),
    ("r_offline", "Resilience", "One backup copy is kept offline or otherwise out of an intruder's reach.", 2,
     "Keep one backup copy offline or in a separate account that normal logins cannot change."),
    ("r_downtime", "Resilience", "Management has worked out how many days the business could trade with its systems down.", 2,
     "Work out the maximum tolerable downtime and write down the manual fall-back."),
    ("r_patch", "Resilience", "The website and systems get security updates promptly, including over holidays.", 2,
     "Name an owner for website and system updates and monitor them over holidays."),
    ("r_licence", "Data protection", "A data controller licence is held where required and a Data Protection Officer is appointed.", 2,
     "Confirm whether a licence is needed (50 or more people's data per the article) and appoint a Data Protection Officer."),
    ("r_notify", "Data protection", "Someone knows how to notify the regulator within the time allowed, including on a public holiday.", 3,
     "Write a breach-notification plan with names and phone numbers, and rehearse it."),
    ("r_transfer", "Data protection", "Personal data sent outside the country (cloud services, AI tools) is recorded and legal advice has been taken.", 2,
     "Record every service that holds data abroad and take legal advice on notification."),
    ("r_ailist", "AI governance", "Every AI tool in use, including those staff adopted themselves, is listed with an owner.", 3,
     "List every AI tool, who uses it and what data it sees, then decide which are approved."),
    ("r_aipolicy", "AI governance", "There is a short written AI policy: approved tools, prohibited data, mandatory human review.", 2,
     "Issue a one-page AI policy and have everyone acknowledge it."),
    ("r_aireview", "AI governance", "A named person checks AI output (figures, legal references, citations) before it is used.", 3,
     "Require review of AI output by a named person before it is used or sent."),
    ("r_aimoney", "AI governance", "No AI tool or automated system can move money or file returns without a person's approval.", 3,
     "Remove any ability of an AI tool to pay, send or file without approval."),
    ("r_suppliers", "Suppliers and governance", "Key suppliers' security has been reviewed and contracts require them to tell us about a breach.", 2,
     "Review the security of hosting, payroll, accounting and e-mail suppliers and add a breach-notice clause."),
    ("r_insurance", "Suppliers and governance", "Response terms are agreed with forensic specialists and the cyber insurer, and their availability confirmed.", 2,
     "Agree response terms in advance and confirm that the insurer's panel is available."),
    ("r_rehearse", "Suppliers and governance", "A breach has been rehearsed with management, finance, IT, legal and communications.", 2,
     "Rehearse a breach once a year with the right people in the room."),
    ("r_board", "Suppliers and governance", "Cyber and AI risk is a standing item on the board or management agenda.", 2,
     "Put cyber and AI risk on the agenda every quarter."),
    ("r_assurance", "Suppliers and governance", "Key controls have been independently tested (not by IT) and the results reported to the board.", 3,
     "Obtain independent assurance over the key controls and report it to the board."),
]
BOARD_Q = [
    ("Which AI tools do we use, and who is accountable for each one?", "r_ailist"),
    ("Can any system or AI tool move money without human approval?", "r_aimoney"),
    ("When did we last restore our data from backup, and how long did it take?", "r_backup"),
    ("Who still has access that they no longer need?", "r_leavers"),
    ("Could we notify the regulator within 24 hours, including on a public holiday?", "r_notify"),
    ("How many days could we trade with our systems down?", "r_downtime"),
    ("Who, independent of IT, has tested the answers to these questions?", "r_assurance"),
]
RATING_BANDS = [(80, "Strong"), (60, "Developing"), (40, "Weak"), (0, "Critical")]
RATING_TEXT = {
    "Strong": "Most key controls are in place. Keep them evidenced and tested.",
    "Developing": "A sound base with important gaps. Close the priority actions in the next 90 days.",
    "Weak": "Several important controls are missing. The business is exposed to losses that are common and avoidable.",
    "Critical": "Basic controls are missing. Act on the first-30-day items now.",
}


def score_answers(answers):
    """(percent or None, rating or None, gaps) - gaps are (weight, id, group, question, answer, action) for anything not 'Yes', heaviest first."""
    got = total = 0.0
    gaps = []
    for qid, group, text, weight, action in READY:
        a = (answers.get(qid) or {}).get("a")
        if not a or a == "N/A":
            continue
        total += weight
        got += weight * SCORES.get(a, 0.0)
        if a != "Yes":
            gaps.append((weight, qid, group, text, a, action))
    if total == 0:
        return None, None, []
    pct = round(100.0 * got / total, 1)
    rating = next(label for floor, label in RATING_BANDS if pct >= floor)
    gaps.sort(key=lambda g: (-g[0], 0 if g[4] in ("No", "Unknown") else 1))
    return pct, rating, gaps


def _allowed_review():
    if getattr(current_user, "role", None) not in ("supervisor", "partner", "admin"):
        abort(403, description="Cyber-readiness reviews are for Supervisors, Partners and Admin.")


def _clients():
    from models import Client, client_scope_ids
    scope = client_scope_ids(current_user)
    q = Client.query.order_by(Client.name)
    rows = q.all()
    return [c for c in rows if scope is None or c.id in scope]


def _review_or_403(review_id):
    _allowed_review()
    from models import client_scope_ids
    rv = ClientCyberReview.query.get_or_404(review_id)
    scope = client_scope_ids(current_user)
    if scope is not None and rv.client_id not in scope:
        abort(403, description="You are not working on this client.")
    return rv


@cyberclient_bp.route("/cyber/reviews")
@login_required
def reviews():
    _allowed_review()
    from models import client_scope_ids
    scope = client_scope_ids(current_user)
    rows = ClientCyberReview.query.order_by(ClientCyberReview.assessed_on.desc(), ClientCyberReview.id.desc()).all()
    rows = [r for r in rows if scope is None or r.client_id in scope]
    return render_template("cyber/reviews.html", rows=rows, clients=_clients(), active="reviews", kinds={})


@cyberclient_bp.route("/cyber/reviews/new", methods=["POST"])
@login_required
def review_new():
    _allowed_review()
    cid = request.form.get("client_id", type=int)
    from models import Client, client_scope_ids
    client = Client.query.get(cid) if cid else None
    scope = client_scope_ids(current_user)
    if client is None or (scope is not None and client.id not in scope):
        flash("Choose a client.", "danger")
        return redirect(url_for("cyberclient.reviews"))
    rv = ClientCyberReview(client_id=client.id, assessed_by_id=current_user.id, answers_json="{}")
    db.session.add(rv)
    db.session.commit()
    return redirect(url_for("cyberclient.review", review_id=rv.id))


@cyberclient_bp.route("/cyber/reviews/<int:review_id>", methods=["GET", "POST"])
@login_required
def review(review_id):
    rv = _review_or_403(review_id)
    if request.method == "POST":
        ans = {}
        for qid, *_ in READY:
            a = request.form.get(qid + "_a")
            if a in ANSWERS or a == "N/A":
                ans[qid] = {"a": a, "c": (request.form.get(qid + "_c") or "").strip()[:400]}
        rv.answers_json = json.dumps(ans)
        rv.notes = (request.form.get("notes") or "").strip()[:2000]
        rv.assessed_on = _d(request.form.get("assessed_on")) or rv.assessed_on
        rv.score, rv.rating, _g = score_answers(ans)
        db.session.commit()
        flash("Review saved.", "success")
        return redirect(url_for("cyberclient.review", review_id=rv.id))
    pct, rating, gaps = score_answers(rv.answers)
    groups = OrderedDict()
    for q in READY:
        groups.setdefault(q[1], []).append(q)
    answered = sum(1 for q in READY if (rv.answers.get(q[0]) or {}).get("a"))
    return render_template("cyber/review.html", rv=rv, groups=groups, answers=rv.answers, options=ANSWERS + ["N/A"], pct=pct, rating=rating, gaps=gaps,
                           rating_text=RATING_TEXT.get(rating or "", ""), board=[(q, k, (rv.answers.get(k) or {}).get("a")) for q, k in BOARD_Q],
                           answered=answered, total=len(READY), active="reviews", kinds={})


@cyberclient_bp.route("/cyber/reviews/<int:review_id>/delete", methods=["POST"])
@login_required
def review_delete(review_id):
    rv = _review_or_403(review_id)
    db.session.delete(rv)
    db.session.commit()
    flash("Review deleted.", "info")
    return redirect(url_for("cyberclient.reviews"))


# ------------------------------------------------------------------ the Word report
NAVY = (0x0F, 0x29, 0x42)
GOLD = (0xB8, 0x93, 0x4A)


def build_report(rv):
    """The client's report as a Word document (bytes)."""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    pct, rating, gaps = score_answers(rv.answers)
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2.2)
    sec.top_margin = sec.bottom_margin = Cm(2.0)
    base = doc.styles["Normal"]
    base.font.name, base.font.size = "Calibri", Pt(10.5)

    def shade(cell, hex_):
        tcPr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), hex_)
        tcPr.append(shd)

    def para(text="", bold=False, size=None, color=None, align=None, space_after=6, italic=False):
        p = doc.add_paragraph()
        r = p.add_run(text)
        r.bold, r.italic = bold, italic
        if size:
            r.font.size = Pt(size)
        if color:
            r.font.color.rgb = RGBColor(*color)
        if align:
            p.alignment = align
        p.paragraph_format.space_after = Pt(space_after)
        return p

    def heading(text):
        p = para(text, bold=True, size=13, color=NAVY, space_after=4)
        p.paragraph_format.space_before = Pt(10)
        pPr = p._p.get_or_add_pPr()
        bd = OxmlElement("w:pBdr")
        b = OxmlElement("w:bottom")
        b.set(qn("w:val"), "single")
        b.set(qn("w:sz"), "6")
        b.set(qn("w:space"), "1")
        b.set(qn("w:color"), "B8934A")
        bd.append(b)
        pPr.append(bd)
        return p

    def table(header, rows, widths):
        t = doc.add_table(rows=1, cols=len(header))
        t.style = "Table Grid"
        for i, h in enumerate(header):
            c = t.rows[0].cells[i]
            c.text = ""
            run = c.paragraphs[0].add_run(h)
            run.bold = True
            run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
            run.font.size = Pt(9.5)
            shade(c, "0F2942")
        for row in rows:
            cells = t.add_row().cells
            for i, v in enumerate(row):
                cells[i].text = ""
                run = cells[i].paragraphs[0].add_run(str(v))
                run.font.size = Pt(9.5)
        t.autofit = False
        for i, w in enumerate(widths):
            t.columns[i].width = Cm(w)
        for row in t.rows:
            for i, w in enumerate(widths):
                row.cells[i].width = Cm(w)
        return t

    para("NEVERLANK CHARTERED ACCOUNTANTS", bold=True, size=11, color=GOLD, space_after=2)
    para("Cyber and AI readiness review", bold=True, size=22, color=NAVY, space_after=2)
    para(rv.client.name if rv.client else "", bold=True, size=14, space_after=2)
    para(f"Review date: {rv.assessed_on:%d %B %Y}" + (f"  |  Prepared by: {rv.assessed_by.name}" if rv.assessed_by else ""), size=10, color=(0x55, 0x55, 0x55), space_after=10)

    heading("Result")
    if pct is None:
        para("This review has no answers yet.")
    else:
        para(f"Readiness score: {pct:.0f}%  -  {rating}", bold=True, size=15, color=NAVY, space_after=2)
        para(RATING_TEXT.get(rating, ""), space_after=6)
        para("The score weights each control by how often its absence causes loss, and counts 'Partly' as half. It reflects management's answers; it is not a test of the controls.", italic=True, size=9, color=(0x55, 0x55, 0x55))

    heading("The seven questions for the next board meeting")
    ans = rv.answers
    table(["Question", "Answer"], [(q, (ans.get(k) or {}).get("a", "Not answered")) for q, k in BOARD_Q], [13.0, 3.6])

    if gaps:
        heading("Priority actions")
        para("Start with the first items. Each closes a gap that is common in real losses.", space_after=4)
        top = gaps[:10]
        table(["#", "Gap", "Your answer", "What to do"], [(i + 1, g[3], g[4], g[5]) for i, g in enumerate(top)], [0.9, 6.4, 2.2, 7.1])
        if len(gaps) > 10:
            para(f"A further {len(gaps) - 10} lower-priority gap(s) are listed in the full results below.", size=9.5, italic=True)

    heading("Full results")
    last_group = None
    rows = []
    for qid, group, text, weight, action in READY:
        a = (ans.get(qid) or {}).get("a", "Not answered")
        c = (ans.get(qid) or {}).get("c", "")
        rows.append((group if group != last_group else "", text, a + (f" - {c}" if c else "")))
        last_group = group
    table(["Area", "Control", "Answer"], rows, [3.0, 9.4, 4.2])

    if rv.notes:
        heading("Notes")
        para(rv.notes)

    heading("Important")
    para("This report gives general information based on management's answers as at the review date. It is not legal advice and does not give assurance over "
         "the controls. Time limits for notifying regulators and licensing duties should be confirmed with a lawyer. Independent testing of the key controls is the "
         "next step.", size=9.5, italic=True)
    para("Petros Piki CA(Z), MSc, RPA, RTA", bold=True, space_after=0)
    para("Managing Partner, Neverlank Chartered Accountants", space_after=0)
    para("info@neverlank.co.zw  |  +263 718 110 832  |  www.neverlank.co.zw", size=9.5, color=(0x55, 0x55, 0x55))

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


@cyberclient_bp.route("/cyber/reviews/<int:review_id>/report.docx")
@login_required
def review_report(review_id):
    rv = _review_or_403(review_id)
    data = build_report(rv)
    name = "".join(ch if ch.isalnum() else "_" for ch in (rv.client.name if rv.client else "client"))[:40]
    return send_file(io.BytesIO(data), as_attachment=True, download_name=f"Cyber_readiness_{name}_{rv.assessed_on:%Y%m%d}.docx",
                     mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
