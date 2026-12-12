"""The QPD processing checklist staff tick for each client, tax year and quarter.

The steps and internal deadlines follow the firm's QPD Procedure Manual (sections 4 and 8 and Appendix A). If the manual changes,
change ITEMS here to match. A tick is keyed by the step's first field, so never reuse a key for a different step.
"""
from datetime import date, datetime, timedelta

from extensions import db
from models import QPDChecklistTick, REVIEWER_ROLES

QUARTERS = (1, 2, 3, 4)

# Internal deadlines (day, month) by quarter, from the manual's section 4.
DEADLINES = {
    "request": ((23, 2), (26, 5), (26, 8), (20, 11)),
    "data": ((8, 3), (8, 6), (8, 9), (3, 12)),
    "computation": ((10, 3), (10, 6), (10, 9), (5, 12)),
    "review": ((13, 3), (13, 6), (13, 9), (8, 12)),
    "approval": ((16, 3), (16, 6), (16, 9), (11, 12)),
    "return": ((19, 3), (19, 6), (19, 9), (14, 12)),
    "payment": ((25, 3), (25, 6), (25, 9), (20, 12)),
}

# (key, step, deadline, may be marked "not applicable", reviewer only)
ITEMS = (
    ("data_request", "Data request sent to the client", "request", False, False),
    ("data_complete", "Information received and complete (or escalated)", "data", False, False),
    ("fdms_vat_recon", "FDMS to VAT reconciled in Neverlank App (VAT-registered clients)", "data", True, False),
    ("prior_qpds", "Earlier QPDs agreed to the TaRMS ledger", "data", True, False),
    ("currency_test", "Currency test done (50:50 basis where foreign currency income exceeds 50%)", "computation", False, False),
    ("computation", "Computation prepared and signed, including any catch-up of earlier shortfalls", "computation", False, False),
    ("manager_review", "Manager review cleared", "review", False, True),
    ("client_approval", "Client approval received in writing", "approval", False, False),
    ("return_filed", "ITF12B filed on TaRMS and acknowledgement saved", "return", False, False),
    ("client_advised", "Client told the amounts, currencies and payment date", "return", False, False),
    ("payment_proof", "Proof of payment received", "payment", False, False),
    ("ledger_check", "TaRMS ledger allocation checked (tax type, period and currency)", "payment", False, False),
    ("file_complete", "Quarter file complete on the client's record", "payment", False, False),
)


def _working_day(day):
    """A weekend deadline moves to the Friday before (the manual's rule). Public holidays are not known to the app."""
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def deadline(tax_year, quarter, name):
    day, month = DEADLINES[name][quarter - 1]
    return _working_day(date(tax_year, month, day))


def current_quarter(tax_year, today):
    """The first quarter of tax_year whose payment date has not passed (4 once all have)."""
    for quarter in QUARTERS:
        day, month = DEADLINES["payment"][quarter - 1]
        if today <= date(tax_year, month, day):
            return quarter
    return 4


def _ticks(client_id, tax_year, quarter):
    rows = QPDChecklistTick.query.filter_by(client_id=client_id, tax_year=tax_year, quarter=quarter).all()
    return {r.item_key: r for r in rows}


def build(client_id, tax_year, quarter, user, today):
    """Everything the checklist card shows."""
    ticks = _ticks(client_id, tax_year, quarter)
    rows = []
    for key, label, due_name, na_allowed, reviewer_only in ITEMS:
        tick = ticks.get(key)
        state = tick.state if tick else ""
        due = deadline(tax_year, quarter, due_name)
        rows.append({
            "key": key, "label": label, "due": due, "na_allowed": na_allowed and not (key == "prior_qpds" and quarter > 1),
            "locked": reviewer_only and user.role not in REVIEWER_ROLES, "reviewer_only": reviewer_only,
            "state": state, "tick": tick, "overdue": not state and today > due,
        })
    return {
        "quarter": quarter, "rows": rows, "total": len(rows),
        "done": sum(1 for r in rows if r["state"]), "overdue": sum(1 for r in rows if r["overdue"]),
        "return_date": _return_date(tax_year, quarter),
    }


def _return_date(tax_year, quarter):
    """ZIMRA's own return date (20 March, 20 June, 20 September, 15 December), shown unadjusted."""
    day, month = ((20, 3), (20, 6), (20, 9), (15, 12))[quarter - 1]
    return date(tax_year, month, day)


def save(client_id, tax_year, quarter, form, user):
    """Apply the steps this person changed. Each step posts its new state and the state the page showed ("was_<key>"), so saving a
    page that was opened earlier never undoes a tick a colleague added in the meantime. Returns (number changed, warnings).
    Does not commit."""
    ticks = _ticks(client_id, tax_year, quarter)
    changed, refused = 0, []
    for key, label, _due, na_allowed, reviewer_only in ITEMS:
        if f"was_{key}" not in form:
            continue
        state, was = form.get(f"state_{key}", ""), form.get(f"was_{key}", "")
        if state == was:
            continue
        if state not in ("", "done", "na") or (state == "na" and (not na_allowed or (key == "prior_qpds" and quarter > 1))):
            refused.append(f"'{label}' cannot be marked that way.")
            continue
        if reviewer_only and user.role not in REVIEWER_ROLES:
            refused.append(f"'{label}' can only be ticked by a Supervisor, Partner or Admin.")
            continue
        tick = ticks.get(key)
        if not tick:
            tick = QPDChecklistTick(client_id=client_id, tax_year=tax_year, quarter=quarter, item_key=key)
            db.session.add(tick)
        tick.state, tick.updated_by_id, tick.updated_at = state, user.id, datetime.utcnow()
        changed += 1
    return changed, refused


def progress_by_client(client_ids, tax_year, quarter):
    """{client_id: steps done or not applicable} for the dashboard, in one query."""
    if not client_ids:
        return {}
    keys = [item[0] for item in ITEMS]
    rows = (db.session.query(QPDChecklistTick.client_id, db.func.count(QPDChecklistTick.id))
            .filter(QPDChecklistTick.client_id.in_(client_ids), QPDChecklistTick.tax_year == tax_year,
                    QPDChecklistTick.quarter == quarter, QPDChecklistTick.state != "", QPDChecklistTick.item_key.in_(keys))
            .group_by(QPDChecklistTick.client_id).all())
    return dict(rows)
