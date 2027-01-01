import os
import click
from datetime import datetime
from flask import Flask, redirect, url_for, render_template
from flask_login import current_user
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from config import Config, INSTANCE_DIR
from extensions import db, login_manager, socketio
from timeutil import activate_cat, to_cat, now_cat, today_cat

# Everything the app shows or calls "today" is Harare time (CAT, UTC+2) - see timeutil.py.
activate_cat()
from models import User, DocumentTemplate, Permission, FilingIndexSection, StatutoryDeadline, QPDInstalmentRate, StandardChartOfAccounts


@event.listens_for(Engine, "connect")
def _set_sqlite_pragmas(dbapi_connection, connection_record):
    # Only applies to SQLite connections (harmless no-op otherwise). WAL mode
    # lets reads and writes happen concurrently instead of locking the whole
    # database file, and a busy_timeout makes a brief write collision wait and
    # retry instead of failing outright - both matter once this is hosted
    # online with more than one person using it at the same time (or more
    # than one gunicorn worker process), not just one office PC.
    if type(dbapi_connection).__module__.startswith("sqlite3"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()


def _merge_tax_engagement_types():
    """One-time (idempotent) merge of the two old tax engagement types - "Tax
    Compliance" and "Tax Advisory & Health Check" - into the single umbrella
    type "Tax Advisory". Moves every place the old names are stored:
    engagements, checklist templates, and the Document Templates library
    (including the files on disk, which live in a folder named after the type;
    a file whose name already exists in the destination keeps both, the
    incoming one getting a numeric suffix), plus the bundled TX-* tax
    templates that used to sit under the old Consulting group. Safe to run on every
    startup."""
    import shutil
    from models import Engagement, ChecklistTemplate, LEGACY_TAX_ENGAGEMENT_TYPES, TAX_ADVISORY_TYPE
    changed = False
    for model in (Engagement, ChecklistTemplate):
        for row in model.query.filter(model.type.in_(LEGACY_TAX_ENGAGEMENT_TYPES)).all():
            row.type = TAX_ADVISORY_TYPE
            changed = True
    dest_dir = os.path.join(Config.DOCUMENT_TEMPLATES_DATA_DIR, TAX_ADVISORY_TYPE)
    # The firm's bundled tax templates (TX-01..TX-05: engagement letter, CGT
    # workpaper, ...) used to be filed under "Consulting" for want of a tax
    # group in the library - they belong with Tax Advisory now.
    to_move = DocumentTemplate.query.filter(DocumentTemplate.type.in_(LEGACY_TAX_ENGAGEMENT_TYPES)).all()
    to_move += [
        t for t in DocumentTemplate.query.filter_by(type="Consulting").all()
        if (t.ref_code or "").startswith("TX-") and (t.filename or "").startswith("TX-")
    ]
    for tpl in to_move:
        src = os.path.join(Config.DOCUMENT_TEMPLATES_DATA_DIR, tpl.type, tpl.filename)
        if os.path.exists(src):
            os.makedirs(dest_dir, exist_ok=True)
            name, dot, ext = tpl.filename.rpartition(".")
            if not dot:
                name, ext = tpl.filename, ""
            candidate, n = tpl.filename, 1
            while os.path.exists(os.path.join(dest_dir, candidate)):
                n += 1
                candidate = f"{name}_{n}.{ext}" if ext else f"{name}_{n}"
            shutil.move(src, os.path.join(dest_dir, candidate))
            tpl.filename = candidate
        tpl.type = TAX_ADVISORY_TYPE
        changed = True
    if changed:
        db.session.commit()


def _rename_consulting_service():
    """One-time (idempotent) rename of the old "Consulting" service line to "Corporate Finance & Business
    Advisory" everywhere it is stored: engagements, checklist templates (the tax / CGT checklist that used to
    sit under Consulting moves to Tax Advisory), the Document Templates library (files stay in their folder -
    see models.template_folder) and task categories (tasks from Business Intelligence and IT engagements move
    to their own "IT & Business Intelligence" category). Safe to run on every startup."""
    from models import (Engagement, ChecklistTemplate, EngagementTask, PersonalTask, CORPFIN_ENGAGEMENT_TYPE,
                        LEGACY_CONSULTING_TYPE, CORPFIN_TASK_CATEGORY, IT_TASK_CATEGORY, TAX_ADVISORY_TYPE)
    changed = False
    for row in Engagement.query.filter_by(type=LEGACY_CONSULTING_TYPE).all():
        row.type = CORPFIN_ENGAGEMENT_TYPE
        changed = True
    new_name = "Corporate Finance & Advisory Engagement (General)"
    for row in ChecklistTemplate.query.filter_by(type=LEGACY_CONSULTING_TYPE).all():
        if row.name == "Tax / CGT Advisory":
            row.type = TAX_ADVISORY_TYPE
        else:
            row.type = CORPFIN_ENGAGEMENT_TYPE
            if row.name == "Consulting Engagement (General)":
                if not ChecklistTemplate.query.filter_by(name=new_name).first():
                    row.name = new_name
                    row.description = ("Checklist for corporate finance and business advisory work: scoping, financial forecasts, "
                                       "scenarios, valuation / investment analysis, reporting and close-out.")
                else:  # the new standard checklist was already seeded: keep the old one, clearly labelled
                    row.name = new_name + " - previous version"
        changed = True
    for row in DocumentTemplate.query.filter_by(type=LEGACY_CONSULTING_TYPE).all():
        row.type = CORPFIN_ENGAGEMENT_TYPE
        if row.description and "consult" in row.description.lower():
            row.description = (row.description.replace("consulting", "corporate finance / advisory")
                               .replace("Consulting", "Corporate finance / advisory"))
        changed = True
    for task in EngagementTask.query.filter_by(category=LEGACY_CONSULTING_TYPE).all():
        eng = task.engagement
        task.category = IT_TASK_CATEGORY if eng is not None and eng.type == "Business Intelligence and IT Engagements" else CORPFIN_TASK_CATEGORY
        changed = True
    for task in PersonalTask.query.filter_by(category=LEGACY_CONSULTING_TYPE).all():
        eng = task.engagement
        task.category = IT_TASK_CATEGORY if eng is not None and eng.type == "Business Intelligence and IT Engagements" else CORPFIN_TASK_CATEGORY
        changed = True
    if changed:
        db.session.commit()


def _migrate_client_acceptance_decisions():
    """One-time (idempotent) carry-over of the accept/decline decision to the client (d63). A client whose decision is still NULL gets
    Accepted if any of its engagements was accepted (so engagements that are open today stay open), else Declined if one was declined and none
    accepted, else Pending. The engagements' own sign-offs are untouched."""
    from models import Client, ClientAcceptance, Engagement
    pending = Client.query.filter(Client.acceptance_decision.is_(None)).all()
    if not pending:
        return
    for c in pending:
        recs = [r for e in c.engagements for r in [e.client_acceptance] if r is not None]
        acc = [r for r in recs if r.decision == "Accepted"]
        dec = [r for r in recs if r.decision == "Declined"]
        if acc:
            r = max(acc, key=lambda x: x.partner_signed_at or x.partner_authorized_continue_at or x.completed_at or datetime.min)
            c.acceptance_decision = "Accepted"
            c.acceptance_decision_notes = (r.decision_notes or "").strip() or "Carried over from the engagement's Client Acceptance decision."
            c.acceptance_decided_by_id = r.partner_signed_by_id or r.partner_authorized_continue_by_id or r.completed_by_id
            c.acceptance_decided_at = r.partner_signed_at or r.partner_authorized_continue_at or r.completed_at
        elif dec:
            r = dec[0]
            c.acceptance_decision = "Declined"
            c.acceptance_decision_notes = (r.decision_notes or "").strip() or "Carried over from the engagement's Client Acceptance decision."
            c.acceptance_decided_by_id = r.completed_by_id
            c.acceptance_decided_at = r.completed_at
        else:
            c.acceptance_decision = "Pending"
    db.session.commit()


def _migrate_screenings_to_client():
    """One-time (idempotent) move of sanctions / AML vetting from the engagement's Acceptance tab to the client.

    Vetting applies to every engagement for a client, so each old per-engagement screening row is merged into the client's own list
    (models.ClientSanctionsScreening). The same person screened on several engagements becomes ONE record that keeps the most severe
    result per list (Confirmed Hit > Potential Match > Clear > Not Checked) and every note. Old rows are flagged, never deleted, and
    flag reviews recorded on an acceptance for a merged row are re-pointed at the merged record."""
    from models import SanctionsScreening, ClientSanctionsScreening, AcceptanceFlagReview, SANCTIONS_SCREENING_SOURCES
    pending = SanctionsScreening.query.filter(
        db.or_(SanctionsScreening.migrated_to_client.is_(None), SanctionsScreening.migrated_to_client == False)  # noqa: E712
    ).all()
    if not pending:
        return
    severity = {"Confirmed Hit": 3, "Potential Match": 2, "Clear": 1}
    groups = {}
    for row in pending:
        acc = row.client_acceptance
        eng = acc.engagement if acc is not None else None
        if eng is None or eng.client_id is None:
            row.migrated_to_client = True
            continue
        groups.setdefault((eng.client_id, " ".join((row.individual_name or "").lower().split())), []).append(row)

    def stamp(r):
        return r.screened_at or r.auto_screened_at or r.created_at or datetime.min

    fields = [f for f, _ in SANCTIONS_SCREENING_SOURCES]
    for (client_id, _name), rows in groups.items():
        rows.sort(key=stamp, reverse=True)
        base = rows[0]
        existing = ClientSanctionsScreening.query.filter_by(client_id=client_id).all()
        match = next((e for e in existing if " ".join((e.individual_name or "").lower().split()) == _name), None)
        if match is None:
            order = max([e.order or 0 for e in existing], default=0) + 1
            nice = next((r.individual_name for r in rows if r.individual_name and r.individual_name != r.individual_name.lower() and r.individual_name != r.individual_name.upper()), base.individual_name)
            kwargs = {"client_id": client_id, "individual_name": " ".join((nice or "").split()), "role_description": base.role_description, "order": order,
                      "created_by_id": base.created_by_id, "created_at": base.created_at}
            if ClientSanctionsScreening.query.get(base.id) is None:
                kwargs["id"] = base.id          # keeps any flag review that points at it valid
            match = ClientSanctionsScreening(**kwargs)
            db.session.add(match)
            db.session.flush()
        for r in rows:
            for f in fields:
                if severity.get(getattr(r, f) or "", 0) > severity.get(getattr(match, f) or "", 0):
                    setattr(match, f, getattr(r, f))
                notes_f = f.replace("_result", "_auto_notes")
                if not getattr(match, notes_f) and getattr(r, notes_f):
                    setattr(match, notes_f, getattr(r, notes_f))
        notes = []
        for r in rows:
            n = (r.notes or "").strip()
            if n and n not in notes:
                notes.append(n)
        if notes and not (match.notes or "").strip():
            match.notes = " | ".join(notes)
        for attr in ("screened_at", "screened_by_id", "auto_screened_at", "auto_screened_by_id"):
            if getattr(match, attr) is None:
                setattr(match, attr, getattr(base, attr))
        for r in rows:
            if r.id != match.id:
                for fr in AcceptanceFlagReview.query.filter_by(client_acceptance_id=r.client_acceptance_id, flag_key=f"screening:{r.id}").all():
                    clash = AcceptanceFlagReview.query.filter_by(client_acceptance_id=fr.client_acceptance_id, flag_key=f"screening:{match.id}").first()
                    if clash is None:
                        fr.flag_key = f"screening:{match.id}"
            r.migrated_to_client = True
    db.session.commit()
    if db.engine.dialect.name == "postgresql":      # rows were saved with chosen ids: keep PostgreSQL's id counter ahead of them
        import db_indexes
        with db.engine.begin() as _conn:
            db_indexes.reset_sequences(_conn)


def _backfill_task_categories():
    """One-time (idempotent) fill for tasks that pre-date task categories:
    an engagement task takes the category implied by its engagement's type, a
    general to-do takes its engagement's category if it references one and
    "Other" otherwise. Tax Services tasks are then forced to High priority
    (the firm's rule - penalties apply). Only touches rows with no category,
    so it never overrides a category someone has chosen; the Tax Services
    priority rule is re-applied on every save by effective_task_priority."""
    from models import EngagementTask, PersonalTask, resolve_task_category, effective_task_priority
    changed = False
    for model in (EngagementTask, PersonalTask):
        for task in model.query.filter(model.category.is_(None)).all():
            engagement = task.engagement
            task.category = resolve_task_category(None, engagement, fallback="Other")
            task.priority = effective_task_priority(task.category, task.priority)
            changed = True
    if changed:
        db.session.commit()


def _number_existing_journals():
    """Give the journals made before numbering was automatic their AJE numbers, in the order they were made. A journal pushed from the
    Asset Register or Deferred Tax tab (reference PPE-REG, PPE-REG-PY, DT-PY, DT-CUR) or with no reference gets the next number on its trial
    balance and remembers its source code; a reference someone typed by hand is left as it is. Safe to run on every start-up."""
    from models import AuditAdjustment, journal_number
    pushed = {"PPE-REG", "PPE-REG-PY", "DT-PY", "DT-CUR"}
    todo = [a for a in AuditAdjustment.query.order_by(AuditAdjustment.id).all()
            if not a.source_key and ((a.reference or "").strip().upper() in pushed or not (a.reference or "").strip())]
    if not todo:
        return
    top = {}
    for tb_id, ref in db.session.query(AuditAdjustment.trial_balance_id, AuditAdjustment.reference):
        n = journal_number(ref)
        if n:
            top[tb_id] = max(top.get(tb_id, 0), n)
    for a in todo:
        code = (a.reference or "").strip().upper()
        if code in pushed:
            a.source_key = code
        top[a.trial_balance_id] = top.get(a.trial_balance_id, 0) + 1
        a.reference = f"AJE {top[a.trial_balance_id]}"
    db.session.commit()


def _add_missing_columns():
    """Lightweight auto-migration for SQLite: db.create_all() only creates
    brand-new tables, it never adds a column to a table that already exists.
    So when a code update adds a new column to an existing model (like
    Document.reference below), an already-running install's database needs a
    one-time ALTER TABLE to pick it up. This runs on every startup, checks
    what's actually there first, and only adds what's missing - so it's a
    no-op on a fresh install (the column is already in db.create_all()'s
    table definition) and safe to run repeatedly.
    """
    dialect = db.engine.dialect.name
    if dialect not in ("sqlite", "postgresql"):
        return  # only SQLite and PostgreSQL are supported; skip silently otherwise
    partner_signoff_cols = [("partner_signed_by_id", "INTEGER"), ("partner_signed_at", "DATETIME")]
    additions = {
        "document": [
            ("reference", "VARCHAR(100)"), ("substantive_area_id", "INTEGER"), ("filing_index_id", "INTEGER"),
            ("is_generated", "BOOLEAN DEFAULT 0"), ("workpaper_kind", "VARCHAR(40)"),
            ("is_current_version", "BOOLEAN DEFAULT 1"), ("in_app", "BOOLEAN DEFAULT 0"),
            ("reviewed_by_id", "INTEGER"), ("reviewed_at", "DATETIME"),
        ] + partner_signoff_cols,
        "regulatory_notice": [("text_source", "VARCHAR(20)")],
        # Audit Vault: why a document could not be read, and the check against the engagement scope (audit_scope.py)
        "audit_evidence": [("text_error", "VARCHAR(300)"), ("scope_status", "VARCHAR(16)"), ("scope_score", "INTEGER"), ("scope_note", "TEXT"), ("scope_checked_at", "DATETIME"),
                          ("wp_code", "VARCHAR(8)"), ("wp_source", "VARCHAR(8)"), ("wp_note", "TEXT")],
        "client": [("bankers", "TEXT"), ("principal_activities", "TEXT"), ("jurisdiction", "VARCHAR(120)"), ("reporting_currency", "VARCHAR(8)"), ("share_class", "VARCHAR(60)"), ("authorised_shares", "INTEGER"), ("issued_shares", "INTEGER"), ("share_par_value", "FLOAT"), ("shareholder_loan_terms", "TEXT"), ("company_number", "VARCHAR(80)"), ("logo_filename", "VARCHAR(255)"), ("cover_primary", "VARCHAR(6)"), ("cover_accent", "VARCHAR(6)"), ("tin_number", "VARCHAR(40)"), ("vat_number", "VARCHAR(40)"), ("created_by_id", "INTEGER"),
                   # d63: the decision to accept the client lives on the client (NULL = not yet carried over; see _migrate_client_acceptance_decisions)
                   ("acceptance_decision", "VARCHAR(30)"), ("acceptance_decision_notes", "TEXT"), ("acceptance_decided_by_id", "INTEGER"), ("acceptance_decided_at", "DATETIME")],
        # last_seen_at - see models.User.is_online and this file's
        # _update_last_seen - drives the Messages "who's in the app" online
        # indicator.
        "user": [("last_seen_at", "DATETIME"), ("totp_secret", "VARCHAR(64)"), ("totp_enabled", "BOOLEAN DEFAULT 0"), ("totp_last_step", "BIGINT"), ("recovery_hashes", "TEXT")],
        "income_tax_computation": [("profit_before_tax_manual", "FLOAT")],
        # d70: leave applications - existing leave records stay Approved
        "leave_record": [("status", "VARCHAR(12) DEFAULT 'Approved' NOT NULL"), ("decided_by_id", "INTEGER"), ("decided_at", "DATETIME"), ("decision_note", "VARCHAR(255)")],

        # applies_to: 'current' (the year under audit) or 'prior' (a restatement of the comparative column); carry_to_current: a prior-year
        # adjustment also restates the current year's opening balances (see financials.apply_adjustments).
        "audit_adjustment": [("applies_to", "VARCHAR(10) DEFAULT 'current'"), ("carry_to_current", "BOOLEAN DEFAULT 1"), ("source_key", "VARCHAR(30)")],
        "ppe_asset_class": [("tb_aliases", "VARCHAR(400)")],
        "ppe_asset": [("tax_disposed_on", "DATE"), ("tax_disposal_proceeds", "FLOAT"), ("opening_tax_value", "FLOAT"), ("passenger_vehicle", "BOOLEAN")],
        "message_recipient": [("recalled_at", "DATETIME"), ("deleted_at", "DATETIME")],
        "engagement": [
            ("subdivision", "VARCHAR(50)"), ("acceptance_required", "BOOLEAN DEFAULT 0"),
            ("reporting_framework", "VARCHAR(20) DEFAULT 'full_ifrs'"),
            ("cash_flow_method", "VARCHAR(10) DEFAULT 'indirect'"), ("prior_year_first_year", "BOOLEAN DEFAULT 0"), ("period_start", "DATE"),
            ("pie_listed", "BOOLEAN DEFAULT 0"), ("pie_financial_institution", "BOOLEAN DEFAULT 0"),
            ("pie_insurer", "BOOLEAN DEFAULT 0"), ("pie_asset_manager", "BOOLEAN DEFAULT 0"),
            ("pie_pension_fund", "BOOLEAN DEFAULT 0"), ("pie_medical_aid", "BOOLEAN DEFAULT 0"),
            ("pie_debt_equity_issuer", "BOOLEAN DEFAULT 0"),
            ("sme_sector", "VARCHAR(50)"), ("sme_size_band", "VARCHAR(10)"),
            ("sme_annual_turnover", "FLOAT"), ("sme_gross_assets", "FLOAT"), ("sme_staff_headcount", "INTEGER"),
            ("secretarial_activities", "TEXT"),
            ("tax_services", "TEXT"),
            ("accounting_services", "TEXT"),
        ],
        "risk_item": [
            ("module", "VARCHAR(20)"),
            ("created_by_id", "INTEGER"),
            ("created_at", "DATETIME"),
        ],
        "analytical_review_line": [("source", "VARCHAR(10) DEFAULT 'manual'")],
        "engagement_checklist_item": [
            ("reviewed_by_id", "INTEGER"),
            ("reviewed_at", "DATETIME"),
        ] + partner_signoff_cols,
        "substantive_procedure_item": [
            ("tickmark_id", "INTEGER"),
            ("trigger_event", "VARCHAR(200)"), ("responsible_role", "VARCHAR(100)"), ("target_output", "VARCHAR(200)"),
            ("procedure_kind", "VARCHAR(20)"),
        ],
        "engagement_task": [
            ("completed_by_id", "INTEGER"),
            ("completed_at", "DATETIME"),
            ("reviewed_by_id", "INTEGER"),
            ("reviewed_at", "DATETIME"),
            # category - see models.TASK_CATEGORIES; backfilled from the
            # engagement type by _backfill_task_categories on startup.
            ("category", "VARCHAR(60)"),
            # billing - see models.EngagementTask.invoice_line_id / billing_waived
            ("invoice_line_id", "INTEGER"),
            ("billing_waived", "BOOLEAN DEFAULT 0"),
        ] + partner_signoff_cols,
        "personal_task": [("category", "VARCHAR(60)")],
        # advance_application_id - a receipt created by applying a customer advance
        # (models.ClientAdvanceApplication); null for ordinary receipts.
        "receipt": [("advance_application_id", "INTEGER")],
        # ai_meta - the record of an AI first draft on a reply to ZIMRA (zimra_ai.py)
        "zimra_reply": [("ai_meta", "TEXT")],
        # tax_expense_type - which Prohibited Deductions rule a ledger expense account maps to; source - marks income
        # tax computation lines posted from that schedule so a re-post replaces only them (prohibited_deductions.py)
        "gl_account": [("tax_expense_type", "VARCHAR(60)")],
        "firm_journal": [("alloc_key", "VARCHAR(120)")],
        "expense": [("supplier_id", "INTEGER"), ("source_key", "VARCHAR(80)"), ("ledger_account_id", "INTEGER")],
        "cash_entry": [("supplier_id", "INTEGER"), ("ledger_account_id", "INTEGER")],
        "supplier_payment": [("advance_id", "INTEGER")],
        "firm_fx_config": [("prefer", "VARCHAR(10)")],
        "firm_account": [("parent_id", "INTEGER")],
        "firm_asset": [("acq_method", "VARCHAR(12)"), ("acq_account_id", "INTEGER"), ("acq_cash_account_id", "INTEGER"),
                       ("acq_cash_entry_id", "INTEGER"), ("disp_method", "VARCHAR(12)"), ("disp_account_id", "INTEGER"),
                       ("disp_cash_account_id", "INTEGER"), ("disp_cash_entry_id", "INTEGER")],
        "firm_year_end": [("cash_manual", "BOOLEAN DEFAULT 0 NOT NULL"), ("tax_manual", "BOOLEAN DEFAULT 0 NOT NULL"), ("tax_loss_bf", "FLOAT")],
        "income_tax_adjustment_line": [("source", "VARCHAR(30)")],
        "firm_tax_asset_rule": [("sia_first_percent", "FLOAT")],
        "prohibited_deduction_setup": [("assoc_fee_a", "FLOAT"), ("assoc_fee_b", "FLOAT"), ("assoc_fee_c", "FLOAT"), ("assoc_fee_pretrade", "BOOLEAN DEFAULT 0")],
        # helpful/unhelpful feedback on cached "Ask the library" answers (learning.py)
        "legislative_ask_cache": [("helpful_count", "INTEGER DEFAULT 0"), ("unhelpful_count", "INTEGER DEFAULT 0"), ("structured_json", "TEXT")],  # structured_json: the structured answer, see models.LegislativeAskCache
        # doc_type/related_reference/customs_duty - see models.VAT_DOC_TYPES:
        # credit notes, Bills of Entry and export sales. Existing rows
        # default to a plain 'Invoice', exactly what they were.
        "vat_invoice": [("doc_type", "VARCHAR(20) DEFAULT 'Invoice'"), ("related_reference", "VARCHAR(100)"), ("customs_duty", "FLOAT"), ("currency", "VARCHAR(3) DEFAULT 'USD'"), ("input_tax_denied", "BOOLEAN DEFAULT 0"), ("denial_ground", "VARCHAR(30)")],
        "vat_import_batch": [("doc_type", "VARCHAR(20) DEFAULT 'Invoice'"), ("currency", "VARCHAR(3) DEFAULT 'USD'")],
        "risk_assessment": list(partner_signoff_cols) + [
            ("q_fraud_incentive", "INTEGER"),
            ("q_fraud_opportunity", "INTEGER"),
            ("q_fraud_rationalization", "INTEGER"),
            ("q_fraud_override", "INTEGER"),
            ("q_fraud_intel", "INTEGER"),
            ("q_scheme_revenue_gl", "INTEGER"),
            ("q_scheme_asset_misappropriation", "INTEGER"),
            ("q_scheme_procurement_vendor", "INTEGER"),
            ("q_scheme_payroll_expenses", "INTEGER"),
            ("q_scheme_significance", "INTEGER"),
            ("q_threat_exposure", "INTEGER"),
            ("q_control_maturity", "INTEGER"),
            ("q_environment_complexity", "INTEGER"),
            ("q_third_party_cloud", "INTEGER"),
            ("q_aml_customer_channel", "INTEGER"),
            ("q_data_sensitivity", "INTEGER"),
            ("q_continuity_dependency", "INTEGER"),
            ("q_regulatory_legal", "INTEGER"),
            ("q_reputational", "INTEGER"),
            ("q_overall_significance", "INTEGER"),
            ("q_filing_compliance_history", "INTEGER"),
            ("q_governance_procedural_rigor", "INTEGER"),
            ("q_ownership_capital_complexity", "INTEGER"),
            ("q_transactional_activity", "INTEGER"),
            ("q_registry_standing", "INTEGER"),
            ("q_penalty_exposure", "INTEGER"),
            ("q_governance_invalidity", "INTEGER"),
            ("q_solvency_director_liability", "INTEGER"),
            ("q_encumbrance_control_risk", "INTEGER"),
        ],
        "materiality_calculation": [
            ("reviewed_by_id", "INTEGER"),
            ("reviewed_at", "DATETIME"),
            ("quantitative_important", "BOOLEAN DEFAULT 1"),
        ] + partner_signoff_cols,
        "entity_understanding": list(partner_signoff_cols),
        "entity_understanding_checklist_item": [("response_options", "TEXT")],
        "analytical_review": list(partner_signoff_cols) + [
            ("not_necessary", "BOOLEAN DEFAULT 0"), ("not_necessary_reason", "TEXT"),
        ],
        "trial_balance": list(partner_signoff_cols) + [
            ("not_applicable", "BOOLEAN DEFAULT 0"), ("not_applicable_reason", "TEXT"),
            ("marked_na_by_id", "INTEGER"), ("marked_na_at", "DATETIME"),
        ],
        "audit_opinion": [("statutory_paragraph", "TEXT")],
        "valuation_certificate": [("details_json", "TEXT")],
        "financial_statements": list(partner_signoff_cols) + [
            ("ppe_model", "VARCHAR(20)"), ("intangible_model", "VARCHAR(20)"), ("ppe_credit_current", "FLOAT"), ("ppe_credit_paid", "FLOAT"), ("ppe_credit_prior", "FLOAT"),
            ("notes_to_financial_statements", "TEXT"),
            ("related_party_note", "TEXT"), ("going_concern_note", "TEXT"), ("commitments_note", "TEXT"), ("subsequent_events_note", "TEXT"),
        ],
        "client_acceptance": [
            ("risk_conflicts_score", "INTEGER"),
            ("risk_security_score", "INTEGER"),
            ("risk_integrity_edd_score", "INTEGER"),
            ("risk_evidence_legal_score", "INTEGER"),
            ("risk_scope_capabilities_score", "INTEGER"),
            ("risk_scoring_notes", "TEXT"),
            ("conflict_threat_clear", "BOOLEAN"),
            ("conflict_threat_notes", "TEXT"),
            ("edd_completed", "BOOLEAN"),
            ("edd_notes", "TEXT"),
            ("legal_evidence_satisfactory", "BOOLEAN"),
            ("legal_evidence_notes", "TEXT"),
            ("competence_scope_confirmed", "BOOLEAN"),
            ("competence_scope_notes", "TEXT"),
            ("kyc_ubo_satisfactory", "BOOLEAN"),
            ("kyc_ubo_notes", "TEXT"),
            ("authority_background_satisfactory", "BOOLEAN"),
            ("authority_background_notes", "TEXT"),
            ("nature_of_business_risk_acceptable", "BOOLEAN"),
            ("nature_of_business_risk_notes", "TEXT"),
            ("conflict_dispute_clear", "BOOLEAN"),
            ("conflict_dispute_notes", "TEXT"),
            ("operational_capacity_confirmed", "BOOLEAN"),
            ("operational_capacity_notes", "TEXT"),
            ("tax_kyc_satisfactory", "BOOLEAN"), ("tax_kyc_notes", "TEXT"),
            ("tax_history_satisfactory", "BOOLEAN"), ("tax_history_notes", "TEXT"),
            ("tax_scope_clear", "BOOLEAN"), ("tax_scope_notes", "TEXT"),
            ("tax_integrity_acceptable", "BOOLEAN"), ("tax_integrity_notes", "TEXT"),
            ("tax_conflict_competence_clear", "BOOLEAN"), ("tax_conflict_competence_notes", "TEXT"),
            ("partner_authorized_continue_by_id", "INTEGER"),
            ("partner_authorized_continue_at", "DATETIME"),
            ("partner_authorized_continue_notes", "TEXT"),
        ],
        "engagement_query": [
            ("resolved_via_partner_override", "BOOLEAN DEFAULT 0"),
            ("partner_override_notes", "TEXT"),
        ],
        "sanctions_screening": [
            ("un_auto_notes", "TEXT"),
            ("ofac_auto_notes", "TEXT"),
            ("eu_auto_notes", "TEXT"),
            ("rbz_auto_notes", "TEXT"),
            ("fiu_auto_notes", "TEXT"),
            ("auto_screened_at", "DATETIME"),
            ("auto_screened_by_id", "INTEGER"),
            ("migrated_to_client", "BOOLEAN DEFAULT 0"),
        ],
        "client_key_person": [
            ("also_roles", "VARCHAR(120)"),
            ("number_of_shares", "VARCHAR(50)"),
            ("shareholding_percentage", "VARCHAR(50)"),
            ("id_number", "VARCHAR(100)"),
            ("nationality", "VARCHAR(100)"),
            ("address", "VARCHAR(300)"),
            ("needs_detail_review", "BOOLEAN DEFAULT 0"),
        ],
        # Legislative Update Control (Module 8) could previously only log a
        # text entry - these let it also FILE the actual instrument (an
        # Act/Notice/SI, as a PDF or image) and get an AI summary, confirmed
        # practice-area tags, and client-relevance tags. See models.
        # LegislativeUpdate's docstring.
        "legislative_update": [
            ("text_source", "VARCHAR(20)"),
            ("instrument_type", "VARCHAR(10)"),
            ("gazette_date", "DATE"),
            ("areas_json", "TEXT"),
            ("original_filename", "VARCHAR(300)"),
            ("stored_filename", "VARCHAR(300)"),
            ("extracted_text", "TEXT"),
            ("extraction_status", "VARCHAR(20)"),
            ("page_count", "INTEGER"),
            ("ai_summary", "TEXT"),
            ("ai_key_changes_json", "TEXT"),
            ("ai_suggested_areas_json", "TEXT"),
            ("ai_status", "VARCHAR(20)"),
            ("ai_error", "TEXT"),
            ("ai_processed_at", "DATETIME"),
            # Case Law filing (instrument_type == "Case") - a court judgment
            # rather than a piece of legislation. See models.LegislativeUpdate
            # and models.CASE_AUTHORITY_STATUSES for why a foreign judgment
            # (especially South African) is assessed for persuasive value
            # rather than dismissed for not being Zimbabwean law.
            ("case_citation", "VARCHAR(300)"),
            ("case_court", "VARCHAR(200)"),
            ("case_jurisdiction", "VARCHAR(100)"),
            ("ai_case_authority_status", "VARCHAR(20)"),
            ("ai_case_authority_reasoning", "TEXT"),
            ("case_authority_status", "VARCHAR(20)"),
            # News filing (instrument_type == "News") - filed by pasting a
            # URL rather than uploading a file; see models.LegislativeUpdate's
            # docstring and the has_source property.
            ("article_url", "VARCHAR(500)"),
        ],
        # The Policies & Procedures library ("Firm Library") upgraded from a
        # static depository to an AI-powered research hub - these let a
        # filed policy/procedure get its text extracted (file_text_
        # extraction.py) and AI-summarised (policy_summary.py) the same way
        # a filed Act/Notice/SI already is. See models.PolicyDocument's
        # docstring.
        "policy_document": [
            ("text_source", "VARCHAR(20)"),
            ("extracted_text", "TEXT"),
            ("extraction_status", "VARCHAR(20)"),
            ("page_count", "INTEGER"),
            ("ai_summary", "TEXT"),
            ("ai_key_points_json", "TEXT"),
            ("ai_suggested_category", "VARCHAR(50)"),
            ("ai_status", "VARCHAR(20)"),
            ("ai_error", "TEXT"),
            ("ai_processed_at", "DATETIME"),
        ],
        # status replaces the original is_done boolean (see
        # models.PersonalSubtask) - a subtask is now a "pure task" carrying
        # the same TASK_STATUSES as everything else, independent of its
        # parent to-do's own status. The old is_done/completed_at columns
        # are left in place harmlessly on any install that already created
        # this table (SQLite auto-migration only ever adds columns).
        "personal_subtask": [("status", "VARCHAR(20) DEFAULT 'To Do'")],
        # frequency - see models.PayrollTaxBand's docstring: ZIMRA publishes a
        # genuinely different PAYE band table per pay frequency, not just the
        # Monthly one divided down, so bands are now kept per-frequency
        # rather than as one global list applied to every employee. Existing
        # installs' pre-existing band rows (all entered before this column
        # existed) default to "Monthly" here, which is correct: that was the
        # only frequency the old single global list could ever have meant.
        "payroll_tax_band": [("frequency", "VARCHAR(20) DEFAULT 'Monthly'")],
        # exempt_income_total/paye_before_credits/tax_credits_total - see
        # models.Payslip's docstring and PAYSLIP_ITEM_CATEGORIES: PAYE
        # computation now supports "Exempt Income" and "Tax Credit" line
        # items (ZIMRA's own published method has both steps) - existing
        # payslips default to 0 for all three, exactly as if no such items
        # existed on them yet, which is correct (nothing retroactively
        # changes their already-stored PAYE/net pay figures).
        "payslip": [
            ("exempt_income_total", "FLOAT DEFAULT 0"),
            ("paye_before_credits", "FLOAT DEFAULT 0"),
            ("tax_credits_total", "FLOAT DEFAULT 0"),
            # apwcs - see models.Payslip's docstring and PAYROLL_TAX_CAVEAT:
            # Accident Prevention and Workers' Compensation Scheme, 1.25% of
            # Basic Salary payable to NSSA by the employer, never affecting
            # the employee's own payslip. Existing payslips default to 0,
            # same reasoning as the three fields above - nothing
            # retroactively changes an already-stored payslip; a reviewer
            # can backfill it manually (see update_payslip) or by hitting
            # Recalculate.
            ("apwcs", "FLOAT DEFAULT 0"),
        ],
        # apwcs_pct - see models.PayrollTaxSettings's docstring and
        # PAYROLL_TAX_CAVEAT: unlike the payslip-level column above, this
        # DEFAULT backfills the firm's single existing settings row
        # immediately (SQLite applies a literal ALTER TABLE ... DEFAULT to
        # existing rows, not just new ones) - so an existing install picks
        # up the firm-confirmed 1.25% rate automatically, exactly like a fresh
        # install's column default would.
        "payroll_employee": [("medical_aid_employee", "FLOAT DEFAULT 0"), ("transport_allowance", "FLOAT DEFAULT 0")],
        "deferred_tax_computation": [("ppe_tax_base_mode", "VARCHAR(10)"), ("prior_tax_rate_percent", "FLOAT")],
        "deferred_tax_item": [("prior_accounting_amount", "FLOAT"), ("prior_tax_base_amount", "FLOAT")],
        "payroll_tax_settings": [("apwcs_pct", "FLOAT DEFAULT 1.25"), ("medical_aid_supplier_id", "INTEGER"), ("ledger_from", "DATE")],
        # nssa_applicable - see PayslipItem's docstring in models.py: lets an
        # Allowance/Exempt Income item (e.g. the EMPLOYER's own medical aid
        # contribution) be excluded from NSSA Insurable Earnings specifically,
        # separate from whether it counts toward gross pay or PAYE taxable
        # income. Existing items default to True (1) - unchanged NSSA
        # behaviour for every item already on a payslip - until a firm
        # explicitly unticks it for a specific line like Medical Aid.
        "payslip_item": [("nssa_applicable", "BOOLEAN DEFAULT 1"), ("medical_aid", "VARCHAR(10)")],
        # leave_type_id/leave_days - see models.LeaveType/LeaveBalance: a
        # Time Sheet entry can now record leave taken (Annual/Sick/Special/
        # Maternity, etc.) instead of hours worked. Existing entries default
        # to NULL for both, i.e. an ordinary hours-worked entry, exactly as
        # before this feature existed.
        "time_entry": [("leave_type_id", "INTEGER"), ("leave_days", "FLOAT")],
        # reference_number/source_company_document_id - see models.
        # PermanentFileDocument's docstring: a document filed under a
        # Permanent File P-code now gets its own numbered sub-reference
        # (P1001, P1002, ...) instead of every document under the same code
        # sharing its bare "P1000", and a document auto-filed here from a
        # Company Document upload records where it came from. Existing rows
        # default to NULL for both - unchanged (bare P-code, "manually
        # filed") until a preparer renumbers them or re-uploads via Company
        # Documents.
        "permanent_file_document": [("reference_number", "INTEGER"), ("source_company_document_id", "INTEGER")],
        # estimated_annual_revenue/revenue_usd_pct - see models.QPDEstimate's
        # docstring: the dual-currency (USD/ZWG) split ZIMRA requires once a
        # client earns revenue in more than one currency. Existing estimates
        # default to NULL for both (no currency split shown) until a
        # preparer enters the actual USD % for that estimate.
        "qpd_estimate": [("estimated_annual_revenue", "FLOAT"), ("revenue_usd_pct", "FLOAT")],
        # usd_pct_snapshot/fx_rate_snapshot/paid_amount_usd/paid_amount_zwg -
        # see models.QPDInstalmentRecord's docstring: usd_pct_snapshot
        # freezes the USD/ZWG split in effect when an instalment was
        # computed; fx_rate_snapshot additionally freezes the firm's logged
        # USD:ZWG FxRate as of that date, so the ZWG-denominated portion can
        # be converted into an actual ZWG currency amount; paid_amount_usd/
        # paid_amount_zwg optionally record the actual currency breakdown of
        # what was remitted. Existing instalments default to NULL for all
        # four (no split/conversion/breakdown shown) until recomputed or
        # re-paid.
        "qpd_instalment_record": [
            ("usd_pct_snapshot", "FLOAT"), ("fx_rate_snapshot", "FLOAT"),
            ("paid_amount_usd", "FLOAT"), ("paid_amount_zwg", "FLOAT"),
        ],
        # coa_account_number - see models.StandardChartOfAccounts/COAMapping's
        # docstrings: an optional link from a remembered/trial-balance
        # account mapping to one of the firm's own Standard Chart of
        # Accounts entries, alongside the existing bare fs_category.
        # Existing rows default to NULL (no standard account chosen yet)
        # until a preparer picks one.
        # original_rate_zwl - see models.FxRate: remembers the pre-conversion
        # ZWL figure on a rate converted to ZWG, so it can't be converted
        # twice and can be undone. NULL on everything entered in ZWG.
        # estimated_annual_salaries - see models.QPDEstimate: the Salaries &
        # wages line of the return's expenses split; NULL until entered.
        "qpd_estimate": [("estimated_annual_salaries", "FLOAT")],
        "fx_rate": [("original_rate_zwl", "FLOAT")],
        "fx_average_rate": [("original_rate_zwl", "FLOAT")],
        "coa_mapping": [("coa_account_number", "VARCHAR(20)")],
        # registration_date / last_agm_date - see models.SecretarialPlan (COBE Act s165(2) and s167(2)).
        "secretarial_plan": [("registration_date", "DATE"), ("last_agm_date", "DATE")],
        "trial_balance_line": [("coa_account_number", "VARCHAR(20)"), ("sub_category", "VARCHAR(100)"), ("note_description", "TEXT")],
        # sub_category / needs_review / added_by_id / added_from_engagement_id - see models.StandardChartOfAccounts and FSSubCategory.
        "standard_chart_of_accounts": [("sub_category", "VARCHAR(100)"), ("needs_review", "BOOLEAN DEFAULT 0"),
                                       ("added_by_id", "INTEGER"), ("added_from_engagement_id", "INTEGER")],
        "qpd_trial_balance_line": [("coa_account_number", "VARCHAR(20)")],
        # recurring_invoice_id / recurrence_index - see models.RecurringInvoice:
        # set on invoices raised by a recurring schedule.
        "invoice": [("recurring_invoice_id", "INTEGER"), ("recurrence_index", "INTEGER"), ("share_token", "VARCHAR(64)"),
                    ("reminders_paused", "BOOLEAN DEFAULT 0")],
        # News Watch: where a source / story comes from (Zimbabwe, South Africa, International) - see news_watch.py
        "news_source": [("region", "VARCHAR(20) DEFAULT 'Zimbabwe'")],
        "news_item": [("region", "VARCHAR(20) DEFAULT 'Zimbabwe'"), ("wp_post_id", "INTEGER"), ("wp_url", "VARCHAR(500)"), ("wp_status", "VARCHAR(12)"),
                      ("wp_posted_at", "DATETIME"), ("wp_posted_by_id", "INTEGER")],
        # Social analytics: where a post's numbers came from (typed by hand, or imported from a platform report) - see social_analytics.py
        "social_version": [("metrics_source", "VARCHAR(10)")],
    }
    # The Managing Partner's e-signature columns (models.MPSignedMixin) - MERGED into each table's list, because some of these tables
    # (receipt, zimra_reply, invoice) already have their own entry above and a repeated key in the literal would replace it.
    for _t in ("quotation", "invoice", "credit_note", "receipt", "client_advance", "zimra_reply", "workpaper_narrative", "audit_opinion"):
        additions[_t] = list(additions.get(_t, [])) + [("mp_signed_by_id", "INTEGER"), ("mp_signed_at", "DATETIME"), ("mp_signed_key", "VARCHAR(64)")]
    def _pg_type(col_type):
        # the column types above are written for SQLite; PostgreSQL spells two of them differently
        out = col_type.replace("DATETIME", "TIMESTAMP")
        if "BOOLEAN" in out:
            # only a BOOLEAN column takes DEFAULT FALSE / TRUE - a FLOAT or INTEGER column must keep its numeric default (FLOAT DEFAULT FALSE is a PostgreSQL error)
            out = out.replace("DEFAULT 0", "DEFAULT FALSE").replace("DEFAULT 1", "DEFAULT TRUE")
        return out

    from sqlalchemy import inspect as _inspect
    _insp = _inspect(db.engine)
    with db.engine.connect() as conn:
        for table, columns in additions.items():
            if dialect == "sqlite":
                existing = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
            else:
                existing = {c["name"] for c in _insp.get_columns(table)} if _insp.has_table(table) else set()
            for col_name, col_type in columns:
                if col_name not in existing:
                    ddl = col_type if dialect == "sqlite" else _pg_type(col_type)
                    conn.execute(text(f'ALTER TABLE "{table}" ADD COLUMN {col_name} {ddl}'))
                    conn.commit()
        # A schedule can never bill the same occurrence twice (an existing
        # database can't get a table constraint added after the fact, but it
        # can get this equivalent unique index; NULLs - ordinary invoices - don't clash).
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_invoice_recurrence_idx ON invoice (recurring_invoice_id, recurrence_index)"))
        conn.commit()


def _fix_forensic_template_type():
    """One-time data fix, safe to run on every startup: the "Forensic Audit /
    Investigation" checklist template was originally seeded tagged as type
    "Assurance" (there was no dedicated type for investigative work yet).
    Now that "Investigative Engagement" is its own Engagement Type, retag
    that existing template row to match - seeding alone can't do this,
    since run_seed() only ever creates a template that doesn't already
    exist by name, it never updates one that's already there.
    """
    from models import ChecklistTemplate
    template = ChecklistTemplate.query.filter_by(name="Forensic Audit / Investigation").first()
    if template and template.type != "Investigative Engagement":
        template.type = "Investigative Engagement"
        db.session.commit()


# The Forensic Audit Client Acceptance Questionnaire's four sections were
# renamed after some engagements had already had it seeded (Independence /
# Regulatory / AML / Engagement letter / Competence -> Conflict of Interest
# & Threat Assessment / Enhanced Due Diligence (EDD) / Legal Framework &
# Evidence Control / Competence & Scope Realism), and it was later expanded
# from 3 to 6 questions per section. seed_acceptance_checklist() only ever
# seeds a checklist that's still empty, so anyone who'd already clicked
# "Add the firm's default checklist" before either change would otherwise
# be stuck: their already-seeded items carry the OLD section label, which
# no longer matches any of the four current headings, so those items
# silently fall into "Other checklist items" and every section shows "No
# checklist questions yet" - with the seed button hidden too, since the
# checklist isn't empty. This exact (old section, old wording) map lets the
# fix below relabel only genuinely-drifted items (never a custom item a
# team member typed in themselves) and then top up any of the current
# questions that are still missing, without disturbing responses/comments
# already recorded on anything.
_OLD_FORENSIC_CHECKLIST_SECTION_RENAMES = {
    ("Independence", "Have we screened all suspects, target entities, key witnesses, and related parties against our firm's active and past client database?"): "Conflict of Interest & Threat Assessment",
    ("Independence", "Have we previously provided any services (like bookkeeping or standard audits) to this client or target that could create a self-review or advocacy threat in court?"): "Conflict of Interest & Threat Assessment",
    ("Independence", "Does this investigation involve high-risk individuals, corporate retaliation, or hostile environments that require specialised physical or cybersecurity measures for our staff?"): "Conflict of Interest & Threat Assessment",
    ("Regulatory / AML", "Have we fully verified the identity of the engaging entity and its directors through standard KYC and AML protocols?"): "Enhanced Due Diligence (EDD)",
    ("Regulatory / AML", "Have we identified the Ultimate Beneficial Owners (UBOs) of both the client and the target to rule out hidden conflicts?"): "Enhanced Due Diligence (EDD)",
    ("Regulatory / AML", "Do background checks in court registries, regulatory databases, and media reports reveal a history of bad faith, fraud, or vexatious litigation by any key player?"): "Enhanced Due Diligence (EDD)",
    ("Engagement letter", "Does the client have the absolute legal authority to grant us access to the target's emails, personal devices, and financial records without breaching privacy laws (e.g., GDPR)?"): "Legal Framework & Evidence Control",
    ("Engagement letter", "Has the client or a third party already altered, deleted, or mismanaged the data, potentially damaging its admissibility in court?"): "Legal Framework & Evidence Control",
    ("Engagement letter", "Should we be retained directly by the client, or hired through their external legal counsel to shield our work under attorney-client privilege?"): "Legal Framework & Evidence Control",
    ("Competence", "Do we have available Certified Fraud Examiners (CFEs), digital forensics specialists, or industry experts required for this specific type of fraud?"): "Competence & Scope Realism",
    ("Competence", "Is the scope clearly defined (e.g., quantifying an insurance loss, tracing stolen assets, or preparing for criminal prosecution), or is the client asking for a vague \"fishing expedition\"?"): "Competence & Scope Realism",
    ("Competence", "Does the client understand that building legally sound evidence takes time, and are they willing to pay an upfront retainer to mitigate our non-payment risk?"): "Competence & Scope Realism",
}


def _fix_forensic_checklist_items():
    """One-time+idempotent startup fix - see the comment above
    _OLD_FORENSIC_CHECKLIST_SECTION_RENAMES for why this is needed. Only
    touches Client Acceptance checklists on engagements of type
    "Investigative Engagement", and only ever acts on items whose (section,
    exact wording) matches the old forensic question set or the current
    one - never a custom item a team member typed in themselves, and never
    a checklist that hasn't been started at all (an empty one is left for
    the normal "Add the firm's default checklist" button).

    The old question set's wording was also reworded (not just moved to a
    new section) when it was expanded from 3 to 6 questions per section, so
    this doesn't just relabel an old item's section and leave its old
    wording sitting there duplicating the fresh canonical question - it
    upgrades each drifted item's own text in place (by its position within
    its section, best-effort - good enough since these are advisory
    prompts, not identifiers) so any response/comment already recorded on
    it carries forward onto the closest current question, and only deletes
    it outright if that would collide with a canonical question already on
    the checklist. Whatever's still missing afterwards is added fresh.
    """
    from models import ClientAcceptance, ClientAcceptanceChecklistItem, FORENSIC_ACCEPTANCE_CHECKLIST_ITEMS, Engagement

    investigative_ids = [e.id for e in Engagement.query.filter_by(type="Investigative Engagement").with_entities(Engagement.id).all()]
    if not investigative_ids:
        return

    canonical_by_section = {}
    for section, text_ in FORENSIC_ACCEPTANCE_CHECKLIST_ITEMS:
        canonical_by_section.setdefault(section, []).append(text_)
    canonical_texts = {text_ for _section, text_ in FORENSIC_ACCEPTANCE_CHECKLIST_ITEMS}

    changed = False
    records = ClientAcceptance.query.filter(ClientAcceptance.engagement_id.in_(investigative_ids)).all()
    for record in records:
        current_items = list(record.checklist_items)  # already ordered by .order
        if not current_items:
            continue  # never seeded - leave the normal "Add default checklist" button in place

        drifted = [i for i in current_items if (i.section, i.item_text) in _OLD_FORENSIC_CHECKLIST_SECTION_RENAMES]
        if not drifted and not any(i.item_text in canonical_texts for i in current_items):
            continue  # doesn't look like it was seeded from our list - don't touch it

        live_texts = {i.item_text for i in current_items}

        if drifted:
            by_new_section = {}
            for old_item in drifted:
                new_section = _OLD_FORENSIC_CHECKLIST_SECTION_RENAMES[(old_item.section, old_item.item_text)]
                by_new_section.setdefault(new_section, []).append(old_item)

            for new_section, old_items_in_section in by_new_section.items():
                canonical_list = canonical_by_section.get(new_section, [])
                for position, old_item in enumerate(old_items_in_section):
                    target_text = canonical_list[position] if position < len(canonical_list) else None
                    if target_text and target_text not in live_texts:
                        old_item.section = new_section
                        old_item.item_text = target_text
                        live_texts.add(target_text)
                    else:
                        current_items.remove(old_item)
                        db.session.delete(old_item)
                    changed = True

        live_texts = {i.item_text for i in current_items}
        max_order = max((i.order for i in current_items), default=0)
        for section, text_ in FORENSIC_ACCEPTANCE_CHECKLIST_ITEMS:
            if text_ in live_texts:
                continue
            max_order += 1
            db.session.add(ClientAcceptanceChecklistItem(
                client_acceptance_id=record.id,
                section=section,
                item_text=text_,
                order=max_order,
            ))
            live_texts.add(text_)
            changed = True

    if changed:
        db.session.commit()


def create_app():
    app = Flask(
        __name__,
        template_folder=Config.TEMPLATE_FOLDER,
        static_folder=Config.STATIC_FOLDER,
    )
    app.config.from_object(Config)

    os.makedirs(INSTANCE_DIR, exist_ok=True)
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

    db.init_app(app)
    login_manager.init_app(app)
    socketio.init_app(app)

    import security
    security.init_security(app)
    if os.environ.get("NL_STRICT_LENGTHS"):         # test runs only: see db_strict.py
        import db_strict
        db_strict.install()

    from auth import auth_bp
    from clients import clients_bp
    from engagements import engagements_bp
    from users import users_bp
    from doc_templates import doc_templates_bp
    from hr import hr_bp
    from messages import messages_bp
    import calls  # noqa: F401 - registers the @socketio.on(...) handlers as a side effect
    from calls import calls_bp
    from acceptance import acceptance_bp
    from invoicing import invoicing_bp
    from quotations import quotations_bp
    from mpsign import mpsign_bp
    from daily_updates import daily_updates_bp
    from recurring import recurring_bp
    from receipts import receipts_bp
    from advances import advances_bp
    from prohibited_deductions import prohibited_bp
    from engagement_tax import engtax_bp
    from firm_finance import firmfs_bp
    from learning import learning_bp
    from credit_notes import credit_notes_bp
    from corporate_finance import corpfin_bp
    from statements import statements_bp
    from attendance import attendance_bp
    from invoice_send import invoice_send_bp, public_invoice_bp
    from zimra import zimra_bp
    from valuations import valuations_bp
    from finance import analytics_bp, expenses_bp
    from supplier_views import suppliers_bp
    from regulatory_notices import regulatory_notices_bp
    from company_documents import company_documents_bp
    from payroll import payroll_bp
    from tickmarks import tickmarks_bp
    from filing_index import filing_index_bp
    from permanent_file import permanent_file_bp
    from filing_archive import filing_archive_bp
    from audit_vault import audit_vault_bp
    from scan_views import scan_bp
    from tax import tax_bp
    from accounting import accounting_bp
    from monthly_tb import monthly_tb_bp
    from qpd import qpd_bp, qpd_dashboard_bp
    from standard_coa import standard_coa_bp
    from tb_setup import tb_setup_bp
    from asset_schedules import assetsched_bp
    from asset_import import assetimp_bp
    from asset_recon import assetrecon_bp
    from tb_year_import import tbyear_bp
    from tb_align import tbalign_bp
    from roll_forward import rollfwd_bp
    from cf_prior import cfprior_bp
    from wp_editor import wpedit_bp
    from deferred_tax_adj import dtadj_bp
    from whistleblower import wb_bp, wb_public_bp
    from training import training_bp

    app.register_blueprint(auth_bp)
    from two_factor import twofactor_bp, enforce_setup
    app.register_blueprint(twofactor_bp)
    app.before_request(enforce_setup)
    app.register_blueprint(clients_bp)
    app.register_blueprint(engagements_bp)
    app.register_blueprint(users_bp)
    app.register_blueprint(doc_templates_bp)
    app.register_blueprint(hr_bp)
    app.register_blueprint(messages_bp)
    app.register_blueprint(calls_bp)
    app.register_blueprint(acceptance_bp)
    app.register_blueprint(invoicing_bp)
    app.register_blueprint(quotations_bp)
    app.register_blueprint(mpsign_bp)
    app.register_blueprint(daily_updates_bp)
    app.register_blueprint(recurring_bp)
    app.register_blueprint(receipts_bp)
    app.register_blueprint(advances_bp)
    app.register_blueprint(learning_bp)
    app.register_blueprint(prohibited_bp)
    app.register_blueprint(engtax_bp)
    app.register_blueprint(firmfs_bp)
    app.register_blueprint(credit_notes_bp)
    app.register_blueprint(corpfin_bp)
    app.register_blueprint(statements_bp)
    app.register_blueprint(attendance_bp)
    app.register_blueprint(invoice_send_bp)
    app.register_blueprint(public_invoice_bp)
    app.register_blueprint(zimra_bp)
    app.register_blueprint(valuations_bp)
    app.register_blueprint(analytics_bp)
    app.register_blueprint(expenses_bp)
    app.register_blueprint(suppliers_bp)
    app.register_blueprint(regulatory_notices_bp)
    app.register_blueprint(company_documents_bp)
    app.register_blueprint(payroll_bp)
    app.register_blueprint(tickmarks_bp)
    app.register_blueprint(filing_index_bp)
    app.register_blueprint(permanent_file_bp)
    app.register_blueprint(filing_archive_bp)
    app.register_blueprint(audit_vault_bp)
    app.register_blueprint(scan_bp)
    app.register_blueprint(tax_bp)
    app.register_blueprint(accounting_bp)
    app.register_blueprint(monthly_tb_bp)
    app.register_blueprint(qpd_bp)
    app.register_blueprint(qpd_dashboard_bp)
    app.register_blueprint(standard_coa_bp)
    app.register_blueprint(tb_setup_bp)
    app.register_blueprint(assetsched_bp)
    app.register_blueprint(assetimp_bp)
    app.register_blueprint(assetrecon_bp)
    from ppe_revaluation import ppereval_bp
    app.register_blueprint(ppereval_bp)
    app.register_blueprint(tbyear_bp)
    app.register_blueprint(tbalign_bp)
    app.register_blueprint(rollfwd_bp)
    app.register_blueprint(cfprior_bp)
    app.register_blueprint(wpedit_bp)
    from engagement_brief import brief_bp      # audit objective & scope + instruction documents on the engagement Overview tab
    app.register_blueprint(brief_bp)
    from cyber_gov import cyber_bp                  # cyber and AI governance (firm side): registers, AI use log, incidents, access, bank-change call-back
    from cyber_client import cyberclient_bp         # IT/cyber section on engagements and client cyber-readiness reviews
    import cyber_ai_log
    app.register_blueprint(cyber_bp)
    app.register_blueprint(cyberclient_bp)
    cyber_ai_log.install(app)                       # notes every AI call (never its content) in the AI use log
    from risk_engine import riskeng_bp       # Audit Engine: risk assessment built from the trial balance on the Risks tab
    app.register_blueprint(riskeng_bp)
    from procedure_plan import procplan_bp  # Audit Engine: planned procedures built from the accepted risks (Risks tab)
    app.register_blueprint(procplan_bp)
    from wp_engine import wpgen_bp           # Audit Engine: risk assessment & audit plan (Word/Excel) and lead schedules (Excel), built from the engagement's data
    app.register_blueprint(wpgen_bp)
    from wp_templates import wptpl_bp        # the firm's ready-made audit templates, added from Document Templates
    app.register_blueprint(wptpl_bp)
    from tax_reports import taxreports_bp
    app.register_blueprint(taxreports_bp)
    from news_watch import news_bp
    app.register_blueprint(news_bp)
    from leads import leads_bp, page_bp as leads_page_bp
    app.register_blueprint(leads_bp)
    app.register_blueprint(leads_page_bp)
    from social import social_bp
    app.register_blueprint(social_bp)
    app.register_blueprint(dtadj_bp)
    from cover_pages import covers_bp
    app.register_blueprint(covers_bp)
    from backup import backup_bp, nav_state as _backup_nav_state, start_scheduler as _start_backups
    app.register_blueprint(backup_bp)

    @app.context_processor
    def _backup_alert_ctx():
        if current_user.is_authenticated and current_user.role in ("admin", "partner"):
            return {"backup_alert": _backup_nav_state()}
        return {"backup_alert": ""}
    _start_backups(app)

    @app.context_processor
    def _asset_push_preview_ctx():
        import asset_recon
        return {"asset_push_preview": asset_recon.preview_for_template}
    app.register_blueprint(wb_bp)
    app.register_blueprint(wb_public_bp)

    @app.errorhandler(403)
    def forbidden(error):
        """A plain "Forbidden" gave no clue why. Show the specific reason the
        route supplied (not on the team, acceptance not cleared, missing
        permission) and a way back."""
        reason = getattr(error, "description", None)
        if not reason or reason.startswith("You don't have the permission"):
            reason = ("Your account does not have permission to do this. If you think it should, ask an "
                      "Admin or Partner to check your access rights.")
        if not current_user.is_authenticated:
            return reason, 403
        return render_template("errors/403.html", reason=reason), 403
    app.register_blueprint(training_bp)

    @app.route("/")
    def index():
        if current_user.is_authenticated:
            return redirect(url_for("engagements.dashboard"))
        return redirect(url_for("auth.login"))

    @app.before_request
    def _update_last_seen():
        """Lightweight presence tracking behind the Messages "who's online"
        indicator (see models.User.last_seen_at/is_online) - stamps the
        current user's last_seen_at on any authenticated request. Throttled
        to at most once a minute per user so an active session doesn't write
        to the database on every single page load/asset request; the
        ONLINE_THRESHOLD_MINUTES window in models.py is wider than this
        throttle, so it never makes someone look offline sooner than that
        window just because of the throttle."""
        if current_user.is_authenticated:
            now = datetime.utcnow()
            if not current_user.last_seen_at or (now - current_user.last_seen_at).total_seconds() > 60:
                current_user.last_seen_at = now
                db.session.commit()

    @app.before_request
    def _enforce_client_scope():
        """Staff and Supervisors may only open the clients they work on (see
        models.client_scope_ids). Every route that names a client - in its URL,
        its posted form or its query string (client_id) - is checked here, once,
        rather than in each route; routes that reach a client through a
        document id (invoice, receipt, company document ...) check it in their
        own access helper."""
        from flask import request, abort
        from models import client_scope_ids, CLIENT_RESTRICTED_ROLES
        if not current_user.is_authenticated or current_user.role not in CLIENT_RESTRICTED_ROLES:
            return
        raw = (request.view_args or {}).get("client_id")
        if raw is None:
            raw = request.values.get("client_id")
        if raw in (None, ""):
            return
        try:
            client_id = int(raw)
        except (TypeError, ValueError):
            return
        scope = client_scope_ids(current_user)
        if scope is not None and client_id not in scope:
            abort(403, description=(
                "You are not working on this client, so you cannot open it. Clients are limited to the people on "
                "their engagements. Ask the engagement's Partner or Manager (or an Admin) to add you to the team."
            ))

    @app.before_request
    def _raise_due_recurring_invoices():
        """No background scheduler on this hosting, so due recurring-invoice
        occurrences are raised (as Drafts) the first time anyone uses the app
        each day - see recurring.daily_check."""
        from recurring import daily_check
        daily_check(app)

    # Thousand separators (and brackets for negative amounts) on every figure the templates print with '%.2f'|format(x) (and %.0f, %.1f, %+.2f ...): 1250000 -> 1,250,000.00.
    # Anything else the filter is used for (a non-number, several arguments, other format strings) behaves exactly as Jinja's own `format`.
    # Where a plain number is needed (the value/max of a number box, a data- attribute) the template uses |plainfmt instead.
    import re as _re
    import numbers as _numbers
    from decimal import Decimal as _Decimal
    from jinja2.filters import do_format as _jinja_format
    _plain_float_fmt = _re.compile(r"^%(\+?)\.(\d)f$")

    def _grouped_format(value, *args, **kwargs):
        if len(args) == 1 and not kwargs and isinstance(value, str):
            m = _plain_float_fmt.match(value)
            n = args[0]
            if m and isinstance(n, (_numbers.Real, _Decimal)) and not isinstance(n, bool):
                sign, d = m.group(1), m.group(2)
                if not sign and d in ("0", "2"):
                    # Money: a negative amount is shown in brackets, (1,234.50), never with a minus sign; a figure that rounds to
                    # nothing is plain 0.00 / 0 (never "-0.00" or "(0.00)"). Rates and percentages (%.1f, %.4f) keep their minus sign.
                    txt = f"{abs(n):,.{d}f}"
                    return f"({txt})" if n < 0 and txt.strip("0.,") else txt
                return f"{n:{sign},.{d}f}"
        return _jinja_format(value, *args, **kwargs)

    app.jinja_env.filters["format"] = _grouped_format
    app.jinja_env.filters["plainfmt"] = _jinja_format

    # Stored timestamps are UTC; `{{ x.created_at|cat }}` shows them as CAT.
    app.jinja_env.filters["cat"] = to_cat
    app.jinja_env.globals["now_cat"] = now_cat
    app.jinja_env.globals["today_cat"] = today_cat
    import act_import
    app.jinja_env.globals["act_words"] = act_import.words
    import cobe_checks
    app.jinja_env.globals["cobe_deadlines"] = cobe_checks.DEADLINES   # the COBE Act's time limits, shown on the Secretarial plan
    app.jinja_env.globals["act_ref"] = act_import.ref_link   # {{ act_ref('16(1)(m)') }}: links a section reference to the Act's own wording

    def _cash_choices():
        import cashbook
        return cashbook.choosable_accounts()
    app.jinja_env.globals["cash_choices"] = _cash_choices

    def _cash_current(key):
        import cashbook
        return cashbook.current_choice(key)
    app.jinja_env.globals["cash_current"] = _cash_current

    # The Managing Partner's e-signature for the printed documents (a data: URI, empty when the image is missing).
    import brand_docs as _brand
    import mpsign as _mpsign
    app.jinja_env.globals["mp_signature_for"] = _brand.signature_uri_for
    app.jinja_env.globals["mp_signed"] = _brand.signature_valid
    app.jinja_env.globals["mp_is_managing_partner"] = _brand.is_managing_partner
    app.jinja_env.globals["mp_can_sign"] = _mpsign.can_sign
    app.jinja_env.globals["mp_is_signer"] = _mpsign.is_signer
    app.jinja_env.globals["mp_full_name"] = _brand.mp_full_name
    import tax_reports as _taxr
    app.jinja_env.globals["tax_reports_for"] = _taxr.reports_for
    app.jinja_env.globals["tax_report_kinds"] = _taxr.KINDS
    app.jinja_env.globals["tax_report_options"] = _taxr.new_report_options
    app.jinja_env.globals["tax_reports_configured"] = _taxr.is_configured
    app.jinja_env.globals["mp_title"] = _brand.MP_TITLE

    @app.context_processor
    def inject_globals():
        from models import user_has_permission, MessageRecipient, EngagementTask, PersonalTask, CheckInRecord
        unread = (
            MessageRecipient.query.filter_by(user_id=current_user.id, read_at=None, recalled_at=None, deleted_at=None).count()
            if current_user.is_authenticated
            else 0
        )
        open_tasks = 0
        open_check_in = None
        recurring_review_count = 0
        zimra_overdue_count = 0
        zimra_approval_count = 0
        learning_pending_count = 0
        invoice_reminder_count = 0
        daily_fire_count = 0
        news_unread_count = 0
        leads_badge = 0
        social_badge = 0
        if current_user.is_authenticated:
            from models import Invoice
            import news_watch as _nw
            news_unread_count = _nw.unread_count(current_user)
            try:
                if user_has_permission(current_user, "manage_leads"):
                    import leads as _leads
                    leads_badge = _leads.due_count()
            except Exception:
                db.session.rollback()
            try:
                if user_has_permission(current_user, "approve_social"):
                    import social as _social
                    social_badge = _social.pending_count()
            except Exception:
                db.session.rollback()
            from invoice_send import due_reminder_count
            invoice_reminder_count = due_reminder_count()
            if current_user.role in ("admin", "partner"):
                from models import DailyUpdate
                from datetime import date as _date
                daily_fire_count = DailyUpdate.query.filter(DailyUpdate.update_date == _date.today(), DailyUpdate.fire_urgent.is_(True)).count()
            from zimra import overdue_response_count, awaiting_approval_count
            zimra_overdue_count = overdue_response_count()
            zimra_approval_count = awaiting_approval_count()
            if current_user.role in ("partner", "admin"):
                from models import FirmLesson
                learning_pending_count = FirmLesson.query.filter_by(status="Proposed").count()
            # draft invoices raised by recurring schedules, waiting for review
            recurring_review_count = Invoice.query.filter(Invoice.status == "Draft", Invoice.recurring_invoice_id.isnot(None)).count()
            open_tasks = (
                EngagementTask.query.filter_by(assigned_to_id=current_user.id).filter(EngagementTask.status != "Done").count()
                + PersonalTask.query.filter_by(assigned_to_id=current_user.id).filter(PersonalTask.status != "Done").count()
            )
            # Powers the Check In / Check Out button in the top bar (see
            # hr.check_in/check_out) - shown on every page, not just the Time
            # Sheets page, so staff can clock in/out from wherever they are.
            open_check_in = CheckInRecord.query.filter_by(user_id=current_user.id, check_out_at=None).first()
        return {
            "firm_name": "Neverlank Chartered Accountants",
            "user_has_permission": user_has_permission,
            "unread_message_count": unread,
            "my_open_task_count": open_tasks,
            "open_check_in": open_check_in,
            "recurring_review_count": recurring_review_count,
            "daily_fire_count": daily_fire_count,
            "news_unread_count": news_unread_count,
            "leads_badge": leads_badge,
            "social_badge": social_badge,
            "zimra_overdue_count": zimra_overdue_count,
            "zimra_approval_count": zimra_approval_count,
            "learning_pending_count": learning_pending_count,
            "invoice_reminder_count": invoice_reminder_count,
        }

    with app.app_context():
        db.create_all()
        _add_missing_columns()
        try:                                    # lookup indexes on foreign key columns (see db_indexes.py); once made, a start-up no-op
            import db_indexes
            db_indexes.ensure_indexes(db.engine)
        except Exception as _exc:
            app.logger.warning("Could not add database indexes: %s", _exc)
        try:
            _number_existing_journals()
        except Exception as _exc:
            db.session.rollback()
            app.logger.warning("Could not number the existing journals: %s", _exc)
        _merge_tax_engagement_types()
        _rename_consulting_service()
        _backfill_task_categories()
        try:                                    # 'Premises' and 'Land & Buildings' are one asset class, called Land and Buildings
            import asset_schedules as _asched
            _asched.normalise_class_names()
        except Exception:
            db.session.rollback()
        _migrate_screenings_to_client()
        _migrate_client_acceptance_decisions()
        try:                                    # the firm's QPD Procedure Manual is filed in Policies and Procedures once
            import firm_documents
            firm_documents.file_bundled_policies()
        except Exception as _exc:
            db.session.rollback()
            app.logger.warning("Could not file the QPD Procedure Manual: %s", _exc)
        # First-run convenience: seed an admin login + starter checklist
        # templates automatically so a freshly-installed copy works with zero
        # command-line steps.
        if User.query.count() == 0:
            from seed import run_seed
            run_seed()
        elif DocumentTemplate.query.count() == 0:
            # Existing installs updated to this version won't have any
            # Document Template rows yet (new feature) - populate them from
            # the bundled originals automatically on next launch, with zero
            # steps needed from the user. Safe/idempotent either way.
            from seed import seed_document_templates
            seed_document_templates()
        # Restyled (invoice-design) Word/Excel templates: replace untouched old
        # copies in the writable library; edited ones are left alone.
        from seed import refresh_branded_document_templates
        refresh_branded_document_templates()
        # The new Tax and Advisory Services Engagement Letter replaces the old TX-01 (once; the old copy is kept in _replaced).
        from seed import replace_tx01_engagement_letter
        replace_tx01_engagement_letter()
        from seed import ensure_tx01_engagement_letter
        ensure_tx01_engagement_letter()
        # Configurable role permissions: seed_permissions() only ever adds a
        # (role, key) row that doesn't already exist, so it's safe/cheap to
        # call on every startup rather than gating it on the table being
        # empty - that's what picks up a later update's new permission keys
        # (e.g. manage_regulatory_notices, manage_sanctions_lists) on an
        # existing install without a manual migration step. A no-op on a
        # brand-new install, since run_seed() above already seeds every
        # current key.
        from seed import seed_permissions
        seed_permissions()
        # Secretarial checklist template: added once to an existing install
        # that has no Secretarial template yet (see its own docstring).
        from seed import seed_secretarial_checklist_template
        seed_secretarial_checklist_template()
        # Filing Index (FilingIndexSection): another new-feature table that
        # an existing install won't have any rows in yet - seed it the same
        # way as Document Templates above, but as its own independent check
        # (not part of the if/elif chain above it) so it still runs even
        # when Document Templates was already seeded long ago.
        if FilingIndexSection.query.count() == 0:
            from seed import seed_filing_index
            seed_filing_index()
        # Statutory Deadlines (StatutoryDeadline): another new-feature table,
        # seeded the same way as Filing Index above - pre-load the current
        # year's 4 QPD dates once, as an editable/deletable starting point,
        # never re-seeded afterwards (see seed_statutory_deadlines's own
        # docstring for why).
        if StatutoryDeadline.query.count() == 0:
            from seed import seed_statutory_deadlines
            seed_statutory_deadlines()
        # QPD Instalment Rates (QPDInstalmentRate): the $ split/dates behind
        # the client-level QPD (provisional income tax) estimator - seeded
        # the same way as Statutory Deadlines above, once, as an editable
        # starting point (see seed_qpd_instalment_rates's own docstring).
        if QPDInstalmentRate.query.count() == 0:
            from seed import seed_qpd_instalment_rates
            seed_qpd_instalment_rates()
        # Standard Chart of Accounts (StandardChartOfAccounts): a firm-wide numbered
        # account list ("Neverlank Standard") used to speed up mapping a
        # client's trial balance accounts to an IAS 1 category - seeded the
        # same way as QPD Instalment Rates above, once, as an editable
        # starting point (see seed_chart_of_accounts's own docstring).
        if StandardChartOfAccounts.query.count() == 0:
            from seed import seed_chart_of_accounts
            seed_chart_of_accounts()
        # Document Templates whose reference codes were renumbered to the
        # Filing Index's N-codes (e.g. SA-02 -> N9006) need already-seeded
        # rows on an existing install updated to match - safe/cheap to run
        # on every startup for the same reason as seed_permissions() above:
        # it only touches a row still on its exact old code, so it's a
        # no-op once done (or on a brand-new install that seeded with the
        # new codes to begin with).
        from seed import migrate_document_template_ref_codes
        migrate_document_template_ref_codes()
        _fix_forensic_template_type()
        _fix_forensic_checklist_items()
        # CR-form code renumbering under the new Companies and Other
        # Business Entities Act [Chapter 24:31] (COBE Act): old CR14 (Return
        # of Directors) is now CR6, old CR6 (Notice of Situation of
        # Registered Office) is now CR5 - see migrate_cr_form_codes's own
        # docstring. Same no-op-once-done safety as the migration above.
        from seed import migrate_cr_form_codes, migrate_secretarial_finalisation_company_summary, migrate_cobe_wording
        migrate_cr_form_codes()
        # Section numbers / time limits in the Secretarial wording corrected against the COBE Act (see cobe_checks.py);
        # must run after the CR-code migration above and before the Company Summary one below.
        migrate_cobe_wording()
        migrate_secretarial_finalisation_company_summary()
        # d62: the CR17 Company Document type was renamed ("CR17 - Annual Report (AGM)" -> "CR17 & Annual Return"); stored uploads keep
        # the label they were uploaded under, so bring them across. A no-op once done.
        from models import CompanyDocument
        CompanyDocument.query.filter_by(document_type="CR17 - Annual Report (AGM)").update({"document_type": "CR17 & Annual Return"})
        db.session.commit()
        # The Tax / CGT Advisory checklist reworded against the Capital Gains Tax Act (see cgt_checks.py).
        from seed import migrate_cgt_wording
        migrate_cgt_wording()
        # Payroll PAYE bands: seed_payroll_tax_bands() only ever populates a
        # pay frequency that currently has ZERO PayrollTaxBand rows of its
        # own, so it's safe/cheap to call on every startup (like
        # seed_permissions() above) - a no-op once every frequency has been
        # seeded or firm-customised, but it closes the gap for Fortnightly/
        # Weekly on any existing install that only ever had the old single
        # global (effectively Monthly) band list.
        from seed import seed_payroll_tax_bands
        seed_payroll_tax_bands()
        # NSSA employee/employer % and Insurable Earnings ceiling are now
        # confirmed (see PAYROLL_TAX_CAVEAT in models.py) - backfill them
        # onto an existing install whose PayrollTaxSettings row is still at
        # the old unconfirmed 0%/0%/no-ceiling defaults. Safe/cheap to call
        # on every startup for the same reason as seed_payroll_tax_bands
        # above: a no-op once done, or if the firm already customised any of
        # the three fields itself.
        from seed import seed_payroll_nssa_defaults
        seed_payroll_nssa_defaults()
        # Leave Management: seed_leave_types() only ever adds a LeaveType
        # that doesn't already exist by name, so it's safe/cheap to call on
        # every startup for the same reason as seed_payroll_tax_bands above -
        # a no-op once every statutory type has been seeded (or the firm has
        # renamed/retired one), but it closes the gap on first install.
        from seed import seed_leave_types
        seed_leave_types()

    register_cli(app)

    if os.environ.get("RENDER"):          # on the live service only: build the library search index now, not on someone's first search
        import legislation_index
        legislation_index.warm(app)

    return app


def register_cli(app):
    @app.cli.command("seed")
    def seed():
        """Seed the database with an admin user and sample checklist templates."""
        from seed import run_seed
        run_seed()
        click.echo("Database seeded.")

    @app.cli.command("refresh-sanctions-lists")
    def refresh_sanctions_lists():
        """Refresh the cached UN/OFAC/EU sanctions lists used by automated
        screening (see sanctions_data.refresh_all_sources). Run this from a
        scheduled job (e.g. a Render Cron Job hitting this command on a
        daily/weekly schedule) to keep the cache current without anyone
        having to click "Refresh lists now" in the app - see the README for
        how to set that up. Safe to run any time; each source is refreshed
        independently, so one being temporarily unreachable doesn't stop
        the others."""
        import sanctions_data
        results = sanctions_data.refresh_all_sources()
        for source, (ok, count, error) in results.items():
            if ok:
                click.echo(f"{source}: refreshed, {count} entries.")
            else:
                click.echo(f"{source}: FAILED - {error}")

    @app.cli.command("import-zimra-notices")
    @click.option("--dry-run", is_flag=True, help="List what would be imported without downloading or saving anything.")
    @click.option("--pages", type=int, default=None, help="Only fetch this many ZIMRA listing pages (20 notices/page) - use a small number to test first.")
    @click.option("--limit", type=int, default=None, help="Import at most this many new notices.")
    @click.option("--sleep", "sleep_seconds", type=float, default=1.5, help="Seconds to wait between requests to ZIMRA's server (politeness delay).")
    def import_zimra_notices(dry_run, pages, limit, sleep_seconds):
        """Bulk-import ZIMRA's Public Notices page
        (https://www.zimra.co.zw/public-notices) into Legislative Update
        Control as filed "Notice" entries, each with an AI summary - see
        zimra_notices.py. This is a CLI command rather than a button in the
        app because, at roughly 480 notices, a single web request would
        badly exceed any reasonable timeout - run it from Render's Shell
        instead, where it can take as long as it needs.

        ALWAYS run with --dry-run --pages 1 first to sanity-check what
        actually gets extracted from a real page before committing to a
        full import (see zimra_notices.py's module docstring for why).
        Safe to interrupt and re-run at any point: every notice already
        imported (matched by ZIMRA's own id) is skipped, never duplicated."""
        import zimra_notices
        zimra_notices.import_notices(
            dry_run=dry_run, max_pages=pages, limit=limit, sleep_seconds=sleep_seconds, log=click.echo,
        )

    @app.cli.command("import-zimlii-legislation")
    @click.option("--dry-run", is_flag=True, help="List what would be imported (and why it matched) without fetching or saving anything.")
    @click.option("--acts-only", is_flag=True, help="Only consider Acts/Ordinances - skip subsidiary legislation (regulations/SIs).")
    @click.option("--subsidiary-only", is_flag=True, help="Only consider subsidiary legislation (regulations/SIs) - skip Acts/Ordinances.")
    @click.option("--pages", type=int, default=None, help="Only fetch this many listing pages per collection (20 documents/page) - use a small number to test first.")
    @click.option("--limit", type=int, default=None, help="Import at most this many new documents.")
    @click.option("--sleep", "sleep_seconds", type=float, default=2.0, help="Seconds to wait between requests to ZimLII's server (politeness delay).")
    def import_zimlii_legislation(dry_run, acts_only, subsidiary_only, pages, limit, sleep_seconds):
        """Bulk-import Zimbabwean primary legislation and current subsidiary
        legislation from ZimLII (https://zimlii.org/legislation/) into
        Legislative Update Control, filtered to tax, customs, companies,
        commercial, estate duty and related Finance law - see
        zimlii_import.py for the full design and the CATEGORY_KEYWORDS list
        that decides what counts as "related". This is a CLI command rather
        than a button in the app for the same reason import-zimra-notices
        is: a few hundred documents, some of them full Acts running to
        hundreds of pages, would badly exceed a web request's timeout - run
        it from Render's Shell instead.

        ALWAYS run with --dry-run first (see zimlii_import.py's module
        docstring for the full two-step dry-run routine this needs).
        Safe to interrupt and re-run at any point: every document already
        imported (matched by its own stable ZimLII id) is skipped, never
        duplicated."""
        if acts_only and subsidiary_only:
            raise click.UsageError("--acts-only and --subsidiary-only can't both be set.")
        import zimlii_import
        zimlii_import.import_documents(
            include_acts=not subsidiary_only, include_subsidiary=not acts_only,
            dry_run=dry_run, max_pages=pages, limit=limit, sleep_seconds=sleep_seconds, log=click.echo,
        )

    @app.cli.command("import-veritas-legislation")
    @click.option("--term", "term_id", type=int, default=98, help="Veritas taxonomy term id to import from (default: 98, 'Income Tax' - https://www.veritaszim.net/taxonomy/term/98).")
    @click.option("--area", "default_area", default="Tax", help="Practice area (see LEGISLATIVE_UPDATE_AREAS) to tag every imported item with - default 'Tax', which fits term 98. Pass '' for none.")
    @click.option("--dry-run", is_flag=True, help="List what would be imported (and the identifier it matched) without downloading or saving anything.")
    @click.option("--pages", type=int, default=None, help="Only fetch this many listing pages (20 items/page) - use a small number to test first.")
    @click.option("--limit", type=int, default=None, help="Import at most this many new items.")
    @click.option("--sleep", "sleep_seconds", type=float, default=1.5, help="Seconds to wait between requests to Veritas's server (politeness delay).")
    def import_veritas_legislation(term_id, default_area, dry_run, pages, limit, sleep_seconds):
        """Bulk-import Zimbabwean tax legislation from one of Veritas
        Zimbabwe's taxonomy listing pages (default: term 98, "Income Tax",
        https://www.veritaszim.net/taxonomy/term/98) into Legislative
        Update Control - see veritas_import.py for the full design.

        Per Petros's own instruction: skips anything where the same Act or
        SI is already on file, from ANY source (Veritas, ZimLII, ZIMRA, or
        a manual entry) - see veritas_import.py's module docstring for
        exactly how that's matched. A listing item that isn't recognisably
        an Act/SI/Government Notice (e.g. a Veritas "Bill Watch" commentary
        piece) is skipped outright - only legislation itself gets filed.

        ALWAYS run with --dry-run --pages 1 first (see veritas_import.py's
        module docstring for why - this environment couldn't test the page
        parsing against the live site). Safe to interrupt and re-run at any
        point."""
        import veritas_import
        veritas_import.import_legislation(
            term_id=term_id, default_area=(default_area or None),
            dry_run=dry_run, max_pages=pages, limit=limit, sleep_seconds=sleep_seconds, log=click.echo,
        )


app = create_app()


@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))


if __name__ == "__main__":
    import threading
    import webbrowser

    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"

    print("=" * 64)
    print(" Neverlank Audit, Assurance & Corporate Finance App")
    print(" Starting up...")
    print(f" On this computer:            http://localhost:{port}")
    print(f" From other office computers: http://<this-PC-IP>:{port}")
    print(" Keep this window open while the app is in use.")
    print(" Close this window (or press CTRL+C) to stop the app.")
    print("=" * 64)

    if not debug:
        threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{port}")).start()

    # socketio.run() (not app.run()) so Messages > Call works in the
    # standalone desktop build too, not just under gunicorn on Render.
    socketio.run(app, host="0.0.0.0", port=port, debug=debug, use_reloader=False, allow_unsafe_werkzeug=True)
