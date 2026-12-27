"""Cyber and AI governance for the firm itself (Firm > Cyber & AI governance).

Built from the article "AI governance and cyberattacks: a Chartered Accountant's guide to being ready" (26 Dec 2026).
The app does the record-keeping and the arithmetic; nobody has to ask an AI for any of it.

What is here
------------
* Dashboard: the article's 90-day plan (13 steps) with evidence the app finds for itself, and the seven board questions answered
  from the firm's own records.
* Registers (one generic engine): AI tools, supplier security reviews, cross-border transfers, data-protection items
  (data controller licence, Data Protection Officer ...).
* AI use log: every call the app makes to Claude is noted (who, which feature, size, errors, whether pictures went) - never the
  content. See cyber_ai_log.py.
* AI and security policy with a per-person acknowledgement.
* Access review, leavers and dormant accounts.
* Incident register: countdown clocks, the first-72-hours checklist, a log, and an independent restart approval.
* Backup restore tests (warns when none in 90 days).
* Bank-detail change call-back: a change to a supplier's bank details is noted automatically, and the supplier cannot be paid
  until someone other than the person who changed it has phoned a number already on file and a second person approves.

Time limits for telling the regulator are settings, not law written into the code: CYBER_POTRAZ_HOURS (24) and
CYBER_AFFECTED_HOURS (72) follow the article; take legal advice and change them if the rules change.
"""
import csv
import io
import json
import os
from collections import Counter, OrderedDict
from datetime import date, datetime, timedelta

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import event
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from extensions import db
from models import Supplier, User, user_has_permission

cyber_bp = Blueprint("cyber", __name__, url_prefix="/cyber")

PERMISSION = "manage_cyber_governance"
POTRAZ_HOURS = int(os.environ.get("CYBER_POTRAZ_HOURS", "24") or 24)
AFFECTED_HOURS = int(os.environ.get("CYBER_AFFECTED_HOURS", "72") or 72)
BACKUP_TEST_DAYS = 90
DORMANT_DAYS = 60
REVIEW_DAYS = 90
BANK_FIELDS = ("bank_name", "bank_branch", "bank_account_name", "bank_account_number")
YES_NO = ["Yes", "No"]
YNU = ["Yes", "No", "Unknown"]


# ------------------------------------------------------------------ models
class CyberItem(db.Model):
    """One row of a register. The fields that differ by kind live in data_json (see KINDS)."""
    __tablename__ = "cyber_item"
    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(30), nullable=False, index=True)    # ai_tool / supplier_review / transfer / dp_item / plan_task / policy
    key = db.Column(db.String(40), index=True)                      # stable id for seeded rows (plan steps)
    title = db.Column(db.String(200), nullable=False)
    status = db.Column(db.String(30))
    owner_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    due_date = db.Column(db.Date)                                   # next review / expiry / target
    data_json = db.Column(db.Text)
    notes = db.Column(db.Text)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)
    owner = db.relationship("User", foreign_keys=[owner_id])
    created_by = db.relationship("User", foreign_keys=[created_by_id])

    @property
    def data(self):
        try:
            return json.loads(self.data_json) if self.data_json else {}
        except ValueError:
            return {}

    def set_data(self, d):
        self.data_json = json.dumps(d)


class AIUseLog(db.Model):
    """One call to the AI service. Metadata only - the text sent and received is never stored."""
    __tablename__ = "cyber_ai_use"
    id = db.Column(db.Integer, primary_key=True)
    at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    user_id = db.Column(db.Integer)
    user_name = db.Column(db.String(120))
    feature = db.Column(db.String(120), index=True)
    model = db.Column(db.String(80))
    input_chars = db.Column(db.Integer, default=0)
    input_tokens = db.Column(db.Integer)
    output_tokens = db.Column(db.Integer)
    has_images = db.Column(db.Boolean, default=False)
    masked_tokens = db.Column(db.Boolean, default=False)     # the text carried {client_...} placeholders, i.e. identifiers were masked
    ok = db.Column(db.Boolean, default=True)
    error = db.Column(db.String(300))
    seconds = db.Column(db.Float)
    path = db.Column(db.String(200))


class CyberPolicyAck(db.Model):
    __tablename__ = "cyber_policy_ack"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    version = db.Column(db.Integer, nullable=False)
    at = db.Column(db.DateTime, default=datetime.utcnow)
    user = db.relationship("User")


class CyberIncident(db.Model):
    __tablename__ = "cyber_incident"
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    kind = db.Column(db.String(40), default="Other")
    severity = db.Column(db.String(12), default="Medium")
    status = db.Column(db.String(12), default="Open")               # Open / Contained / Closed
    is_drill = db.Column(db.Boolean, default=False)                  # a rehearsal, not a real event
    discovered_at = db.Column(db.DateTime, default=datetime.utcnow)
    description = db.Column(db.Text)
    personal_data = db.Column(db.String(10), default="Unknown")     # Yes / No / Unknown
    risk_to_people = db.Column(db.String(10), default="Unknown")    # High / Low / Unknown
    sa_clients = db.Column(db.Boolean, default=False)               # South African customers' data involved
    checks_json = db.Column(db.Text)                                # {key: {"at": iso, "by": name}}
    root_cause = db.Column(db.Text)
    restart_approved_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    restart_approved_at = db.Column(db.DateTime)
    lessons = db.Column(db.Text)
    reported_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    closed_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    reported_by = db.relationship("User", foreign_keys=[reported_by_id])
    restart_approved_by = db.relationship("User", foreign_keys=[restart_approved_by_id])
    logs = db.relationship("CyberIncidentLog", backref="incident", cascade="all, delete-orphan", order_by="CyberIncidentLog.at")

    @property
    def checks(self):
        try:
            return json.loads(self.checks_json) if self.checks_json else {}
        except ValueError:
            return {}

    def done_at(self, key):
        v = self.checks.get(key)
        if not v:
            return None
        try:
            return datetime.fromisoformat(v["at"])
        except (KeyError, ValueError):
            return None

    @property
    def potraz_due(self):
        return self.discovered_at + timedelta(hours=POTRAZ_HOURS) if self.discovered_at else None

    @property
    def affected_due(self):
        if self.risk_to_people == "High" and self.discovered_at:
            return self.discovered_at + timedelta(hours=AFFECTED_HOURS)
        return None


class CyberIncidentLog(db.Model):
    __tablename__ = "cyber_incident_log"
    id = db.Column(db.Integer, primary_key=True)
    incident_id = db.Column(db.Integer, db.ForeignKey("cyber_incident.id"), nullable=False, index=True)
    at = db.Column(db.DateTime, default=datetime.utcnow)
    by_name = db.Column(db.String(120))
    text = db.Column(db.Text, nullable=False)


class CyberBackupTest(db.Model):
    __tablename__ = "cyber_backup_test"
    id = db.Column(db.Integer, primary_key=True)
    tested_on = db.Column(db.Date, nullable=False)
    tested_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    what = db.Column(db.String(40), default="Database and uploaded files")
    source = db.Column(db.String(60), default="Render database backup")
    minutes_taken = db.Column(db.Integer)
    result = db.Column(db.String(12), default="Success")             # Success / Partial / Failed
    offline_copy = db.Column(db.String(3), default="No")             # an offline copy is kept
    notes = db.Column(db.Text)
    tested_by = db.relationship("User")


class CyberAccessReview(db.Model):
    __tablename__ = "cyber_access_review"
    id = db.Column(db.Integer, primary_key=True)
    started_at = db.Column(db.DateTime, default=datetime.utcnow)
    started_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    completed_at = db.Column(db.DateTime)
    completed_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    notes = db.Column(db.Text)
    started_by = db.relationship("User", foreign_keys=[started_by_id])
    completed_by = db.relationship("User", foreign_keys=[completed_by_id])
    lines = db.relationship("CyberAccessLine", backref="review", cascade="all, delete-orphan", order_by="CyberAccessLine.id")


