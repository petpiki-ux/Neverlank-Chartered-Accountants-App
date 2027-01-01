"""Audit Vault pages: every document an audit rests on, searchable page by page, with the issues register and the requests list.

Lives under an engagement (/engagements/<id>/audit-vault). Access is the engagement's own rule (Partner, Manager, team, Admin). The heavy
lifting is in audit_vault_service.py, which the bulk importer (tools/import_audit_bundle.py) shares. Search and the checks are built into the
app; the AI is used only by the optional "Ask the evidence" box, and only to read the passages the search found.
"""
import json
import os
import re
import shutil
import logging
import queue
import threading
import time
import tempfile
from datetime import date, datetime

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from extensions import db
from models import (AuditDelivery, AuditEvidence, AuditIssue, AuditIssueEvidence, AuditRequest, Engagement, EVIDENCE_BASES, EVIDENCE_CATEGORIES,
                    ISSUE_KINDS, ISSUE_STATUSES, REQUEST_STATUSES, DEFAULT_FORBIDDEN_WORDING, ISSUE_KIND_LABELS, ISSUE_STATUS_LABELS,
                    REQUEST_STATUS_LABELS)
import audit_vault_service as svc
import audit_scope
import audit_evidence_report as report
import audit_workpaper_pack as pack
import audit_reading
import audit_report
import ocr_reader

audit_vault_bp = Blueprint("audit_vault", __name__, url_prefix="/engagements/<int:engagement_id>/audit-vault")


def _engagement(engagement_id):
    from engagements import _ensure_engagement_access
    eng = db.session.get(Engagement, engagement_id) or abort(404)
    _ensure_engagement_access(eng)
    return eng


def _evidence(engagement, evidence_id):
    ev = db.session.get(AuditEvidence, evidence_id)
    if ev is None or ev.engagement_id != engagement.id:
        abort(404)
    return ev


