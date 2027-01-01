"""Audit Vault: the evidence, the reasoning and the index of one audit engagement.

Built from the lessons of the Heron Investment court-ordered audit (HH 879-26), where hundreds of documents arrived from several
parties and every statement in the report had to be traced to paperwork:

* AuditDelivery   - one line of the "Index of documents received": date received, who supplied it, what it contained.
* AuditEvidence   - one filed document (hash, supplier, date, category); an exact duplicate is recognised, not filed twice.
* AuditEvidenceText - the text of a document, one row per page / sheet, so a search result can cite "E-014 p.3".
* AuditIssue      - one finding, opinion, limitation, query or out-of-sync item, with its authority and its status.
* AuditIssueEvidence - what supports an issue. basis is 'document' (paperwork) or 'statement' (what someone said).
  The rule built in: evidence is paperwork only, so a finding with no document behind it is flagged, not accepted.
* AuditRequest    - the requests list: what was asked of whom, when, and what came back.
"""
from datetime import datetime

ISSUE_KINDS = [
    ("finding", "Finding"),
    ("opinion", "Our opinion"),
    ("limitation", "Evidence limitation"),
    ("query", "Query to a party"),
    ("out_of_sync", "Out of sync / misplaced"),
]
ISSUE_KIND_LABELS = dict(ISSUE_KINDS)
ISSUE_STATUSES = [("open", "Open"), ("answered", "Answered"), ("reported", "In the report"), ("closed", "Closed")]
ISSUE_STATUS_LABELS = dict(ISSUE_STATUSES)
EVIDENCE_BASES = [("document", "Document (paperwork)"), ("statement", "Statement (what a person said)")]
EVIDENCE_CATEGORIES = ["Minutes and resolutions", "Registry and statutory", "Financial statements and ledgers", "Bank and payments",
                       "Contracts and leases", "Correspondence", "Court record", "Tax and ZIMRA", "Payroll and staff",
                       "Interview transcript", "Photograph or survey", "Audit report", "Working paper", "Other"]
REQUEST_STATUSES = [("open", "Open"), ("received", "Received"), ("no_reply", "No reply (limitation)"), ("closed", "Closed")]
REQUEST_STATUS_LABELS = dict(REQUEST_STATUSES)

# Wording the firm does not allow in a report that goes to Court (the final-check list from the Heron audit). Editable per run on the page.
DEFAULT_FORBIDDEN_WORDING = [
    "per source, unverified", "verbatim", "interim", "draft for comment", "we have asked", "independent review", "reviewer",
]


class AuditDelivery(db.Model):
    __tablename__ = "audit_delivery"
    id = db.Column(db.Integer, primary_key=True)
    engagement_id = db.Column(db.Integer, db.ForeignKey("engagement.id"), nullable=False, index=True)
    seq = db.Column(db.Integer, nullable=False, default=0)           # the No. in the Index of documents received
    date_received = db.Column(db.Date)
    date_text = db.Column(db.String(60))                             # as written, when a date is a range or uncertain
    supplied_by = db.Column(db.String(200))
    description = db.Column(db.Text)
    originator = db.Column(db.String(300))
    note = db.Column(db.Text)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    evidence = db.relationship("AuditEvidence", backref="delivery", lazy=True)


class AuditEvidence(db.Model):
    __tablename__ = "audit_evidence"
    __table_args__ = (db.UniqueConstraint("engagement_id", "ref_no", name="uq_audit_evidence_ref"),)
    id = db.Column(db.Integer, primary_key=True)
    engagement_id = db.Column(db.Integer, db.ForeignKey("engagement.id"), nullable=False, index=True)
    client_id = db.Column(db.Integer, db.ForeignKey("client.id"), index=True)
    delivery_id = db.Column(db.Integer, db.ForeignKey("audit_delivery.id"), index=True)
    ref_no = db.Column(db.String(12), nullable=False)               # E-001, E-002 ... never reused
    title = db.Column(db.String(300))
    original_filename = db.Column(db.String(255), nullable=False)
    stored_filename = db.Column(db.String(255), nullable=False)
    sha256 = db.Column(db.String(64), index=True)
    size_bytes = db.Column(db.BigInteger)
    ext = db.Column(db.String(12))
    category = db.Column(db.String(60), default="Other")
    supplied_by = db.Column(db.String(200))
    date_received = db.Column(db.Date)
    doc_date = db.Column(db.Date)                                     # the date the document itself bears, if known
    is_report = db.Column(db.Boolean, default=False)                  # a report we issued, filed with the evidence
    notes = db.Column(db.Text)
    text_status = db.Column(db.String(24))                            # extracted, no_text_found, unsupported_format, error
    page_count = db.Column(db.Integer)
    text_error = db.Column(db.String(300))                            # why the text could not be read (shown on the page), blank when it could
    scope_status = db.Column(db.String(16))                           # in_scope / related / no_link / excluded / no_scope (audit_scope.py); blank = not checked
    scope_score = db.Column(db.Integer)                               # 0-100, how much of the best-matching scope item the document covers
    scope_note = db.Column(db.Text)                                   # JSON: the scope items and words that matched
    scope_checked_at = db.Column(db.DateTime)
    wp_code = db.Column(db.String(8), index=True)                     # the Filing Index section (N3100 ...) the document supports (audit_evidence_report.py); N0000 = not placed yet
    wp_source = db.Column(db.String(8))                               # auto (placed by the app) / manual (chosen by a person, never overwritten)
    wp_note = db.Column(db.Text)                                      # JSON: the phrases that placed it, and the key passage with its page
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow)
    texts = db.relationship("AuditEvidenceText", backref="evidence", lazy=True, cascade="all, delete-orphan")