class CyberAccessLine(db.Model):
    __tablename__ = "cyber_access_line"
    id = db.Column(db.Integer, primary_key=True)
    review_id = db.Column(db.Integer, db.ForeignKey("cyber_access_review.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    user_name = db.Column(db.String(120))
    role = db.Column(db.String(20))
    two_factor = db.Column(db.Boolean, default=False)
    last_seen = db.Column(db.DateTime)
    decision = db.Column(db.String(10))                             # Keep / Reduce / Remove
    note = db.Column(db.String(300))
    decided_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    decided_at = db.Column(db.DateTime)
    user = db.relationship("User", foreign_keys=[user_id])


LEAVER_STEPS = OrderedDict([
    ("app", "Neverlank app account switched off"),
    ("email", "E-mail and calendar access removed"),
    ("banking", "Bank and payment portals: rights removed"),
    ("accounting", "Accounting, payroll and ZIMRA/e-filing logins removed"),
    ("website", "Website and social media admin rights removed"),
    ("ai", "AI tools and API keys withdrawn"),
    ("remote", "Remote-access and VPN accounts closed"),
    ("shared", "Shared passwords changed"),
    ("devices", "Laptop, phone, tokens and keys returned"),
])


class CyberLeaver(db.Model):
    __tablename__ = "cyber_leaver"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    name = db.Column(db.String(160), nullable=False)
    person_type = db.Column(db.String(20), default="Employee")      # Employee / Intern / Contractor
    last_day = db.Column(db.Date, nullable=False)
    steps_json = db.Column(db.Text)
    notes = db.Column(db.Text)
    completed_at = db.Column(db.DateTime)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    user = db.relationship("User", foreign_keys=[user_id])

    @property
    def steps(self):
        try:
            return json.loads(self.steps_json) if self.steps_json else {}
        except ValueError:
            return {}

    @property
    def open_steps(self):
        return [k for k in LEAVER_STEPS if k not in self.steps]

    @property
    def overdue(self):
        return self.completed_at is None and self.last_day < date.today()


class CyberBankChange(db.Model):
    __tablename__ = "cyber_bank_change"
    id = db.Column(db.Integer, primary_key=True)
    supplier_id = db.Column(db.Integer, db.ForeignKey("supplier.id"), nullable=False, index=True)
    changes_json = db.Column(db.Text)                               # [{"field", "old", "new"}]
    changed_by_id = db.Column(db.Integer)
    changed_by_name = db.Column(db.String(120))
    changed_at = db.Column(db.DateTime, default=datetime.utcnow)
    status = db.Column(db.String(12), default="Unverified")         # Unverified / Called / Verified / Reverted
    called_by_id = db.Column(db.Integer)
    called_by_name = db.Column(db.String(120))
    called_at = db.Column(db.DateTime)
    number_called = db.Column(db.String(60))
    spoke_to = db.Column(db.String(120))
    approved_by_id = db.Column(db.Integer)
    approved_by_name = db.Column(db.String(120))
    approved_at = db.Column(db.DateTime)
    notes = db.Column(db.Text)
    supplier = db.relationship("Supplier")

    @property
    def changes(self):
        try:
            return json.loads(self.changes_json) if self.changes_json else []
        except ValueError:
            return []


# ------------------------------------------------------------------ register definitions
def F(name, label, typ="text", choices=None, help=""):
    return {"name": name, "label": label, "type": typ, "choices": choices or [], "help": help}


DATA_LEVELS = ["No client or personal data", "Internal firm information", "Client confidential information", "Personal data",
               "Payments, bank details or statutory filings"]
KINDS = OrderedDict([
    ("ai_tool", {
        "label": "AI tools", "single": "AI tool", "title_label": "Tool or product",
        "intro": "Every AI tool anyone uses for firm or client work, including ones staff adopted on their own. Each has an owner, a purpose, the data it sees and its supplier.",
        "statuses": ["Proposed", "Approved", "Restricted", "Prohibited", "Retired"],
        "cols": ["supplier", "data_level", "can_act", "human_review"],
        "fields": [
            F("supplier", "Supplier / where it runs"),
            F("purpose", "What it is used for", "textarea"),
            F("data_level", "Most sensitive data it can see", "select", DATA_LEVELS),
            F("hosted_abroad", "Hosted outside Zimbabwe?", "select", YNU),
            F("can_act", "Can it move money, send messages or file anything without a person approving?", "select", YES_NO),
            F("human_review", "A named person reviews what it produces before it is used", "select", YES_NO),
            F("logged", "Is there an audit trail of what it was asked and did?", "select", ["Yes - in this app's AI log", "Yes - kept by the supplier", "No"]),
        ]}),
    ("supplier_review", {
        "label": "Supplier security reviews", "single": "supplier review", "title_label": "Supplier",
        "intro": "Key suppliers (hosting, payroll, accounting software, e-mail, banks, AI providers): what they hold, whether they must tell us about a breach, and when we last checked.",
        "statuses": ["Due", "Reviewed", "Action needed"],
        "cols": ["service", "data_held", "breach_notice"],
        "fields": [
            F("service", "What they provide"),
            F("data_held", "Data of ours or our clients that they hold", "textarea"),
            F("breach_notice", "Contract says they must tell us about a breach", "select", YNU),
            F("evidence", "Evidence seen (certificate, report, questionnaire)", "textarea"),
            F("last_review", "Last reviewed", "date"),
        ]}),
    ("transfer", {
        "label": "Cross-border transfers", "single": "cross-border transfer", "title_label": "What is sent abroad",
        "intro": "Personal data sent to a service hosted outside Zimbabwe (pasting client records into an AI tool counts). Record the advice taken and any notification to POTRAZ. This register does not say whether notification is required: take legal advice.",
        "statuses": ["Proposed", "Cleared", "Notified", "Stopped"],
        "cols": ["destination", "recipient", "advice_taken", "potraz_notified"],
        "fields": [
            F("destination", "Country"),
            F("recipient", "Recipient (company or service)"),
            F("data_sent", "Data sent", "textarea"),
            F("advice_taken", "Legal advice taken", "select", YES_NO),
            F("potraz_notified", "POTRAZ notified (if required)", "select", ["Yes", "No", "Not required (per advice)"]),
        ]}),
    ("dp_item", {
        "label": "Data protection", "single": "data-protection item", "title_label": "Item",
        "intro": "Data controller licence, Data Protection Officer, privacy statement and similar standing duties.",
        "statuses": ["Open", "Done"],
        "cols": ["reference", "appointed_or_issued"],
        "fields": [
            F("reference", "Licence / certificate number or name"),
            F("appointed_or_issued", "Issued / appointed on", "date"),
            F("contact", "Contact (name, e-mail, phone)"),
            F("value", "Value (where the item is a number, e.g. days)"),
        ]}),
])

PLAN = [
    # key, phase, text, article reference
    ("p1_2fa", 1, "Turn on two-factor sign-in for e-mail, banking, accounting, payroll and website administration, and install overdue website updates."),
    ("p1_leavers", 1, "Remove leavers' access on their last day (interns and contractors too) and cut back rights people have gathered over the years."),
    ("p1_bank", 1, "Confirm every change of bank details by phoning a number already on file."),
    ("p1_backup", 1, "Restore a backup to prove it works, and keep one copy offline."),
    ("p1_dp", 1, "Confirm the data controller licence and Data Protection Officer appointment."),
    ("p2_list", 2, "List every AI tool in use, including those staff adopted on their own."),
    ("p2_policy", 2, "Issue a short AI policy: approved tools, prohibited data, mandatory human review."),
    ("p2_rank", 2, "Rank tools by risk. Anything touching payments, personal data or statutory filings needs formal approval."),
    ("p2_suppliers", 2, "Review key suppliers' security and their duty to tell us about a breach."),
    ("p3_rehearse", 3, "Rehearse a breach with the partners, finance, IT and communications in the room."),
    ("p3_decoy", 3, "Plant a decoy, such as a false 'bank details' file that raises an alert when opened."),
    ("p3_response", 3, "Agree response terms with forensic specialists and the insurer."),
    ("p3_assurance", 3, "Obtain independent assurance over the key controls and report the results to the board."),
]
PLAN_STATUSES = ["Not started", "In progress", "Done"]

INCIDENT_KINDS = ["Phishing or fake payment request", "Payment diverted", "Ransomware or malware", "Lost or stolen device", "Data exposed or sent to the wrong person",
                  "Website defaced or taken over", "Former staff or contractor access", "AI tool misuse", "Account taken over", "Other"]

# the first-72-hours table in the article, as steps; when = hours the step is due after discovery (None = no clock)
INCIDENT_STEPS = [
    ("isolate", "First hour", "Isolate affected devices without wiping them", None),
    ("bank", "First hour", "Call the bank", None),
    ("log", "First hour", "Start the incident log (adding a log line ticks this)", None),
    ("potraz", "Within 24 hours", "Notify POTRAZ", "potraz"),
    ("insurer", "Within 24 hours", "Tell the insurer, lawyers and forensic team", "potraz"),
    ("chair", "Within 24 hours", "Brief the board chair or senior partner", "potraz"),
    ("affected", "Within 72 hours", "Inform affected people where the risk to them is high", "affected"),
    ("warn", "Within 72 hours", "Warn customers and suppliers about false payment requests", "affected"),
    ("za", "Parallel (South Africa)", "Report to the Information Regulator where South African customers' data is held (as soon as reasonably possible)", None),
]


# ------------------------------------------------------------------ helpers
def can_manage(user=None):
    u = user or current_user
    return bool(getattr(u, "is_authenticated", False) and user_has_permission(u, PERMISSION))


def need_manage():
    if not can_manage():
        abort(403, description="Cyber and AI governance is limited to Partners and Admin (Team > Permissions: 'Manage Cyber & AI Governance').")


def kind_or_404(kind):
    if kind not in KINDS:
        abort(404)
    return KINDS[kind]


def users_choices():
    return User.query.filter_by(is_active_flag=True).order_by(User.name).all()


def me_name():
    return getattr(current_user, "name", None) or "someone"


def _d(text):
    try:
        return datetime.strptime((text or "").strip(), "%Y-%m-%d").date() if text else None
    except ValueError:
        return None


def ai_risk(data):
    """('High'|'Medium'|'Low') for an AI tool, by what it can see and do."""
    level = (data or {}).get("data_level") or ""
    if level in DATA_LEVELS[3:] or (data or {}).get("can_act") == "Yes":
        return "High"
    if level == DATA_LEVELS[2]:
        return "Medium"
    return "Low"


def ai_flags(item):
    """Plain-words problems with an AI tool."""
    d = item.data
    risk = ai_risk(d)
    out = []
    if risk == "High" and item.status != "Approved":
        out.append("Touches payments, personal data or statutory filings (or can act on its own): needs formal approval before use.")
    if d.get("can_act") == "Yes" and d.get("human_review") != "Yes":
        out.append("Can act without a person approving: no segregation of duties.")
    if d.get("hosted_abroad") in ("Yes", "Unknown") and d.get("data_level") in DATA_LEVELS[2:]:
        out.append("May be a cross-border transfer of client or personal data: take legal advice (POTRAZ notification may be needed).")
    if (d.get("logged") or "") == "No":
        out.append("No audit trail of instructions and outputs.")
    if item.owner_id is None and item.status not in ("Prohibited", "Retired"):
        out.append("No accountable owner named.")
    if item.status == "Approved" and item.due_date and item.due_date < date.today():
        out.append("Review date has passed.")
    if item.status == "Approved" and d.get("approved_by_id") and d.get("approved_by_id") == item.created_by_id and risk == "High":
        out.append("Approved by the person who registered it (no second pair of eyes).")
    return out


def unverified_bank_change(supplier):
    """The open bank-detail change that stops this supplier being paid, or None. Never raises."""
    try:
        sid = getattr(supplier, "id", supplier)
        if not sid:
            return None
        return (CyberBankChange.query.filter(CyberBankChange.supplier_id == sid, CyberBankChange.status.in_(("Unverified", "Called")))
                .order_by(CyberBankChange.id.desc()).first())
    except Exception:
        return None


def mask_number(v):
    v = (v or "").strip()
    if len(v) <= 4:
        return v
    return "*" * (len(v) - 4) + v[-4:]


# ------------------------------------------------------------------ watching bank details (any screen, any import)
def _current_actor():
    try:
        if current_user and current_user.is_authenticated:
            return current_user.id, current_user.name
    except Exception:
        pass
    return None, "system"


@event.listens_for(Session, "before_flush")
def _watch_bank_details(session, flush_context, instances):
    if session.info.get("cyber_skip"):
        return
    found = []
    for obj in list(session.dirty):
        if isinstance(obj, Supplier):
            ch = []
            state = sa_inspect(obj)
            for f in BANK_FIELDS:
                h = state.attrs[f].history
                if h.has_changes():
                    old = (h.deleted[0] if h.deleted else "") or ""
                    new = (h.added[0] if h.added else "") or ""
                    if str(old).strip() != str(new).strip():
                        ch.append({"field": f, "old": str(old), "new": str(new)})
            if ch:
                found.append((obj, ch))
    for obj in list(session.new):
        if isinstance(obj, Supplier) and (getattr(obj, "bank_account_number", None) or "").strip():
            found.append((obj, [{"field": f, "old": "", "new": getattr(obj, f) or ""} for f in BANK_FIELDS if getattr(obj, f, None)]))
    if not found:
        return
    uid, uname = _current_actor()
    with session.no_autoflush:
        for obj, ch in found:
            existing = None
            if obj.id:
                existing = (session.query(CyberBankChange).filter(CyberBankChange.supplier_id == obj.id, CyberBankChange.status.in_(("Unverified", "Called")))
                            .order_by(CyberBankChange.id.desc()).first())
            if existing is not None:
                prev = {c["field"]: c for c in existing.changes}
                for c in ch:
                    if c["field"] in prev:
                        prev[c["field"]]["new"] = c["new"]          # keep the first old value
                    else:
                        prev[c["field"]] = c
                existing.changes_json = json.dumps(list(prev.values()))
                existing.status = "Unverified"                        # a further change voids a call already made
                existing.called_at = existing.approved_at = None
            else:
                session.add(CyberBankChange(supplier=obj, changes_json=json.dumps(ch), changed_by_id=uid, changed_by_name=uname,
                                            changed_at=datetime.utcnow(), status="Unverified"))


# ------------------------------------------------------------------ seeding (first visit only)
def _seed():
    if CyberItem.query.filter_by(kind="plan_task").count() == 0:
        for key, phase, text in PLAN:
            db.session.add(CyberItem(kind="plan_task", key=key, title=text, status="Not started", created_by_id=getattr(current_user, "id", None)))
    if CyberItem.query.filter_by(kind="dp_item").count() == 0:
        for title in ("Data controller licence (POTRAZ)", "Data Protection Officer appointed", "Privacy statement published",
                      "Days we could trade with our systems down (board question 6)"):
            db.session.add(CyberItem(kind="dp_item", title=title, status="Open", created_by_id=getattr(current_user, "id", None)))
    if CyberItem.query.filter_by(kind="ai_tool").count() == 0:
        it = CyberItem(kind="ai_tool", title="Claude (Anthropic API) used inside this app", status="Proposed", created_by_id=getattr(current_user, "id", None))
        it.set_data({"supplier": "Anthropic (hosted outside Zimbabwe)", "purpose": "Drafting, summarising and reviewing inside the Neverlank app (letters, risk ideas, working-paper panel, social posts). Client name, TIN, VAT number, e-mail and phone are replaced by tokens before sending.",
                     "data_level": DATA_LEVELS[2], "hosted_abroad": "Yes", "can_act": "No", "human_review": "Yes", "logged": "Yes - in this app's AI log"})
        db.session.add(it)
    if CyberItem.query.filter_by(kind="policy").count() == 0:
        db.session.add(CyberItem(kind="policy", title="AI and security policy", status="1", notes=DEFAULT_POLICY, created_by_id=getattr(current_user, "id", None)))
    db.session.commit()


DEFAULT_POLICY = """Purpose
This policy sets how Neverlank staff use artificial intelligence (AI) tools and protect client and firm information. It is a draft for the partners to edit.

1. Approved tools only
Use only the AI tools listed as Approved in the firm's AI register. Ask a Partner before using any other tool, including free tools and browser add-ons. Tools staff adopted on their own must be reported so they can be registered.

2. Data that must not be pasted into an AI tool
Client names, TIN or VAT numbers, bank details, passwords, payroll or personal records, and anything under a confidentiality undertaking, unless the tool is Approved for that kind of data. Use the app's own AI buttons, which replace client identifiers with tokens before anything is sent.

3. A person always reviews
AI may prepare drafts, schedules and suggestions. A named person checks figures, legal references and citations against source before anything is used or sent. AI never approves a payment, a journal, a tax return or a filing.

4. Money and filings
No AI tool or automated system may move money, change bank details or submit a statutory filing without a named person's approval.

5. Report problems at once
If you think information has been sent to the wrong place, an account has been taken over, or a payment request looks false, use 'Report a problem' in the app straight away. Do not wait to be sure.

6. Leavers and access
Access ends on the last day. Share your password with no one; sign out of shared devices."""


# ------------------------------------------------------------------ evidence for the 90-day plan and the seven questions
def _active_users():
    return User.query.filter_by(is_active_flag=True).all()


def dormant_users():
    cutoff = datetime.utcnow() - timedelta(days=DORMANT_DAYS)
    return [u for u in _active_users() if (u.last_seen_at is None or u.last_seen_at < cutoff)]


def last_backup_test(success_only=True):
    q = CyberBackupTest.query
    if success_only:
        q = q.filter(CyberBackupTest.result == "Success")
    return q.order_by(CyberBackupTest.tested_on.desc(), CyberBackupTest.id.desc()).first()


def last_access_review():
    return CyberAccessReview.query.filter(CyberAccessReview.completed_at.isnot(None)).order_by(CyberAccessReview.completed_at.desc()).first()


def overdue_leavers():
    rows = CyberLeaver.query.filter(CyberLeaver.completed_at.is_(None)).all()
    return [r for r in rows if r.overdue]


def leavers_with_live_account():
    out = []
    for r in CyberLeaver.query.filter(CyberLeaver.user_id.isnot(None)).all():
        if r.last_day < date.today() and r.user is not None and r.user.is_active_flag:
            out.append(r)
    return out


def open_incidents():
    return CyberIncident.query.filter(CyberIncident.status != "Closed", CyberIncident.is_drill.is_(False)).order_by(CyberIncident.discovered_at.desc()).all()


def overdue_clock(inc, now=None):
    """Text of any regulator clock that has run out without being ticked, else None."""
    now = now or datetime.utcnow()
    if inc.is_drill or inc.status == "Closed":
        return None
    if inc.potraz_due and now > inc.potraz_due and not inc.done_at("potraz"):
        return f"POTRAZ not notified ({POTRAZ_HOURS}-hour limit passed)"
    if inc.affected_due and now > inc.affected_due and not inc.done_at("affected"):
        return f"Affected people not told ({AFFECTED_HOURS}-hour limit passed)"
    return None


def plan_evidence(key):
    """(done or None, text) - what the app itself can see for a plan step. None = the app cannot tell."""
    users = _active_users()
    n = len(users)
    if key == "p1_2fa":
        on = sum(1 for u in users if getattr(u, "totp_enabled", False))
        return (n > 0 and on == n), f"Two-factor on in this app for {on} of {n} people. (E-mail, banking and website logins cannot be seen from here.)"
    if key == "p1_leavers":
        late = overdue_leavers()
        live = leavers_with_live_account()
        rv = last_access_review()
        ok = rv is not None and (datetime.utcnow() - rv.completed_at).days <= REVIEW_DAYS and not late and not live
        return ok, (f"Last access review {rv.completed_at:%d %b %Y}" if rv else "No access review completed yet") + f"; {len(late)} leaver(s) overdue; {len(dormant_users())} dormant account(s)."
    if key == "p1_bank":
        open_n = CyberBankChange.query.filter(CyberBankChange.status.in_(("Unverified", "Called"))).count()
        total = CyberBankChange.query.count()
        return (open_n == 0), f"{total} bank-detail change(s) recorded, {open_n} not yet verified. Suppliers with an unverified change cannot be paid."
    if key == "p1_backup":
        t = last_backup_test()
        if t is None:
            return False, "No successful restore test recorded."
        age = (date.today() - t.tested_on).days
        return age <= BACKUP_TEST_DAYS, f"Last successful restore test {t.tested_on:%d %b %Y} ({age} days ago, {t.minutes_taken or '?'} minutes); offline copy: {t.offline_copy}."
    if key == "p1_dp":
        lic = CyberItem.query.filter_by(kind="dp_item", title="Data controller licence (POTRAZ)").first()
        dpo = CyberItem.query.filter_by(kind="dp_item", title="Data Protection Officer appointed").first()
        ok = bool(lic and lic.status == "Done" and dpo and dpo.status == "Done")
        return ok, f"Licence: {lic.status if lic else '-'}; Data Protection Officer: {dpo.status if dpo else '-'}."
    if key == "p2_list":
        c = CyberItem.query.filter_by(kind="ai_tool").count()
        return c > 0, f"{c} AI tool(s) in the register."
    if key == "p2_policy":
        pol = CyberItem.query.filter_by(kind="policy").first()
        ver = int(pol.status or 1) if pol else 1
        got = CyberPolicyAck.query.filter_by(version=ver).count()
        return n > 0 and got >= n, f"Policy version {ver}: acknowledged by {got} of {n} people."
    if key == "p2_rank":
        tools = CyberItem.query.filter_by(kind="ai_tool").all()
        pending = [t for t in tools if ai_risk(t.data) == "High" and t.status == "Proposed"]
        return (len(tools) > 0 and not pending), f"{len(tools)} tool(s), {sum(1 for t in tools if ai_risk(t.data) == 'High')} rated High; {len(pending)} High-risk tool(s) still awaiting a decision."
    if key == "p2_suppliers":
        rows = CyberItem.query.filter_by(kind="supplier_review").all()
        done = [r for r in rows if r.status == "Reviewed"]
        return (len(rows) > 0 and len(done) == len(rows)), f"{len(done)} of {len(rows)} supplier(s) reviewed."
    if key == "p3_rehearse":
        d = CyberIncident.query.filter_by(is_drill=True).order_by(CyberIncident.discovered_at.desc()).first()
        return d is not None, (f"Last rehearsal {d.discovered_at:%d %b %Y}." if d else "No rehearsal logged (start an incident and tick 'This is a rehearsal').")
    return None, ""


def board_questions():
    """The article's seven questions, answered from the app's own records: [(question, answer text, status 'ok'|'warn'|'info')]."""
    tools = CyberItem.query.filter_by(kind="ai_tool").all()
    no_owner = [t for t in tools if t.owner_id is None and t.status not in ("Prohibited", "Retired")]
    acting = [t for t in tools if t.data.get("can_act") == "Yes" and t.status not in ("Prohibited", "Retired")]
    t = last_backup_test()
    dorm = dormant_users()
    late = overdue_leavers() + leavers_with_live_account()
    inc = open_incidents()
    clock = [i for i in inc if overdue_clock(i)]
    days = CyberItem.query.filter_by(kind="dp_item", title="Days we could trade with our systems down (board question 6)").first()
    ind = CyberItem.query.filter_by(kind="plan_task", key="p3_assurance").first()
    drills = CyberIncident.query.filter_by(is_drill=True).count()
    out = [
        ("Which AI tools do we use, and who is accountable for each one?",
         f"{len(tools)} registered; {len(no_owner)} without an accountable owner." if tools else "None registered yet.", "ok" if tools and not no_owner else "warn"),
        ("Can any system or AI tool move money without human approval?",
         (f"{len(acting)} registered tool(s) can act on their own." if acting else "No registered tool is marked as able to act on its own.")
         + " Bank-detail changes cannot be paid until verified by call-back.", "warn" if acting else "ok"),
        ("When did we last restore our data from backup, and how long did it take?",
         (f"{t.tested_on:%d %b %Y}, {t.minutes_taken or '?'} minutes." if t else "No successful restore test recorded."),
         "ok" if t and (date.today() - t.tested_on).days <= BACKUP_TEST_DAYS else "warn"),
        ("Who still has access that they no longer need?",
         f"{len(dorm)} dormant account(s) (not seen for {DORMANT_DAYS} days); {len(late)} leaver(s) with access steps outstanding.", "warn" if dorm or late else "ok"),
        ("Could we notify the regulator within 24 hours, including on a public holiday?",
         f"{len(inc)} open incident(s), {len(clock)} past a notification limit; {drills} rehearsal(s) logged. The incident page keeps the clock running through weekends and holidays.",
         "warn" if clock or drills == 0 else "ok"),
        ("How many days could we trade with our systems down?",
         (f"Recorded as {days.data.get('value')} day(s)." if days and days.data.get("value") else "Not recorded yet (Data protection register, last row)."),
         "ok" if days and days.data.get("value") else "warn"),
        ("Who, independent of IT, has tested the answers to these questions?",
         ("Independent assurance step: " + (ind.status if ind else "not started") + "."), "ok" if ind and ind.status == "Done" else "warn"),
    ]
    return out


def attention_items():
    """What needs doing now: [(text, url, level)]."""
    items = []
    for i in open_incidents():
        c = overdue_clock(i)
        if c:
            items.append((f"Incident: {i.title} - {c}", url_for("cyber.incident", incident_id=i.id), "danger"))
    for b in CyberBankChange.query.filter(CyberBankChange.status.in_(("Unverified", "Called"))).all():
        items.append((f"Bank details changed on {b.supplier.name if b.supplier else 'a supplier'}: not yet verified, so it cannot be paid.", url_for("cyber.bank_changes"), "danger"))
    for r in leavers_with_live_account():
        items.append((f"{r.name} left on {r.last_day:%d %b}: app account still active.", url_for("cyber.leaver", leaver_id=r.id), "danger"))
    for r in overdue_leavers():
        if r not in leavers_with_live_account():
            items.append((f"{r.name} left on {r.last_day:%d %b}: {len(r.open_steps)} access step(s) outstanding.", url_for("cyber.leaver", leaver_id=r.id), "warn"))
    t = last_backup_test()
    if t is None or (date.today() - t.tested_on).days > BACKUP_TEST_DAYS:
        items.append(("No successful backup restore test in the last 90 days.", url_for("cyber.backups"), "warn"))
    rv = last_access_review()
    if rv is None or (datetime.utcnow() - rv.completed_at).days > REVIEW_DAYS:
        items.append(("Access review is due (none completed in the last 90 days).", url_for("cyber.access"), "warn"))
    dorm = dormant_users()
    if dorm:
        items.append((f"{len(dorm)} dormant account(s): " + ", ".join(u.name for u in dorm[:4]) + ("..." if len(dorm) > 4 else ""), url_for("cyber.access"), "warn"))
    for tool in CyberItem.query.filter_by(kind="ai_tool").all():
        if ai_risk(tool.data) == "High" and tool.status == "Proposed":
            items.append((f"AI tool '{tool.title}' is High risk and has no decision yet.", url_for("cyber.register_edit", kind="ai_tool", item_id=tool.id), "warn"))
    for kind in ("supplier_review", "transfer", "dp_item"):
        for it in CyberItem.query.filter_by(kind=kind).filter(CyberItem.due_date.isnot(None), CyberItem.due_date < date.today()).all():
            items.append((f"{KINDS[kind]['single'].capitalize()} '{it.title}' passed its date ({it.due_date:%d %b %Y}).", url_for("cyber.register_edit", kind=kind, item_id=it.id), "warn"))
    return items


def badge_count():
    try:
        n = sum(1 for _t, _u, lvl in attention_items() if lvl == "danger")
        return n
    except Exception:
        return 0


@cyber_bp.app_context_processor
def _inject():
    def cyber_nav():
        if not current_user.is_authenticated:
            return {"manage": False, "badge": 0}
        if not hasattr(g, "_cyber_nav"):
            m = can_manage()
            g._cyber_nav = {"manage": m, "badge": badge_count() if m else 0}
        return g._cyber_nav
    return {"cyber_nav": cyber_nav, "cyber_potraz_hours": POTRAZ_HOURS, "cyber_affected_hours": AFFECTED_HOURS}


# ------------------------------------------------------------------ dashboard
@cyber_bp.route("/")
@login_required
def dashboard():
    need_manage()
    _seed()
    plan = []
    for key, phase, text in PLAN:
        item = CyberItem.query.filter_by(kind="plan_task", key=key).first()
        done, ev = plan_evidence(key)
        plan.append({"key": key, "phase": phase, "text": text, "item": item, "auto_done": done, "evidence": ev})
    phases = {1: "Days 1-30: close the open doors", 2: "Days 31-60: bring AI under control", 3: "Days 61-90: test and report"}
    shown = sum(1 for p in plan if (p["item"] and p["item"].status == "Done") or p["auto_done"])
    return render_template("cyber/dashboard.html", plan=plan, phases=phases, questions=board_questions(), attention=attention_items(),
                           done_count=shown, total=len(plan), users=users_choices(), statuses=PLAN_STATUSES, kinds=KINDS, active="home")


@cyber_bp.route("/plan/<int:item_id>", methods=["POST"])
@login_required
def plan_update(item_id):
    need_manage()
    item = CyberItem.query.filter_by(id=item_id, kind="plan_task").first_or_404()
    st = request.form.get("status")
    if st in PLAN_STATUSES:
        item.status = st
    item.owner_id = int(request.form["owner_id"]) if (request.form.get("owner_id") or "").isdigit() else None
    item.due_date = _d(request.form.get("due_date"))
    item.notes = (request.form.get("notes") or "").strip()[:1000]
    item.updated_at = datetime.utcnow()
    db.session.commit()
    flash("Plan step saved.", "success")
    return redirect(url_for("cyber.dashboard") + "#plan")


# ------------------------------------------------------------------ registers
def _read_form(spec):
    data = {}
    for f in spec["fields"]:
        v = (request.form.get(f["name"]) or "").strip()
        if f["type"] == "select" and v and v not in f["choices"]:
            v = ""
        data[f["name"]] = v[:2000]
    return data


@cyber_bp.route("/register/<kind>")
@login_required
def register(kind):
    need_manage()
    _seed()
    spec = kind_or_404(kind)
    items = CyberItem.query.filter_by(kind=kind).order_by(CyberItem.id).all()
    extra = {i.id: (ai_flags(i) if kind == "ai_tool" else []) for i in items}
    risks = {i.id: ai_risk(i.data) for i in items} if kind == "ai_tool" else {}
    return render_template("cyber/register.html", kind=kind, spec=spec, items=items, flags=extra, risks=risks, active=kind, kinds=KINDS)


@cyber_bp.route("/register/<kind>/new", methods=["GET", "POST"])
@login_required
def register_new(kind):
    need_manage()
    spec = kind_or_404(kind)
    if request.method == "POST":
        title = (request.form.get("title") or "").strip()[:200]
        if not title:
            flash("Give it a name.", "danger")
        else:
            item = CyberItem(kind=kind, title=title, status=spec["statuses"][0], created_by_id=current_user.id)
            _apply(item, spec)
            db.session.add(item)
            db.session.commit()
            flash(f"{spec['single'].capitalize()} added.", "success")
            return redirect(url_for("cyber.register", kind=kind))
    return render_template("cyber/register_form.html", kind=kind, spec=spec, item=None, users=users_choices(), active=kind, kinds=KINDS, flags=[], risk=None)


def _apply(item, spec):
    item.title = (request.form.get("title") or item.title or "").strip()[:200]
    st = request.form.get("status")
    if st in spec["statuses"]:
        item.status = st
    item.owner_id = int(request.form["owner_id"]) if (request.form.get("owner_id") or "").isdigit() else None
    item.due_date = _d(request.form.get("due_date"))
    item.notes = (request.form.get("notes") or "").strip()[:2000]
    data = item.data
    data.update(_read_form(spec))
    if item.kind == "ai_tool" and item.status == "Approved" and not data.get("approved_by_id"):
        data["approved_by_id"] = current_user.id
        data["approved_on"] = date.today().isoformat()
    if item.kind == "ai_tool" and item.status != "Approved":
        data.pop("approved_by_id", None)
        data.pop("approved_on", None)
    item.set_data(data)
    item.updated_at = datetime.utcnow()


@cyber_bp.route("/register/<kind>/<int:item_id>", methods=["GET", "POST"])
@login_required
def register_edit(kind, item_id):
    need_manage()
    spec = kind_or_404(kind)
    item = CyberItem.query.filter_by(id=item_id, kind=kind).first_or_404()
    if request.method == "POST":
        _apply(item, spec)
        db.session.commit()
        flash("Saved.", "success")
        return redirect(url_for("cyber.register", kind=kind))
    return render_template("cyber/register_form.html", kind=kind, spec=spec, item=item, users=users_choices(), active=kind, kinds=KINDS,
                           flags=ai_flags(item) if kind == "ai_tool" else [], risk=ai_risk(item.data) if kind == "ai_tool" else None)


@cyber_bp.route("/register/<kind>/<int:item_id>/delete", methods=["POST"])
@login_required
def register_delete(kind, item_id):
    need_manage()
    kind_or_404(kind)
    item = CyberItem.query.filter_by(id=item_id, kind=kind).first_or_404()
    db.session.delete(item)
    db.session.commit()
    flash("Removed.", "info")
    return redirect(url_for("cyber.register", kind=kind))


# ------------------------------------------------------------------ AI use log
def _ai_rows(days):
    since = datetime.utcnow() - timedelta(days=days)
    return AIUseLog.query.filter(AIUseLog.at >= since).order_by(AIUseLog.at.desc())


@cyber_bp.route("/ai-log")
@login_required
def ai_log():
    need_manage()
    days = request.args.get("days", type=int) or 30
    days = max(1, min(days, 400))
    rows = _ai_rows(days).limit(500).all()
    all_rows = _ai_rows(days).all()
    by_feature = Counter(r.feature or "?" for r in all_rows)
    by_user = Counter(r.user_name or "system" for r in all_rows)
    return render_template("cyber/ai_log.html", rows=rows, total=len(all_rows), errors=sum(1 for r in all_rows if not r.ok), images=sum(1 for r in all_rows if r.has_images),
                           unmasked=sum(1 for r in all_rows if not r.masked_tokens and not r.has_images), by_feature=by_feature.most_common(), by_user=by_user.most_common(),
                           days=days, tokens_in=sum(r.input_tokens or 0 for r in all_rows), tokens_out=sum(r.output_tokens or 0 for r in all_rows), active="ailog", kinds=KINDS)


@cyber_bp.route("/ai-log.csv")
@login_required
def ai_log_csv():
    need_manage()
    days = max(1, min(request.args.get("days", type=int) or 30, 400))
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["When (UTC)", "Person", "Feature", "Model", "Input characters", "Input tokens", "Output tokens", "Pictures sent", "Identifiers masked", "OK", "Error", "Seconds", "Page"])
    for r in _ai_rows(days).all():
        w.writerow([r.at.isoformat(timespec="seconds"), r.user_name, r.feature, r.model, r.input_chars, r.input_tokens, r.output_tokens,
                    "yes" if r.has_images else "", "yes" if r.masked_tokens else "", "yes" if r.ok else "no", r.error or "", round(r.seconds or 0, 1), r.path or ""])
    return Response(out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=ai_use_log.csv"})


# ------------------------------------------------------------------ policy
def _policy():
    _seed()
    return CyberItem.query.filter_by(kind="policy").first()


@cyber_bp.route("/policy")
@login_required
def policy():
    pol = _policy()
    ver = int(pol.status or 1)
    mine = CyberPolicyAck.query.filter_by(user_id=current_user.id, version=ver).first()
    acks = []
    if can_manage():
        got = {a.user_id: a for a in CyberPolicyAck.query.filter_by(version=ver).all()}
        acks = [(u, got.get(u.id)) for u in users_choices()]
    tools = CyberItem.query.filter_by(kind="ai_tool").order_by(CyberItem.title).all()
    return render_template("cyber/policy.html", pol=pol, version=ver, mine=mine, acks=acks, tools=tools, manage=can_manage(), active="policy", kinds=KINDS)


@cyber_bp.route("/policy/ack", methods=["POST"])
@login_required
def policy_ack():
    pol = _policy()
    ver = int(pol.status or 1)
    if not CyberPolicyAck.query.filter_by(user_id=current_user.id, version=ver).first():
        db.session.add(CyberPolicyAck(user_id=current_user.id, version=ver))
        db.session.commit()
    flash("Thank you - your acknowledgement is recorded.", "success")
    return redirect(url_for("cyber.policy"))


@cyber_bp.route("/policy/save", methods=["POST"])
@login_required
def policy_save():
    need_manage()
    pol = _policy()
    text = (request.form.get("text") or "").strip()
    if text and text != (pol.notes or "").strip():
        pol.notes = text
        pol.status = str(int(pol.status or 1) + 1)          # a new version: everyone acknowledges again
        pol.updated_at = datetime.utcnow()
        db.session.commit()
        flash(f"Policy saved as version {pol.status}. Everyone will be asked to acknowledge it again.", "success")
    return redirect(url_for("cyber.policy"))


# ------------------------------------------------------------------ access review, dormant accounts
@cyber_bp.route("/access")
@login_required
def access():
    need_manage()
    reviews = CyberAccessReview.query.order_by(CyberAccessReview.started_at.desc()).limit(12).all()
    return render_template("cyber/access.html", reviews=reviews, dormant=dormant_users(), dormant_days=DORMANT_DAYS, last=last_access_review(),
                           open_review=next((r for r in reviews if r.completed_at is None), None), active="access", kinds=KINDS)


@cyber_bp.route("/access/start", methods=["POST"])
@login_required
def access_start():
    need_manage()
    open_r = CyberAccessReview.query.filter(CyberAccessReview.completed_at.is_(None)).first()
    if open_r:
        return redirect(url_for("cyber.access_review", review_id=open_r.id))
    rv = CyberAccessReview(started_by_id=current_user.id)
    db.session.add(rv)
    db.session.flush()
    for u in _active_users():
        db.session.add(CyberAccessLine(review_id=rv.id, user_id=u.id, user_name=u.name, role=u.role, two_factor=bool(getattr(u, "totp_enabled", False)), last_seen=u.last_seen_at))
    db.session.commit()
    return redirect(url_for("cyber.access_review", review_id=rv.id))


@cyber_bp.route("/access/review/<int:review_id>")
@login_required
def access_review(review_id):
    need_manage()
    rv = CyberAccessReview.query.get_or_404(review_id)
    return render_template("cyber/access_review.html", rv=rv, undecided=sum(1 for l in rv.lines if not l.decision), can_users=user_has_permission(current_user, "manage_users"),
                           active="access", kinds=KINDS, now=datetime.utcnow())


@cyber_bp.route("/access/line/<int:line_id>", methods=["POST"])
@login_required
def access_line(line_id):
    need_manage()
    line = CyberAccessLine.query.get_or_404(line_id)
    if line.review.completed_at:
        abort(400)
    if request.form.get("decision") in ("Keep", "Reduce", "Remove"):
        line.decision = request.form["decision"]
        line.note = (request.form.get("note") or "").strip()[:300]
        line.decided_by_id, line.decided_at = current_user.id, datetime.utcnow()
        db.session.commit()
    return redirect(url_for("cyber.access_review", review_id=line.review_id) + f"#l{line.id}")


@cyber_bp.route("/access/review/<int:review_id>/complete", methods=["POST"])
@login_required
def access_complete(review_id):
    need_manage()
    rv = CyberAccessReview.query.get_or_404(review_id)
    if any(not l.decision for l in rv.lines):
        flash("Every person needs a decision (Keep, Reduce or Remove) before the review can be completed.", "danger")
        return redirect(url_for("cyber.access_review", review_id=rv.id))
    rv.completed_at, rv.completed_by_id = datetime.utcnow(), current_user.id
    rv.notes = (request.form.get("notes") or "").strip()[:1000]
    db.session.commit()
    flash("Access review completed.", "success")
    return redirect(url_for("cyber.access"))


def _deactivate(user_id):
    """Switch off an app account. Never yourself, never the last active admin."""
    if not user_has_permission(current_user, "manage_users"):
        abort(403, description="Switching an account off needs the 'Manage Team Members' permission.")
    u = User.query.get_or_404(user_id)
    if u.id == current_user.id:
        flash("You cannot switch off your own account.", "danger")
        return False
    if u.role == "admin" and User.query.filter_by(role="admin", is_active_flag=True).count() <= 1:
        flash("That is the only active admin, so it cannot be switched off.", "danger")
        return False
    u.is_active_flag = False
    db.session.commit()
    return True


@cyber_bp.route("/access/line/<int:line_id>/deactivate", methods=["POST"])
@login_required
def access_deactivate(line_id):
    need_manage()
    line = CyberAccessLine.query.get_or_404(line_id)
    if line.user_id and _deactivate(line.user_id):
        flash(f"{line.user_name}'s account is switched off.", "success")
    return redirect(url_for("cyber.access_review", review_id=line.review_id))


# ------------------------------------------------------------------ leavers
@cyber_bp.route("/leavers")
@login_required
def leavers():
    need_manage()
    rows = CyberLeaver.query.order_by(CyberLeaver.completed_at.isnot(None), CyberLeaver.last_day.desc()).all()
    return render_template("cyber/leavers.html", rows=rows, users=users_choices(), steps=LEAVER_STEPS, today=date.today(), active="leavers", kinds=KINDS)


@cyber_bp.route("/leavers/new", methods=["POST"])
@login_required
def leaver_new():
    need_manage()
    uid = request.form.get("user_id", type=int)
    u = User.query.get(uid) if uid else None
    name = (request.form.get("name") or (u.name if u else "")).strip()
    last = _d(request.form.get("last_day"))
    if not name or not last:
        flash("Give the person's name (or pick a team member) and their last day.", "danger")
        return redirect(url_for("cyber.leavers"))
    ptype = request.form.get("person_type") if request.form.get("person_type") in ("Employee", "Intern", "Contractor") else "Employee"
    row = CyberLeaver(user_id=u.id if u else None, name=name[:160], person_type=ptype, last_day=last, created_by_id=current_user.id)
    db.session.add(row)
    db.session.commit()
    return redirect(url_for("cyber.leaver", leaver_id=row.id))


@cyber_bp.route("/leavers/<int:leaver_id>", methods=["GET", "POST"])
@login_required
def leaver(leaver_id):
    need_manage()
    row = CyberLeaver.query.get_or_404(leaver_id)
    if request.method == "POST":
        steps = row.steps
        for key in LEAVER_STEPS:
            if request.form.get("step_" + key):
                steps.setdefault(key, {"at": datetime.utcnow().isoformat(timespec="seconds"), "by": me_name()})
            else:
                steps.pop(key, None)
        if row.user_id and row.user is not None and not row.user.is_active_flag:
            steps.setdefault("app", {"at": datetime.utcnow().isoformat(timespec="seconds"), "by": "system"})
        row.steps_json = json.dumps(steps)
        row.notes = (request.form.get("notes") or "").strip()[:1000]
        row.completed_at = datetime.utcnow() if not row.open_steps else None
        db.session.commit()
        flash("Saved." + (" All steps done." if row.completed_at else ""), "success")
        return redirect(url_for("cyber.leaver", leaver_id=row.id))
    return render_template("cyber/leaver.html", row=row, steps=LEAVER_STEPS, can_users=user_has_permission(current_user, "manage_users"), today=date.today(), active="leavers", kinds=KINDS)


@cyber_bp.route("/leavers/<int:leaver_id>/deactivate", methods=["POST"])
@login_required
def leaver_deactivate(leaver_id):
    need_manage()
    row = CyberLeaver.query.get_or_404(leaver_id)
    if row.user_id and _deactivate(row.user_id):
        steps = row.steps
        steps["app"] = {"at": datetime.utcnow().isoformat(timespec="seconds"), "by": me_name()}
        row.steps_json = json.dumps(steps)
        row.completed_at = datetime.utcnow() if not row.open_steps else None
        db.session.commit()
        flash("App account switched off.", "success")
    return redirect(url_for("cyber.leaver", leaver_id=row.id))


# ------------------------------------------------------------------ incidents
@cyber_bp.route("/incidents")
@login_required
def incidents():
    need_manage()
    rows = CyberIncident.query.order_by(CyberIncident.status == "Closed", CyberIncident.discovered_at.desc()).all()
    return render_template("cyber/incidents.html", rows=rows, clock=overdue_clock, active="incidents", kinds=KINDS)


def _make_incident(form, reporter):
    discovered = datetime.utcnow()
    if (form.get("discovered") or "").strip():
        try:
            discovered = datetime.strptime(form["discovered"].strip(), "%Y-%m-%dT%H:%M")
        except ValueError:
            pass
    inc = CyberIncident(title=(form.get("title") or "").strip()[:200], kind=form.get("kind") if form.get("kind") in INCIDENT_KINDS else "Other",
                        description=(form.get("description") or "").strip()[:4000], discovered_at=discovered, reported_by_id=reporter.id,
                        severity=form.get("severity") if form.get("severity") in ("Low", "Medium", "High") else "Medium",
                        personal_data=form.get("personal_data") if form.get("personal_data") in YNU else "Unknown",
                        risk_to_people=form.get("risk_to_people") if form.get("risk_to_people") in ("High", "Low", "Unknown") else "Unknown",
                        sa_clients=bool(form.get("sa_clients")), is_drill=bool(form.get("is_drill")))
    db.session.add(inc)
    db.session.flush()
    db.session.add(CyberIncidentLog(incident_id=inc.id, by_name=reporter.name, text="Incident opened." + (" (Rehearsal)" if inc.is_drill else "")))
    return inc


@cyber_bp.route("/incidents/new", methods=["GET", "POST"])
@login_required
def incident_new():
    need_manage()
    if request.method == "POST":
        if not (request.form.get("title") or "").strip():
            flash("Give the incident a short title.", "danger")
        else:
            inc = _make_incident(request.form, current_user)
            db.session.commit()
            return redirect(url_for("cyber.incident", incident_id=inc.id))
    return render_template("cyber/incident_new.html", kinds_list=INCIDENT_KINDS, report=False, now=datetime.utcnow(), active="incidents", kinds=KINDS)


@cyber_bp.route("/report", methods=["GET", "POST"])
@login_required
def report():
    """Anyone on the team can report a problem; the partners see it in the register at once."""
    if request.method == "POST":
        if not (request.form.get("title") or "").strip():
            flash("Say in a few words what happened.", "danger")
        else:
            form = {"title": request.form["title"], "kind": request.form.get("kind"), "description": request.form.get("description"), "severity": "Medium"}
            inc = _make_incident(form, current_user)
            db.session.commit()
            flash("Thank you - this has been reported to the partners. Do not delete anything or switch devices off.", "success")
            return redirect(url_for("cyber.report_done"))
    return render_template("cyber/incident_new.html", kinds_list=INCIDENT_KINDS, report=True, now=datetime.utcnow(), active="", kinds=KINDS)


@cyber_bp.route("/report/done")
@login_required
def report_done():
    return render_template("cyber/report_done.html", active="", kinds=KINDS)


@cyber_bp.route("/incidents/<int:incident_id>")
@login_required
def incident(incident_id):
    need_manage()
    inc = CyberIncident.query.get_or_404(incident_id)
    now = datetime.utcnow()
    return render_template("cyber/incident.html", inc=inc, steps=INCIDENT_STEPS, now=now, overdue=overdue_clock(inc), kinds_list=INCIDENT_KINDS,
                           potraz_hours=POTRAZ_HOURS, affected_hours=AFFECTED_HOURS, active="incidents", kinds=KINDS)


def _inc(incident_id):
    need_manage()
    return CyberIncident.query.get_or_404(incident_id)


@cyber_bp.route("/incidents/<int:incident_id>/update", methods=["POST"])
@login_required
def incident_update(incident_id):
    inc = _inc(incident_id)
    f = request.form
    inc.personal_data = f.get("personal_data") if f.get("personal_data") in YNU else inc.personal_data
    inc.risk_to_people = f.get("risk_to_people") if f.get("risk_to_people") in ("High", "Low", "Unknown") else inc.risk_to_people
    inc.sa_clients = bool(f.get("sa_clients"))
    inc.severity = f.get("severity") if f.get("severity") in ("Low", "Medium", "High") else inc.severity
    if f.get("status") in ("Open", "Contained"):
        inc.status = f["status"] if inc.status != "Closed" else "Closed"
    inc.root_cause = (f.get("root_cause") or "").strip()[:3000]
    inc.lessons = (f.get("lessons") or "").strip()[:3000]
    db.session.add(CyberIncidentLog(incident_id=inc.id, by_name=me_name(), text="Details updated."))
    db.session.commit()
    flash("Saved.", "success")
    return redirect(url_for("cyber.incident", incident_id=inc.id))


@cyber_bp.route("/incidents/<int:incident_id>/check/<key>", methods=["POST"])
@login_required
def incident_check(incident_id, key):
    inc = _inc(incident_id)
    if key not in {s[0] for s in INCIDENT_STEPS}:
        abort(404)
    checks = inc.checks
    label = next(s[2] for s in INCIDENT_STEPS if s[0] == key)
    if key in checks:
        checks.pop(key)
        text = f"Un-ticked: {label}"
    else:
        checks[key] = {"at": datetime.utcnow().isoformat(timespec="seconds"), "by": me_name()}
        text = f"Done: {label}"
    inc.checks_json = json.dumps(checks)
    db.session.add(CyberIncidentLog(incident_id=inc.id, by_name=me_name(), text=text))
    db.session.commit()
    return redirect(url_for("cyber.incident", incident_id=inc.id) + "#steps")


@cyber_bp.route("/incidents/<int:incident_id>/log", methods=["POST"])
@login_required
def incident_log(incident_id):
    inc = _inc(incident_id)
    text = (request.form.get("text") or "").strip()[:2000]
    if text:
        db.session.add(CyberIncidentLog(incident_id=inc.id, by_name=me_name(), text=text))
        checks = inc.checks
        if "log" not in checks:
            checks["log"] = {"at": datetime.utcnow().isoformat(timespec="seconds"), "by": me_name()}
            inc.checks_json = json.dumps(checks)
        db.session.commit()
    return redirect(url_for("cyber.incident", incident_id=inc.id) + "#log")


@cyber_bp.route("/incidents/<int:incident_id>/restart", methods=["POST"])
@login_required
def incident_restart(incident_id):
    """The article's gate: root cause understood, and someone independent approves the restart."""
    inc = _inc(incident_id)
    if not (inc.root_cause or "").strip():
        flash("Write down the root cause before the restart can be approved.", "danger")
    elif inc.reported_by_id == current_user.id and not inc.is_drill:
        flash("The restart must be approved by someone other than the person who reported the incident.", "danger")
    else:
        inc.restart_approved_by_id, inc.restart_approved_at = current_user.id, datetime.utcnow()
        db.session.add(CyberIncidentLog(incident_id=inc.id, by_name=me_name(), text="Restart approved: root cause understood."))
        db.session.commit()
        flash("Restart approved.", "success")
    return redirect(url_for("cyber.incident", incident_id=inc.id))


@cyber_bp.route("/incidents/<int:incident_id>/close", methods=["POST"])
@login_required
def incident_close(incident_id):
    inc = _inc(incident_id)
    if not inc.is_drill and not inc.restart_approved_at:
        flash("Close it after the restart has been approved.", "danger")
    else:
        inc.status, inc.closed_at = "Closed", datetime.utcnow()
        db.session.add(CyberIncidentLog(incident_id=inc.id, by_name=me_name(), text="Incident closed."))
        db.session.commit()
        flash("Incident closed.", "success")
    return redirect(url_for("cyber.incident", incident_id=inc.id))


# ------------------------------------------------------------------ backup restore tests
@cyber_bp.route("/backups", methods=["GET", "POST"])
@login_required
def backups():
    need_manage()
    if request.method == "POST":
        on = _d(request.form.get("tested_on")) or date.today()
        if on > date.today():
            flash("A test date cannot be in the future.", "danger")
        else:
            db.session.add(CyberBackupTest(tested_on=on, tested_by_id=current_user.id, what=(request.form.get("what") or "Database and uploaded files")[:40],
                                           source=(request.form.get("source") or "")[:60], minutes_taken=request.form.get("minutes", type=int),
                                           result=request.form.get("result") if request.form.get("result") in ("Success", "Partial", "Failed") else "Success",
                                           offline_copy="Yes" if request.form.get("offline_copy") else "No", notes=(request.form.get("notes") or "").strip()[:1000]))
            db.session.commit()
            flash("Restore test recorded.", "success")
        return redirect(url_for("cyber.backups"))
    rows = CyberBackupTest.query.order_by(CyberBackupTest.tested_on.desc(), CyberBackupTest.id.desc()).all()
    last = last_backup_test()
    return render_template("cyber/backups.html", rows=rows, last=last, age=(date.today() - last.tested_on).days if last else None, limit=BACKUP_TEST_DAYS,
                           today=date.today(), active="backups", kinds=KINDS)


# ------------------------------------------------------------------ bank-detail change call-back
@cyber_bp.route("/bank-changes")
@login_required
def bank_changes():
    need_manage()
    rows = CyberBankChange.query.order_by(CyberBankChange.status.in_(("Verified", "Reverted")), CyberBankChange.changed_at.desc()).limit(200).all()
    return render_template("cyber/bank_changes.html", rows=rows, mask=mask_number, active="bank", kinds=KINDS)


@cyber_bp.route("/bank-changes/<int:change_id>/call", methods=["POST"])
@login_required
def bank_call(change_id):
    need_manage()
    ch = CyberBankChange.query.get_or_404(change_id)
    number = (request.form.get("number_called") or "").strip()[:60]
    spoke = (request.form.get("spoke_to") or "").strip()[:120]
    if ch.status not in ("Unverified", "Called"):
        abort(400)
    if not number or not spoke:
        flash("Record the number you phoned (a number already on file, not one from the request) and who you spoke to.", "danger")
    elif ch.changed_by_id and ch.changed_by_id == current_user.id:
        flash("The call must be made by someone other than the person who changed the details.", "danger")
    else:
        ch.called_by_id, ch.called_by_name, ch.called_at = current_user.id, me_name(), datetime.utcnow()
        ch.number_called, ch.spoke_to = number, spoke
        ch.notes = (request.form.get("notes") or "").strip()[:500]
        ch.status = "Called"
        ch.approved_by_id = ch.approved_by_name = ch.approved_at = None
        db.session.commit()
        flash("Call recorded. A second person now approves.", "success")
    return redirect(url_for("cyber.bank_changes"))


@cyber_bp.route("/bank-changes/<int:change_id>/approve", methods=["POST"])
@login_required
def bank_approve(change_id):
    need_manage()
    ch = CyberBankChange.query.get_or_404(change_id)
    if ch.status != "Called":
        flash("Record the call-back first.", "danger")
    elif current_user.id in (ch.changed_by_id, ch.called_by_id):
        flash("The approver must be a third person: not the one who changed the details or the one who made the call.", "danger")
    else:
        ch.approved_by_id, ch.approved_by_name, ch.approved_at = current_user.id, me_name(), datetime.utcnow()
        ch.status = "Verified"
        db.session.commit()
        flash("Verified. The supplier can be paid again.", "success")
    return redirect(url_for("cyber.bank_changes"))


@cyber_bp.route("/bank-changes/<int:change_id>/revert", methods=["POST"])
@login_required
def bank_revert(change_id):
    """The call showed the change was not genuine: put the old details back."""
    need_manage()
    ch = CyberBankChange.query.get_or_404(change_id)
    if ch.status not in ("Unverified", "Called") or ch.supplier is None:
        abort(400)
    db.session.info["cyber_skip"] = True
    try:
        for c in ch.changes:
            setattr(ch.supplier, c["field"], c["old"] or None)
        ch.status = "Reverted"
        ch.notes = ((ch.notes or "") + f" Reverted by {me_name()} on {date.today():%d %b %Y}.").strip()
        db.session.commit()
    finally:
        db.session.info.pop("cyber_skip", None)
    flash("The old bank details are back. Tell the bank and the police if the request looks like fraud.", "info")
    return redirect(url_for("cyber.bank_changes"))


import cyber_ai_log  # noqa: E402,F401  (installs nothing by itself; app.py calls cyber_ai_log.install(app))
import cyber_client  # noqa: E402,F401