def _date(value):
    value = (value or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    return None


def _back(engagement, tab="documents", **kw):
    return redirect(url_for("audit_vault.home", engagement_id=engagement.id, tab=tab, **kw))


@audit_vault_bp.route("")
@login_required
def home(engagement_id):
    eng = _engagement(engagement_id)
    tab = request.args.get("tab", "documents")
    ctx = dict(engagement=eng, tab=tab, categories=EVIDENCE_CATEGORIES, issue_kinds=ISSUE_KINDS, issue_statuses=ISSUE_STATUSES,
               request_statuses=REQUEST_STATUSES, bases=EVIDENCE_BASES, kind_labels=ISSUE_KIND_LABELS, status_labels=ISSUE_STATUS_LABELS,
               request_labels=REQUEST_STATUS_LABELS, forbidden="\n".join(DEFAULT_FORBIDDEN_WORDING))
    q = (request.args.get("q") or "").strip()
    ctx["q"] = q
    ctx["counts"] = {
        "docs": AuditEvidence.query.filter_by(engagement_id=eng.id).count(),
        "issues": AuditIssue.query.filter_by(engagement_id=eng.id).count(),
        "requests": AuditRequest.query.filter_by(engagement_id=eng.id).count(),
    }
    if tab == "documents":
        query = AuditEvidence.query.filter_by(engagement_id=eng.id)
        cat, sup = request.args.get("category") or "", (request.args.get("supplied_by") or "").strip()
        f_scope, f_status = request.args.get("scope") or "", request.args.get("status") or ""
        if cat:
            query = query.filter_by(category=cat)
        if sup:
            query = query.filter(AuditEvidence.supplied_by.ilike(f"%{sup}%"))
        if f_scope == "unchecked":
            query = query.filter(AuditEvidence.scope_status.is_(None))
        elif f_scope:
            query = query.filter(AuditEvidence.scope_status == f_scope)
        if f_status == "problem":
            query = query.filter(AuditEvidence.text_status.in_(["error", "no_text_found", "unsupported_format", "not_configured"]))
        _resume_pending(current_app._get_current_object(), eng)
        by, sc = _counts(eng)
        groups = {msg: n for msg, n in db.session.query(AuditEvidence.text_error, db.func.count(AuditEvidence.id)).filter(
            AuditEvidence.engagement_id == eng.id, AuditEvidence.text_error.isnot(None)).group_by(AuditEvidence.text_error).all()}
        prof = audit_scope.build_profile(eng)
        ctx.update(scope_counts=sc, status_counts=by, error_groups=sorted(groups.items(), key=lambda kv: -kv[1])[:8], scope_labels=audit_scope.STATUS_LABELS,
                   scope_colours=audit_scope.STATUS_COLOURS, scope_items=len(prof["items"]), scope_limits=len(prof["limits"]), f_scope=f_scope, f_status=f_status)
        ctx.update(docs=query.order_by(AuditEvidence.ref_no).all(), f_category=cat, f_supplied=sup,
                   unreadable=AuditEvidence.query.filter(AuditEvidence.engagement_id == eng.id,
                                                          AuditEvidence.text_status.in_(["no_text_found", "error", "unsupported_format", "not_configured"])).count(),
                   scan_reader=ocr_reader.status_summary())
    elif tab == "report":
        ctx.update(readings=audit_reading.readings_by_code(eng.id), ai=audit_reading.status(), report=report.collect(eng), schedule=report.current_schedule(eng.id), pack_doc=report.current_doc(eng.id, pack.KIND), choices=report.section_choices(), scope_colours=audit_scope.STATUS_COLOURS,
                   queue=_JOBS.qsize(), partial=False)
    elif tab == "writer":
        ctx.update(_writer_ctx(eng))
    elif tab == "bulk":
        ctx["pending"] = AuditEvidence.query.filter(AuditEvidence.engagement_id == eng.id, AuditEvidence.text_status == "pending").count()
    elif tab == "search":
        ctx["hits"] = svc.search(eng.id, q, category=request.args.get("category") or None) if q else []
    elif tab == "issues":
        issues, flags = svc.review_engagement(eng.id)
        ctx.update(issues=issues, flags=flags, all_evidence=AuditEvidence.query.filter_by(engagement_id=eng.id).order_by(AuditEvidence.ref_no).all())
    elif tab == "requests":
        ctx["requests"] = AuditRequest.query.filter_by(engagement_id=eng.id).order_by(AuditRequest.seq).all()
    elif tab == "deliveries":
        ctx["deliveries"] = AuditDelivery.query.filter_by(engagement_id=eng.id).order_by(AuditDelivery.seq).all()
    return render_template("audit_vault/home.html", **ctx)


# ------------------------------------------------------------------------------------------------------------------ documents
@audit_vault_bp.route("/upload", methods=["POST"])
@login_required
def upload(engagement_id):
    eng = _engagement(engagement_id)
    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        flash("Choose one or more files (or a zip of files) to file.", "error")
        return _back(eng)
    upload_dir = os.path.join(current_app.config["UPLOAD_FOLDER"], "audit_vault")
    meta = dict(supplied_by=(request.form.get("supplied_by") or "").strip() or None, date_received=_date(request.form.get("date_received")),
                category=request.form.get("category") or "Other", is_report=bool(request.form.get("is_report")), user_id=current_user.id,
                notes=(request.form.get("notes") or "").strip() or None, allow_scan=bool(request.form.get("read_scans")), defer_text=True)
    delivery = None
    if request.form.get("new_delivery"):
        seq = (db.session.query(db.func.max(AuditDelivery.seq)).filter_by(engagement_id=eng.id).scalar() or 0) + 1
        delivery = AuditDelivery(engagement_id=eng.id, seq=seq, date_received=meta["date_received"], supplied_by=meta["supplied_by"],
                                 description=(request.form.get("delivery_description") or "").strip() or None, created_by_id=current_user.id)
        db.session.add(delivery)
        db.session.flush()
    filed, dup, fail, new_ids = 0, [], 0, []
    scratch = tempfile.mkdtemp(prefix="avault_")
    try:
        for f in files:
            name = svc.clean_filename(f.filename)
            tmp = os.path.join(scratch, "in_" + name)
            f.save(tmp)
            try:
                if svc._ext(name) == "zip":
                    results = svc.file_zip(eng, tmp, upload_dir=upload_dir, scratch_dir=os.path.join(scratch, "z"), delivery_id=delivery.id if delivery else None, **meta)
                else:
                    results = [svc.file_document(eng, tmp, name, upload_dir=upload_dir, delivery_id=delivery.id if delivery else None, **meta)]
            except Exception as exc:                           # a bad file must not stop the rest
                db.session.rollback()
                fail += 1
                flash(f"{name}: could not be filed ({str(exc)[:120]}).", "error")
                continue
            for r in results:
                if r.status == "filed":
                    filed += 1
                    new_ids.append(r.evidence.id)
                else:
                    dup.append(f"{r.evidence.original_filename if r.evidence else name}: {r.message}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if new_ids:      # reading the pages (a big workbook, a scan) can take minutes, so it is done after the page has been returned
        _read_in_background(current_app._get_current_object(), new_ids, upload_dir, meta["allow_scan"])
    msg = f"{filed} document(s) filed; their pages are being read in the background (refresh in a minute or two to search them)." if filed else "No new document filed."
    if dup:
        msg += f" {len(dup)} exact duplicate(s) were not filed again: " + "; ".join(dup[:6]) + ("..." if len(dup) > 6 else "")
    flash(msg, "success" if filed or dup else "error")
    return _back(eng)


@audit_vault_bp.route("/evidence/<int:evidence_id>")
@login_required
def evidence_detail(engagement_id, evidence_id):
    eng = _engagement(engagement_id)
    ev = _evidence(eng, evidence_id)
    links = (AuditIssueEvidence.query.join(AuditIssue, AuditIssue.id == AuditIssueEvidence.issue_id)
             .filter(AuditIssueEvidence.evidence_id == ev.id, AuditIssue.engagement_id == eng.id).all())
    same = AuditEvidence.query.filter(AuditEvidence.engagement_id == eng.id, AuditEvidence.sha256 == ev.sha256, AuditEvidence.id != ev.id).all()
    import json as _json
    try:
        _wn = _json.loads(ev.wp_note or "{}") or {}
    except Exception:
        _wn = {}
    _labels = report.section_labels()
    wp = {"code": ev.wp_code or "", "label": _labels.get(ev.wp_code or "", ""), "manual": (ev.wp_source or "") == "manual",
          "why": _wn.get("why") or [], "passage": _wn.get("passage") or "", "unit": _wn.get("unit") or ""}
    return render_template("audit_vault/evidence.html", wp=wp, wp_choices=report.section_choices(), engagement=eng, ev=ev, links=links, same=same, categories=EVIDENCE_CATEGORIES,
                           deliveries=AuditDelivery.query.filter_by(engagement_id=eng.id).order_by(AuditDelivery.seq).all(), kind_labels=ISSUE_KIND_LABELS,
                           scan_reader=ocr_reader.status_summary(), scope=audit_scope.explain(ev))


@audit_vault_bp.route("/evidence/<int:evidence_id>/update", methods=["POST"])
@login_required
def evidence_update(engagement_id, evidence_id):
    eng = _engagement(engagement_id)
    ev = _evidence(eng, evidence_id)
    ev.title = (request.form.get("title") or ev.title or "").strip()[:300]
    ev.category = request.form.get("category") or ev.category
    ev.supplied_by = (request.form.get("supplied_by") or "").strip()[:200] or None
    ev.date_received = _date(request.form.get("date_received"))
    ev.doc_date = _date(request.form.get("doc_date"))
    ev.notes = (request.form.get("notes") or "").strip() or None
    ev.is_report = bool(request.form.get("is_report"))
    db.session.commit()
    flash(f"{ev.ref_no} updated.", "success")
    return redirect(url_for("audit_vault.evidence_detail", engagement_id=eng.id, evidence_id=ev.id))


@audit_vault_bp.route("/evidence/<int:evidence_id>/file")
@login_required
def evidence_file(engagement_id, evidence_id):
    eng = _engagement(engagement_id)
    ev = _evidence(eng, evidence_id)
    folder = os.path.join(current_app.config["UPLOAD_FOLDER"], "audit_vault")
    path = os.path.join(folder, ev.stored_filename)
    if not os.path.isfile(path):
        abort(404)
    return send_file(path, as_attachment=True, download_name=f"{ev.ref_no} {ev.original_filename}")


# ------------------------------------------------------------------------------------------------------------------ issues
@audit_vault_bp.route("/issues/add", methods=["POST"])
@login_required
def issue_add(engagement_id):
    eng = _engagement(engagement_id)
    title = (request.form.get("title") or "").strip()
    if not title:
        flash("Give the issue a title.", "error")
        return _back(eng, "issues")
    i = AuditIssue(engagement_id=eng.id, ref_no=svc.next_issue_ref(eng.id), kind=request.form.get("kind") or "finding",
                   term=(request.form.get("term") or "").strip()[:60] or None, title=title[:300],
                   statement=(request.form.get("statement") or "").strip() or None, authority=(request.form.get("authority") or "").strip() or None,
                   status="open", created_by_id=current_user.id)
    db.session.add(i)
    db.session.commit()
    flash(f"{i.ref_no} recorded.", "success")
    return _back(eng, "issues")


@audit_vault_bp.route("/issues/<int:issue_id>/update", methods=["POST"])
@login_required
def issue_update(engagement_id, issue_id):
    eng = _engagement(engagement_id)
    i = db.session.get(AuditIssue, issue_id)
    if i is None or i.engagement_id != eng.id:
        abort(404)
    i.kind = request.form.get("kind") or i.kind
    i.term = (request.form.get("term") or "").strip()[:60] or None
    i.title = (request.form.get("title") or i.title).strip()[:300]
    i.statement = (request.form.get("statement") or "").strip() or None
    i.authority = (request.form.get("authority") or "").strip() or None
    i.status = request.form.get("status") or i.status
    db.session.commit()
    return _back(eng, "issues")


@audit_vault_bp.route("/issues/<int:issue_id>/link", methods=["POST"])
@login_required
def issue_link(engagement_id, issue_id):
    eng = _engagement(engagement_id)
    i = db.session.get(AuditIssue, issue_id)
    if i is None or i.engagement_id != eng.id:
        abort(404)
    basis = request.form.get("basis") or "document"
    ev_id = request.form.get("evidence_id", type=int)
    if ev_id:
        _evidence(eng, ev_id)
    if basis == "document" and not ev_id:
        flash("A document link needs a document. For what someone said, choose Statement.", "error")
        return _back(eng, "issues")
    db.session.add(AuditIssueEvidence(issue_id=i.id, evidence_id=ev_id or None, basis=basis, locator=(request.form.get("locator") or "").strip()[:120] or None,
                                      note=(request.form.get("note") or "").strip() or None))
    db.session.commit()
    return _back(eng, "issues")


@audit_vault_bp.route("/issues/link/<int:link_id>/delete", methods=["POST"])
@login_required
def issue_unlink(engagement_id, link_id):
    eng = _engagement(engagement_id)
    link = db.session.get(AuditIssueEvidence, link_id)
    if link is None or link.issue.engagement_id != eng.id:
        abort(404)
    db.session.delete(link)
    db.session.commit()
    return _back(eng, "issues")


# ------------------------------------------------------------------------------------------------------------------ requests
@audit_vault_bp.route("/requests/add", methods=["POST"])
@login_required
def request_add(engagement_id):
    eng = _engagement(engagement_id)
    text = (request.form.get("description") or "").strip()
    if not text:
        flash("Say what was asked for.", "error")
        return _back(eng, "requests")
    seq = (db.session.query(db.func.max(AuditRequest.seq)).filter_by(engagement_id=eng.id).scalar() or 0) + 1
    db.session.add(AuditRequest(engagement_id=eng.id, seq=seq, to_party=(request.form.get("to_party") or "").strip()[:200] or None, description=text,
                                date_raised=_date(request.form.get("date_raised")) or date.today(), status="open", created_by_id=current_user.id))
    db.session.commit()
    return _back(eng, "requests")


@audit_vault_bp.route("/requests/<int:req_id>/update", methods=["POST"])
@login_required
def request_update(engagement_id, req_id):
    eng = _engagement(engagement_id)
    r = db.session.get(AuditRequest, req_id)
    if r is None or r.engagement_id != eng.id:
        abort(404)
    r.status = request.form.get("status") or r.status
    r.answer_note = (request.form.get("answer_note") or "").strip() or None
    ev_id = request.form.get("evidence_id", type=int)
    if ev_id:
        _evidence(eng, ev_id)
    r.evidence_id = ev_id or None
    db.session.commit()
    return _back(eng, "requests")


# ------------------------------------------------------------------------------------------------------------------ checks, exports, ask
@audit_vault_bp.route("/wording", methods=["POST"])
@login_required
def wording(engagement_id):
    eng = _engagement(engagement_id)
    text = request.form.get("text") or ""
    phrases = [p for p in (request.form.get("forbidden") or "").splitlines() if p.strip()]
    found = svc.wording_check(text, phrases)
    return render_template("audit_vault/home.html", engagement=eng, tab="wording", text=text, found=found, forbidden="\n".join(phrases or DEFAULT_FORBIDDEN_WORDING),
                           categories=EVIDENCE_CATEGORIES, counts={"docs": 0, "issues": 0, "requests": 0}, q="")


@audit_vault_bp.route("/ask", methods=["POST"])
@login_required
def ask(engagement_id):
    eng = _engagement(engagement_id)
    question = (request.form.get("question") or "").strip()
    result = svc.ask_evidence(eng.id, question) if question else {"status": "no_passages", "answer": "", "passages": []}
    return render_template("audit_vault/home.html", engagement=eng, tab="ask", question=question, result=result, categories=EVIDENCE_CATEGORIES,
                           forbidden="", counts={"docs": 0, "issues": 0, "requests": 0}, q="")


@audit_vault_bp.route("/export/<kind>.xlsx")
@login_required
def export(engagement_id, kind):
    eng = _engagement(engagement_id)
    if kind == "index":
        data, name = svc.export_index_xlsx(eng), "Index of documents received"
    elif kind == "issues":
        data, name = svc.export_issues_xlsx(eng), "Issues and requests register"
    else:
        abort(404)
    import io
    return send_file(io.BytesIO(data), as_attachment=True, download_name=f"{name} - {eng.client.name}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ------------------------------------------------------------------------------------------------------------------ whole-folder upload
# The browser cuts each file into 8 MB pieces (under the 25 MB request limit) and sends them in order; the server appends them to a partial
# file and, when the last piece arrives, files the document exactly as the normal upload does (exact duplicates are skipped). A piece that
# arrives at the wrong place is refused with the size the server holds, so the browser can carry on from there after a dropped connection.
MAX_BULK_FILE = 1024 * 1024 * 1024
_READ_SLOTS = threading.Semaphore(2)          # at most two documents are read in the background at once
SKIP_NAMES = {"thumbs.db", ".ds_store", "desktop.ini"}
UNREAD_STATUSES = ["pending", "error", "no_text_found", "unsupported_format", "not_configured"]   # waiting, failed, or a scan that was not read


def _incoming_dir():
    d = os.path.join(current_app.config["UPLOAD_FOLDER"], "audit_vault", "_incoming")
    os.makedirs(d, exist_ok=True)
    return d


# ---------------------------------------------------------------------------------------------------- the background worker
# ONE worker thread reads documents one after another, so the pages of the app stay quick while a big bundle is read (before, every
# document got its own thread and they competed with the page requests). The queue lives in memory; a document that was waiting when the
# server restarted (a deploy) is still 'pending' in the database and is put back in the queue the next time the Vault is opened
# (_resume_pending), so nothing stays stuck.
log = logging.getLogger(__name__)
_JOBS = queue.Queue()
_QUEUED = set()                      # evidence ids waiting or being read
_STATE = {"thread": None, "current": None, "done": 0, "failed": 0, "since": None}
_LOCK = threading.Lock()


def _upload_dir():
    return os.path.join(current_app.config["UPLOAD_FOLDER"], "audit_vault")


def _worker(app):
    while True:
        try:
            job = _JOBS.get(timeout=30)
        except queue.Empty:
            with _LOCK:
                if _JOBS.empty():
                    _STATE["thread"], _STATE["current"] = None, None
                    return
            continue
        eid = job[1] if job[0] == "read" else None
        with app.app_context():
            try:
                if job[0] == "read":
                    _STATE["current"] = eid
                    svc.read_pending(eid, job[2], job[3])
                    _ev = db.session.get(AuditEvidence, eid)
                    if _ev is not None:
                        _DIRTY.add(_ev.engagement_id)
                elif job[0] == "scope":
                    audit_scope.check_engagement(job[1])
                    report.classify_engagement(job[1], only_unplaced=True)
                    _DIRTY.add(job[1])
                elif job[0] == "reading":
                    _e = db.session.get(Engagement, job[1])
                    if _e is not None:
                        audit_reading.draft(_e, job[2])
                        _DIRTY.add(job[1])
                elif job[0] == "writepart":
                    _e = db.session.get(Engagement, job[1])
                    if _e is not None:
                        audit_report.draft(_e, job[2])
                elif job[0] == "place":
                    report.classify_engagement(job[1])
                    _DIRTY.add(job[1])
                _STATE["done"] += 1
            except Exception as exc:
                db.session.rollback()
                _STATE["failed"] += 1
                log.exception("audit vault: background job %s failed", job[:2])
                if eid:
                    try:
                        ev = db.session.get(AuditEvidence, eid)
                        if ev is not None:
                            ev.text_status, ev.text_error = "error", ("The reader stopped on this file: " + str(exc))[:300]
                            db.session.commit()
                    except Exception:
                        db.session.rollback()
            finally:
                _QUEUED.discard(eid)
                _STATE["current"] = None
                _refresh_reports()
                db.session.remove()
        time.sleep(0.05)             # let page requests in between documents


_DIRTY = set()                       # engagements whose running report (the Audit Evidence Schedule working paper) needs rebuilding
_LAST_REPORT = {}
REPORT_EVERY = 120                   # while a long queue is being read, refresh the working paper at most this often (seconds)


def _refresh_reports():
    """Rebuild the Audit Evidence Schedule of every engagement whose documents changed: as soon as the queue is empty, and every couple of
    minutes while a long queue is still being read. Never raises - the reading must go on even if a refresh fails."""
    now = time.time()
    for eid in list(_DIRTY):
        if not _JOBS.empty() and now - _LAST_REPORT.get(eid, 0) < REPORT_EVERY:
            continue
        _DIRTY.discard(eid)
        try:
            eng = db.session.get(Engagement, eid)
            if eng is not None:
                report.file_schedule(eng)
                pack.file_pack(eng)
                _LAST_REPORT[eid] = time.time()
        except Exception:
            db.session.rollback()
            log.exception("audit vault: could not refresh the evidence schedule of engagement %s", eid)


def _enqueue(app, jobs):
    with _LOCK:
        for j in jobs:
            if j[0] == "read":
                if j[1] in _QUEUED:
                    continue
                _QUEUED.add(j[1])
            _JOBS.put(j)
        if _STATE["thread"] is None or not _STATE["thread"].is_alive():
            _STATE["since"] = _STATE["since"] or time.time()
            t = threading.Thread(target=_worker, args=(app,), daemon=True, name="audit-vault-reader")
            _STATE["thread"] = t
            t.start()


def _read_in_background(app, evidence_ids, upload_dir, allow_scan):
    _enqueue(app, [("read", eid, upload_dir, allow_scan) for eid in evidence_ids])


def _resume_pending(app, eng):
    """Put back in the queue every document of this engagement still 'pending' that the worker does not know about (after a restart)."""
    ids = [e.id for e in AuditEvidence.query.filter(AuditEvidence.engagement_id == eng.id, AuditEvidence.text_status == "pending").all() if e.id not in _QUEUED]
    if ids:
        _read_in_background(app, ids, _upload_dir(), True)
    return len(ids)


def _counts(eng):
    rows = db.session.query(AuditEvidence.text_status, db.func.count(AuditEvidence.id)).filter_by(engagement_id=eng.id).group_by(AuditEvidence.text_status).all()
    by = {(k or "unknown"): n for k, n in rows}
    srows = db.session.query(AuditEvidence.scope_status, db.func.count(AuditEvidence.id)).filter_by(engagement_id=eng.id).group_by(AuditEvidence.scope_status).all()
    sc = {(k or "unchecked"): n for k, n in srows}
    return by, sc


@audit_vault_bp.route("/progress")
@login_required
def progress(engagement_id):
    """JSON for the progress bar: how many documents are waiting / read / unreadable and what the reader is doing."""
    eng = _engagement(engagement_id)
    _resume_pending(current_app._get_current_object(), eng)
    by, sc = _counts(eng)
    total = sum(by.values())
    pending = by.get("pending", 0)
    cur = None
    if _STATE["current"]:
        ev = db.session.get(AuditEvidence, _STATE["current"])
        cur = (ev.ref_no + " " + ev.original_filename[:60]) if ev is not None and ev.engagement_id == eng.id else "a document of another engagement"
    body = {"total": total, "pending": pending, "extracted": by.get("extracted", 0), "errors": by.get("error", 0),
            "unread": sum(by.get(k, 0) for k in ("no_text_found", "unsupported_format", "not_configured")),
            "queue": _JOBS.qsize(), "reading": cur, "worker_alive": bool(_STATE["thread"] and _STATE["thread"].is_alive()),
            "scope": sc, "placed": AuditEvidence.query.filter(AuditEvidence.engagement_id == eng.id, AuditEvidence.wp_code.isnot(None),
                                                                AuditEvidence.wp_code != report.UNALLOCATED).count()}
    return json.dumps(body), 200, {"Content-Type": "application/json", "Cache-Control": "no-store"}


@audit_vault_bp.route("/bulk/begin", methods=["POST"])
@login_required
def bulk_begin(engagement_id):
    """Optionally record the whole folder as one line of the Index of documents received. Returns {"delivery_id": n or null}."""
    eng = _engagement(engagement_id)
    delivery_id = None
    if request.form.get("new_delivery"):
        seq = (db.session.query(db.func.max(AuditDelivery.seq)).filter_by(engagement_id=eng.id).scalar() or 0) + 1
        d = AuditDelivery(engagement_id=eng.id, seq=seq, date_received=_date(request.form.get("date_received")),
                          supplied_by=(request.form.get("supplied_by") or "").strip()[:200] or None,
                          description=(request.form.get("delivery_description") or "").strip() or None, created_by_id=current_user.id)
        db.session.add(d)
        db.session.commit()
        delivery_id = d.id
    return json.dumps({"delivery_id": delivery_id}), 200, {"Content-Type": "application/json"}


@audit_vault_bp.route("/bulk/chunk", methods=["POST"])
@login_required
def bulk_chunk(engagement_id):
    eng = _engagement(engagement_id)
    def reply(obj, code=200):
        return json.dumps(obj), code, {"Content-Type": "application/json"}
    uid = re.sub(r"[^0-9a-f]", "", (request.form.get("upload_id") or "").lower())[:32]
    name = svc.clean_filename(request.form.get("name") or "")
    offset = request.form.get("offset", type=int)
    total = request.form.get("total", type=int)
    piece = request.files.get("chunk")
    if not uid or offset is None or total is None or piece is None or total > MAX_BULK_FILE or total < 0:
        return reply({"error": "bad request"}, 400)
    if name.lower() in SKIP_NAMES or name.startswith("~$"):
        return reply({"status": "skipped", "message": "system file ignored"})
    part = os.path.join(_incoming_dir(), f"{current_user.id}_{eng.id}_{uid}.part")
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if offset == 0 and have:
        os.remove(part)
        have = 0
    if offset != have:
        return reply({"error": "out of step", "have": have}, 409)
    data = piece.read()
    with open(part, "ab") as f:
        f.write(data)
    have += len(data)
    if have > total:
        os.remove(part)
        return reply({"error": "file larger than announced"}, 400)
    if have < total:
        return reply({"status": "partial", "have": have})
    # the last piece: file it
    relpath = (request.form.get("relpath") or "").replace("\\", "/").strip("/")
    folder = os.path.dirname(relpath)
    notes = ("Folder: " + folder) if folder else None
    delivery_id = request.form.get("delivery_id", type=int)
    if delivery_id:
        d = db.session.get(AuditDelivery, delivery_id)
        if d is None or d.engagement_id != eng.id:
            delivery_id = None
    upload_dir = os.path.join(current_app.config["UPLOAD_FOLDER"], "audit_vault")
    meta = dict(supplied_by=(request.form.get("supplied_by") or "").strip()[:200] or None, date_received=_date(request.form.get("date_received")),
                category=request.form.get("category") or "Other", is_report=request.form.get("is_report") == "1", user_id=current_user.id,
                notes=notes, delivery_id=delivery_id, defer_text=True, move=True)
    scan = request.form.get("read_scans") == "1"
    try:
        if svc._ext(name) == "zip":
            results = svc.file_zip(eng, part, upload_dir=upload_dir, scratch_dir=os.path.join(_incoming_dir(), f"z_{uid}"), **meta)
        else:
            results = [svc.file_document(eng, part, name, upload_dir=upload_dir, **meta)]
    except Exception as exc:
        db.session.rollback()
        return reply({"error": f"could not be filed: {str(exc)[:150]}"}, 500)
    finally:
        try:
            os.remove(part)
        except OSError:
            pass
        shutil.rmtree(os.path.join(_incoming_dir(), f"z_{uid}"), ignore_errors=True)
    filed = [r for r in results if r.status == "filed"]
    dups = [r for r in results if r.status == "duplicate"]
    if filed:
        _read_in_background(current_app._get_current_object(), [r.evidence.id for r in filed], upload_dir, scan)
    first = (filed or dups)[0] if (filed or dups) else None
    return reply({"status": "filed" if filed else "duplicate", "filed": len(filed), "duplicates": len(dups),
                  "ref": first.evidence.ref_no if first else None, "message": dups[0].message if dups and not filed else ""})


@audit_vault_bp.route("/bulk/read-pending", methods=["POST"])
@login_required
def bulk_read_pending(engagement_id):
    """Read (again) every document still waiting to be read - after a restart, or for ones that failed."""
    eng = _engagement(engagement_id)
    ids = [e.id for e in AuditEvidence.query.filter(AuditEvidence.engagement_id == eng.id, AuditEvidence.text_status.in_(UNREAD_STATUSES)).all()]
    if ids:
        _read_in_background(current_app._get_current_object(), ids, os.path.join(current_app.config["UPLOAD_FOLDER"], "audit_vault"), True)
    flash(f"Reading {len(ids)} document(s) in the background, scanned pages included; refresh in a few minutes." if ids else "Nothing is waiting to be read.", "success")
    return _back(eng)


@audit_vault_bp.route("/evidence/<int:evidence_id>/reread", methods=["POST"])
@login_required
def evidence_reread(engagement_id, evidence_id):
    """Read this one document again, scanned pages included (a poor reading, a failed one, or a file filed before scans were read)."""
    eng = _engagement(engagement_id)
    ev = _evidence(eng, evidence_id)
    ev.text_status = "pending"
    db.session.commit()
    _read_in_background(current_app._get_current_object(), [ev.id], os.path.join(current_app.config["UPLOAD_FOLDER"], "audit_vault"), True)
    flash(f"{ev.ref_no} is being read again, scanned pages included; refresh this page in a minute.", "success")
    return redirect(url_for("audit_vault.evidence_detail", engagement_id=eng.id, evidence_id=ev.id))


@audit_vault_bp.route("/scope/check", methods=["POST"])
@login_required
def scope_check_all(engagement_id):
    """Check every filed document against the engagement's scope (runs in the background worker)."""
    eng = _engagement(engagement_id)
    prof = audit_scope.build_profile(eng)
    if prof["empty"]:
        flash("Write the audit objective and scope on the engagement's Overview tab first; there is nothing to check against yet.", "error")
        return _back(eng)
    _enqueue(current_app._get_current_object(), [("scope", eng.id)])
    flash("Checking every document against the scope in the background; refresh in a minute.", "success")
    return _back(eng)


@audit_vault_bp.route("/evidence/<int:evidence_id>/scope", methods=["POST"])
@login_required
def evidence_scope(engagement_id, evidence_id):
    eng = _engagement(engagement_id)
    ev = _evidence(eng, evidence_id)
    audit_scope.check_evidence(ev, engagement=eng)
    return redirect(url_for("audit_vault.evidence_detail", engagement_id=eng.id, evidence_id=ev.id))


@audit_vault_bp.route("/uploader")
@login_required
def uploader(engagement_id):
    """The folder uploader in a window of its own, so it keeps sending while the rest of the app is used in another window."""
    eng = _engagement(engagement_id)
    return render_template("audit_vault/uploader.html", engagement=eng, categories=EVIDENCE_CATEGORIES, scan_reader=ocr_reader.status_summary())


# ------------------------------------------------------------------------------------------------------------------ working papers and the running report
@audit_vault_bp.route("/report/body")
@login_required
def report_body(engagement_id):
    """Only the body of the running report - the page asks for this every few seconds while documents are being read."""
    eng = _engagement(engagement_id)
    by, _sc = _counts(eng)
    return render_template("audit_vault/_report_body.html", engagement=eng, report=report.collect(eng), readings=audit_reading.readings_by_code(eng.id), ai=audit_reading.status(), schedule=report.current_schedule(eng.id),
                           pack_doc=report.current_doc(eng.id, pack.KIND), scope_colours=audit_scope.STATUS_COLOURS, queue=_JOBS.qsize(), pending=by.get("pending", 0), partial=True)


@audit_vault_bp.route("/report.docx")
@login_required
def report_download(engagement_id):
    """The running report as a Word file built now (nothing is filed)."""
    eng = _engagement(engagement_id)
    buf = report.build_docx(eng, report.collect(eng))
    return send_file(buf, as_attachment=True, download_name=f"Audit_Evidence_Schedule_{eng.id}_{date.today().isoformat()}.docx",
                     mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document")


@audit_vault_bp.route("/report/pack.xlsx")
@login_required
def pack_download(engagement_id):
    """The Working Paper Pack (Excel) built now; nothing is filed."""
    eng = _engagement(engagement_id)
    buf = pack.build_pack(eng)
    return send_file(buf, as_attachment=True, download_name=f"Audit_Working_Paper_Pack_{eng.id}_{date.today().isoformat()}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@audit_vault_bp.route("/report/file", methods=["POST"])
@login_required
def report_file(engagement_id):
    """File the Audit Evidence Schedule under the engagement's Working Papers now (a new version when "freeze" is ticked)."""
    eng = _engagement(engagement_id)
    doc = report.file_schedule(eng, new_version=bool(request.form.get("freeze")), user_id=current_user.id)
    pk = pack.file_pack(eng, new_version=bool(request.form.get("freeze")), user_id=current_user.id)
    flash(f"Audit Evidence Schedule (version {doc.version}) and Working Paper Pack (version {pk.version}) filed under Working Papers. They are refreshed automatically as documents are read"
          + (" - this version is now frozen; the next refresh will file a newer one." if request.form.get("freeze") else "."), "success")
    return _back(eng, "report")


@audit_vault_bp.route("/wp/place", methods=["POST"])
@login_required
def wp_place_all(engagement_id):
    """Place every document in its working paper section again (sections chosen by hand are kept). Runs in the background."""
    eng = _engagement(engagement_id)
    _enqueue(current_app._get_current_object(), [("place", eng.id)])
    flash("Placing the documents in their working paper sections in the background; the report updates when that is done.", "info")
    return _back(eng, "report")


@audit_vault_bp.route("/evidence/<int:evidence_id>/section", methods=["POST"])
@login_required
def evidence_section(engagement_id, evidence_id):
    eng = _engagement(engagement_id)
    ev = _evidence(eng, evidence_id)
    code = (request.form.get("wp_code") or "").strip()
    if code and code not in dict(report.section_choices()) and code != report.UNALLOCATED:
        flash("That is not a section of the Filing Index.", "danger")
    else:
        report.set_section(ev, code)
        _DIRTY.add(eng.id)
        flash("Working paper section saved." if code else "The app will place this document itself.", "success")
        _refresh_reports()
    return redirect(url_for("audit_vault.evidence_detail", engagement_id=eng.id, evidence_id=ev.id))


@audit_vault_bp.route("/report/reading/<code>/draft", methods=["POST"])
@login_required
def reading_draft(engagement_id, code):
    """Ask Claude for a draft reading of one section's result (figures and passages only, client names masked). Replaces an earlier draft; an
    edited reading is kept unless "replace" is ticked."""
    eng = _engagement(engagement_id)
    res = audit_reading.draft(eng, code, overwrite_edited=bool(request.form.get("replace")))
    msgs = {"ok": ("Draft reading saved for " + code + ". Read it against the documents, edit it, and save.", "success"),
            "kept": ("You have already edited this reading, so it was kept. Tick \"replace my edits\" to draft again.", "info"),
            "not_configured": ("Claude is not set up on this server (ANTHROPIC_API_KEY).", "danger"),
            "no_masking": ("The masking step is not available, so nothing was sent.", "danger"),
            "no_section": ("That section has no documents.", "danger"),
            "error": ("Claude could not draft the reading: " + (res.get("text") or "unknown error"), "danger")}
    m, cat = msgs.get(res["status"], ("Nothing was drafted.", "info"))
    flash(m, cat)
    if res["status"] == "ok":
        _DIRTY.add(eng.id)
        _refresh_reports()
    return redirect(url_for("audit_vault.home", engagement_id=eng.id, tab="report") + "#reading-" + code)


@audit_vault_bp.route("/report/reading/draft-all", methods=["POST"])
@login_required
def reading_draft_all(engagement_id):
    """Draft the readings of every section that has none yet, one after another in the background."""
    eng = _engagement(engagement_id)
    if not audit_reading.status()["ready"]:
        flash("Claude is not set up on this server (ANTHROPIC_API_KEY).", "danger")
        return _back(eng, "report")
    have = audit_reading.readings_by_code(eng.id)
    codes = [s["code"] for s in report.collect(eng)["sections"] if s["code"] != report.UNALLOCATED and s["code"] not in have and any(d["status"] == "extracted" for d in s["docs"])]
    _enqueue(current_app._get_current_object(), [("reading", eng.id, c) for c in codes])
    flash(f"Drafting {len(codes)} reading(s) with Claude in the background; they appear on this tab and in the pack as each is done." if codes else "Every section already has a reading.", "info")
    return _back(eng, "report")


@audit_vault_bp.route("/report/reading/<code>/save", methods=["POST"])
@login_required
def reading_save(engagement_id, code):
    eng = _engagement(engagement_id)
    audit_reading.save_text(eng.id, code, request.form.get("text") or "", user_id=current_user.id)
    flash("Reading saved.", "success")
    _DIRTY.add(eng.id)
    _refresh_reports()
    return redirect(url_for("audit_vault.home", engagement_id=eng.id, tab="report") + "#reading-" + code)


# ------------------------------------------------------------------------------------------------------------------ the report writer
def _writer_ctx(eng):
    import json as _json
    plan = audit_report.plan(eng)
    parts = audit_report.parts_by_code(eng.id)
    a = parts.get("A")
    try:
        a_json = _json.loads(a.text) if a is not None and a.text else {}
    except Exception:
        a_json = {}
    return dict(plan=plan, parts=parts, cfg=audit_report.settings(eng), ai=audit_report.status(), a_json=a_json, flags=audit_report.wording_flags(eng),
                levels=audit_report.CONFIDENCE_LEVELS, schedule=report.current_doc(eng.id, audit_report.KIND))


@audit_vault_bp.route("/writer/settings", methods=["POST"])
@login_required
def writer_settings(engagement_id):
    eng = _engagement(engagement_id)
    audit_report.save_settings(eng, request.form, user_id=current_user.id)
    flash("Report details saved.", "success")
    return _back(eng, "writer")


@audit_vault_bp.route("/writer/<code>/draft", methods=["POST"])
@login_required
def writer_draft(engagement_id, code):
    """Draft one part: parts A, C, E and F with Claude (facts only, client names masked); B and G are built by the app."""
    eng = _engagement(engagement_id)
    res = audit_report.draft(eng, code, overwrite_edited=bool(request.form.get("replace")))
    msgs = {"ok": (f"Part {code} drafted. Read it against the documents, edit it and save.", "success"),
            "kept": ("You have edited this part, so it was kept. Tick \"replace my edits\" to draft it again.", "info"),
            "not_configured": ("Claude is not set up on this server (ANTHROPIC_API_KEY).", "danger"),
            "no_masking": ("The masking step is not available, so nothing was sent.", "danger"),
            "needs_parts": (res.get("text") or "Draft the earlier parts first.", "warning"),
            "no_part": ("There is no such part in this report.", "danger"),
            "error": ("Claude could not draft it: " + (res.get("text") or "unknown error"), "danger")}
    m, cat = msgs.get(res["status"], ("Nothing was drafted.", "info"))
    flash(m, cat)
    return redirect(url_for("audit_vault.home", engagement_id=eng.id, tab="writer") + "#part-" + code)


@audit_vault_bp.route("/writer/draft-all", methods=["POST"])
@login_required
def writer_draft_all(engagement_id):
    """Queue every part in the right order: B and G (built by the app), then C, then E, then A and F (which summarise C and E)."""
    eng = _engagement(engagement_id)
    if not audit_report.status()["ready"]:
        flash("Claude is not set up on this server (ANTHROPIC_API_KEY).", "danger")
        return _back(eng, "writer")
    have = audit_report.parts_by_code(eng.id)
    plan = audit_report.plan(eng)
    order = [e["code"] for e in plan if e["kind"] == "auto"] + [e["code"] for e in plan if e["kind"] == "term"] + [e["code"] for e in plan if e["kind"] == "issue"] \
        + [e["code"] for e in plan if e["kind"] in ("summary", "recs")]
    todo = [c for c in order if not (have.get(c) and (have[c].text or "").strip() and have[c].source in ("edited", "manual"))]
    _enqueue(current_app._get_current_object(), [("writepart", eng.id, c) for c in todo])
    flash(f"Writing {len(todo)} part(s) in the background; refresh this tab to see them appear. Parts you have edited are not touched.", "info")
    return _back(eng, "writer")


@audit_vault_bp.route("/writer/<code>/save", methods=["POST"])
@login_required
def writer_save(engagement_id, code):
    import json as _json
    eng = _engagement(engagement_id)
    if code == "A":
        cur = audit_report.get_part(eng.id, "A")
        try:
            j = _json.loads(cur.text) if cur is not None and cur.text else {"rows": []}
        except Exception:
            j = {"rows": []}
        j["introduction"] = (request.form.get("intro") or "").strip()
        for r in j.get("rows", []):
            r["opinion"] = (request.form.get("op_" + (r.get("code") or "")) or r.get("opinion") or "").strip()
            cf = request.form.get("conf_" + (r.get("code") or ""))
            if cf in audit_report.CONFIDENCE_LEVELS:
                r["confidence"] = cf
        audit_report.save_text(eng.id, "A", _json.dumps(j), user_id=current_user.id)
    else:
        audit_report.save_text(eng.id, code, request.form.get("text") or "", confidence=request.form.get("confidence"), user_id=current_user.id)
    flash(f"Part {code} saved.", "success")
    return redirect(url_for("audit_vault.home", engagement_id=eng.id, tab="writer") + "#part-" + code)


@audit_vault_bp.route("/writer/report.docx")
@login_required
def writer_download(engagement_id):
    eng = _engagement(engagement_id)
    buf = audit_report.build_docx(eng)
    return send_file(buf, as_attachment=True, download_name=f"Audit_Report_{eng.id}_{date.today().isoformat()}.docx",
                     mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document")


@audit_vault_bp.route("/writer/file", methods=["POST"])
@login_required
def writer_file(engagement_id):
    eng = _engagement(engagement_id)
    doc = audit_report.file_report(eng, new_version=bool(request.form.get("freeze")), user_id=current_user.id)
    flash(f"The report is filed under Working Papers (version {doc.version}).", "success")
    return _back(eng, "writer")