class AuditEvidenceText(db.Model):
    __tablename__ = "audit_evidence_text"
    id = db.Column(db.Integer, primary_key=True)
    evidence_id = db.Column(db.Integer, db.ForeignKey("audit_evidence.id"), nullable=False, index=True)
    engagement_id = db.Column(db.Integer, db.ForeignKey("engagement.id"), nullable=False, index=True)
    unit = db.Column(db.String(60))                                   # "p.3", "Sheet: Ledger", "all"
    text = db.Column(db.Text)


class AuditIssue(db.Model):
    __tablename__ = "audit_issue"
    __table_args__ = (db.UniqueConstraint("engagement_id", "ref_no", name="uq_audit_issue_ref"),)
    id = db.Column(db.Integer, primary_key=True)
    engagement_id = db.Column(db.Integer, db.ForeignKey("engagement.id"), nullable=False, index=True)
    ref_no = db.Column(db.String(12), nullable=False)               # I-001 ...
    kind = db.Column(db.String(20), nullable=False, default="finding")
    term = db.Column(db.String(60))                                   # which term of reference it falls under, e.g. "(b) statutory compliance"
    title = db.Column(db.String(300), nullable=False)
    statement = db.Column(db.Text)                                    # what we say
    authority = db.Column(db.Text)                                    # the section / Article / case our opinion rests on
    status = db.Column(db.String(20), default="open")
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    links = db.relationship("AuditIssueEvidence", backref="issue", lazy=True, cascade="all, delete-orphan")


class AuditIssueEvidence(db.Model):
    __tablename__ = "audit_issue_evidence"
    id = db.Column(db.Integer, primary_key=True)
    issue_id = db.Column(db.Integer, db.ForeignKey("audit_issue.id"), nullable=False, index=True)
    evidence_id = db.Column(db.Integer, db.ForeignKey("audit_evidence.id"), index=True)   # None for a statement with no file behind it
    basis = db.Column(db.String(12), nullable=False, default="document")
    locator = db.Column(db.String(120))                                # "p.3", "Sheet: Ledger row 41"
    note = db.Column(db.Text)
    evidence = db.relationship("AuditEvidence")


class AuditRequest(db.Model):
    __tablename__ = "audit_request"
    id = db.Column(db.Integer, primary_key=True)
    engagement_id = db.Column(db.Integer, db.ForeignKey("engagement.id"), nullable=False, index=True)
    seq = db.Column(db.Integer, nullable=False, default=0)
    to_party = db.Column(db.String(200))
    description = db.Column(db.Text, nullable=False)
    date_raised = db.Column(db.Date)
    status = db.Column(db.String(12), default="open")
    answer_note = db.Column(db.Text)
    evidence_id = db.Column(db.Integer, db.ForeignKey("audit_evidence.id"))
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class AuditSectionReading(db.Model):
    """The preparer's "reading of the result" for one working paper section of the Audit Vault pack (audit_reading.py): drafted by Claude from the
    section's figures and passages (client identifiers masked) and then edited by a person, or written by hand. One row per section."""
    __tablename__ = "audit_section_reading"
    __table_args__ = (db.UniqueConstraint("engagement_id", "code", name="uq_audit_section_reading"),)
    id = db.Column(db.Integer, primary_key=True)
    engagement_id = db.Column(db.Integer, db.ForeignKey("engagement.id"), nullable=False, index=True)
    code = db.Column(db.String(8), nullable=False)                    # the Filing Index section, e.g. N3100
    text = db.Column(db.Text)
    source = db.Column(db.String(8), default="claude")                # claude (as drafted) / edited (a person changed it) / manual (written by hand)
    model = db.Column(db.String(60))
    drafted_at = db.Column(db.DateTime)
    edited_at = db.Column(db.DateTime)
    edited_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))


class AuditReportPart(db.Model):
    """One part of the court/audit report written from the Audit Vault (audit_report.py): A summary and opinion, B scope and limits, C1.. one opinion per
    term of reference, E1.. other matters (one per issue), F recommendations, G outstanding items; code SET holds the report's cover details as JSON.
    Drafted by Claude from the file's own facts (client names masked) or built by the app, then edited by a person."""
    __tablename__ = "audit_report_part"
    __table_args__ = (db.UniqueConstraint("engagement_id", "code", name="uq_audit_report_part"),)
    id = db.Column(db.Integer, primary_key=True)
    engagement_id = db.Column(db.Integer, db.ForeignKey("engagement.id"), nullable=False, index=True)
    code = db.Column(db.String(12), nullable=False)
    title = db.Column(db.String(300))
    text = db.Column(db.Text)
    confidence = db.Column(db.String(24))                              # Low / Low to medium / Medium / High - for the term-of-reference opinions
    source = db.Column(db.String(8), default="claude")                 # claude / auto (built by the app) / edited / manual
    model = db.Column(db.String(60))
    drafted_at = db.Column(db.DateTime)
    edited_at = db.Column(db.DateTime)
    edited_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
