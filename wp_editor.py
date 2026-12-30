"""Working Papers tab: generate a working paper from a template and work in it inside the app - no download, edit, upload loop.
Word papers open as a page you type into (wp_docx), Excel papers as an editable grid (wp_xlsx); both save into the same stored file as you
type. A paper that was uploaded (not generated here) is first copied to a new version, so what was uploaded is never changed."""
import os
import re
import shutil
import threading
import uuid
from contextlib import contextmanager
from datetime import date, datetime

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from extensions import db
from models import Document, DocumentTemplate, Engagement, TrialBalance, template_folder
from config import Config
import wp_docx
import wp_merge
import wp_xlsx

wpedit_bp = Blueprint("wpedit", __name__, url_prefix="/working-papers")

CATEGORY = "Working Papers"

_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


@contextmanager
def _locked(path):
    """One change to a paper's file at a time: a save that was still running when the page was closed, and the one the page sends as it
    closes, must not read the file at the same moment and overwrite each other."""
    with _LOCKS_GUARD:
        lk = _LOCKS.setdefault(path, threading.Lock())
    with lk:
        yield


def _engagements():
    import engagements as eng
    return eng


def _doc_or_404(doc_id):
    doc = Document.query.get_or_404(doc_id)
    _engagements()._ensure_engagement_access(doc.engagement)
    return doc


def _path(doc):
    return os.path.join(current_app.config["UPLOAD_FOLDER"], doc.stored_filename)


def _ext(doc):
    return doc.original_filename.rsplit(".", 1)[-1].lower() if "." in doc.original_filename else ""


def editable(doc):
    return _ext(doc) in ("docx", "xlsx") and os.path.exists(_path(doc))


def _fin_facts(engagement):
    """Revenue, profit, total assets and ratios for the paper's figure cells - from the trial balance as it stands, or {} if there is none."""
    try:
        import financials as fin
        tb = TrialBalance.query.filter_by(engagement_id=engagement.id).first()
        if not tb or not tb.lines:
            return {}
        st = fin.build_all_statements(tb.lines, tb.adjustments, reporting_framework=engagement.reporting_framework,
                                      cash_flow_method=engagement.cash_flow_method, whole_numbers=True)
        rows = {r["label"]: r for r in st["pl"]["rows"]}
        def cur(label, k="current"):
            r = rows.get(label)
            return r[k] if r else None
        out = {"revenue": cur("Revenue"), "revenue_prior": cur("Revenue", "prior"), "pbt": st["pl"]["profit_before_tax"]["current"],
               "total_assets": st["sfp"]["total_assets"]["current"], "profit_for_year": st["pl"]["profit_for_year"]["current"],
               "current_assets": st["sfp"]["ca_total"]["current"], "current_liabilities": st["sfp"]["cl_total"]["current"]}
        for sfx, k in (("", "current"), ("_prior", "prior")):
            rev = cur("Revenue", k)
            gp = cur("Gross profit", k)
            profit = st["pl"]["profit_for_year"][k]
            ca, cl = st["sfp"]["ca_total"][k], st["sfp"]["cl_total"][k]
            out["gross_margin" + sfx] = (gp / rev * 100) if rev and gp is not None else None
            out["net_margin" + sfx] = (profit / rev * 100) if rev else None
            out["current_ratio" + sfx] = (ca / cl) if cl else None
        return out
    except Exception:
        db.session.rollback()
        return {}


def engagement_facts(engagement):
    client = engagement.client
    return {
        "client": client.name if client else "", "address": (client.address or "") if client else "", "tin": (client.tin_number or "") if client else "",
        "industry": (client.industry or "") if client else "", "period_end": wp_docx.format_date(engagement.period_end),
        "today": wp_docx.format_date(date.today()), "user": current_user.name, "file_ref": engagement.title,
        "tax_year": str(engagement.period_end.year) if engagement.period_end else "", "fin": _fin_facts(engagement),
    }


def merge_context(engagement):
    """Everything a template's {{merge fields}} can ask for (see wp_merge.FIELDS), as {field: raw value}; a field with nothing to say is left out."""
    import wp_merge
    from models import ClientKeyPerson
    client = engagement.client
    facts = engagement_facts(engagement)
    fin_facts = facts.get("fin") or {}
    people = []
    try:
        people = [(p.full_name, r) for p in ClientKeyPerson.query.filter_by(client_id=engagement.client_id, status="Confirmed").order_by(ClientKeyPerson.id).all() for r in p.roles]
    except Exception:
        db.session.rollback()
    bankers = [b.strip() for b in ((getattr(client, "bankers", None) or "").replace(";", "\n").splitlines()) if b.strip()] if client else []
    jurisdiction = activities = ""
    try:
        import financials as fin
        jurisdiction = fin.jurisdiction_text(client) if client else ""
        activities = fin.principal_activities_text(client) if client else ""
    except Exception:
        pass
    try:
        import brand_docs
        paab = getattr(brand_docs, "FIRM_PAAB_NO", "")
    except Exception:
        paab = ""
    pe = engagement.period_end
    prior = None
    if pe:
        try:
            prior = pe.replace(year=pe.year - 1)
        except ValueError:
            prior = pe.replace(year=pe.year - 1, day=28)
    framework = engagement.reporting_framework or ""
    try:
        from models import REPORTING_FRAMEWORK_LABELS
        framework = REPORTING_FRAMEWORK_LABELS.get(framework, framework)
    except Exception:
        pass
    objective = scope = limitations = ""
    try:
        from engagement_brief import get_brief
        b = get_brief(engagement.id)
        one_line = lambda t: " ".join((t or "").split())
        objective, scope, limitations = (one_line(b.objective), one_line(b.scope), one_line(b.limitations)) if b else ("", "", "")
    except Exception:
        db.session.rollback()
    values = {
        "audit_objective": objective, "audit_scope": scope, "audit_limitations": limitations,
        "client_name": client.name if client else "", "client_address": getattr(client, "address", ""), "client_email": getattr(client, "email", ""),
        "client_phone": getattr(client, "phone", ""), "client_contact": getattr(client, "contact_person", ""), "client_tin": getattr(client, "tin_number", ""),
        "client_vat": getattr(client, "vat_number", ""), "client_company_number": getattr(client, "company_number", ""),
        "client_industry": getattr(client, "industry", ""), "client_jurisdiction": jurisdiction, "client_activities": activities,
        "client_bankers": "; ".join(bankers), "client_currency": getattr(client, "reporting_currency", ""),
        "directors": ", ".join(n for n, r in people if r == "Director"), "company_secretary": ", ".join(n for n, r in people if r == "Company Secretary"),
        "engagement_title": engagement.title, "engagement_type": engagement.type, "engagement_status": engagement.status,
        "period_start": engagement.period_start, "period_end": pe, "prior_period_end": prior, "financial_year": str(pe.year) if pe else "",
        "start_date": engagement.start_date, "deadline": engagement.deadline, "reporting_framework": framework,
        "partner_name": engagement.partner.name if getattr(engagement, "partner", None) else "",
        "manager_name": engagement.manager.name if getattr(engagement, "manager", None) else "",
        "prepared_by": current_user.name, "today": date.today(),
        "firm_name": "Neverlank Chartered Accountants", "firm_address": "2nd Floor, Michael House, 62 Nelson Mandela Avenue, Harare, Zimbabwe",
        "firm_paab_no": paab,
        "revenue": fin_facts.get("revenue"), "revenue_prior": fin_facts.get("revenue_prior"), "profit_before_tax": fin_facts.get("pbt"),
        "profit_for_year": fin_facts.get("profit_for_year"), "total_assets": fin_facts.get("total_assets"),
        "current_assets": fin_facts.get("current_assets"), "current_liabilities": fin_facts.get("current_liabilities"),
        "gross_margin": fin_facts.get("gross_margin"), "gross_margin_prior": fin_facts.get("gross_margin_prior"),
        "net_margin": fin_facts.get("net_margin"), "net_margin_prior": fin_facts.get("net_margin_prior"),
        "current_ratio": fin_facts.get("current_ratio"), "current_ratio_prior": fin_facts.get("current_ratio_prior"),
    }
    try:   # the Audit Engine's figures (materiality, counts) and the repeating tables (risks, procedures, flags, trial balance, people)
        import wp_engine
        values.update(wp_engine.engine_fields(engagement))
        ctx = wp_merge.build_context(values)
        ctx.update(wp_engine.collections_for(engagement))
        return ctx
    except Exception:
        db.session.rollback()
        return wp_merge.build_context(values)


# ------------------------------------------------------------------ generate
@wpedit_bp.route("/engagements/<int:engagement_id>/generate/<int:template_id>", methods=["POST"])
@login_required
def generate(engagement_id, template_id):
    engagement = Engagement.query.get_or_404(engagement_id)
    eng = _engagements()
    eng._ensure_engagement_access(engagement)
    tpl = DocumentTemplate.query.get_or_404(template_id)
    src = os.path.join(Config.DOCUMENT_TEMPLATES_DATA_DIR, template_folder(tpl.type), tpl.filename)
    if not os.path.exists(src):
        flash("That template's file is missing from the library.", "danger")
        return redirect(url_for("engagements.view_engagement", engagement_id=engagement_id, tab="documents"))
    ext = tpl.filename.rsplit(".", 1)[-1].lower()
    client_name = engagement.client.name if engagement.client else "Client"
    name = re.sub(r'[\\/:*?"<>|\r\n]+', "", f"{tpl.ref_code} {tpl.title} - {client_name}").strip()[:150] + f".{ext}"
    stored = f"eng{engagement.id}_wp_{uuid.uuid4().hex[:10]}_{secure_filename(name) or 'paper.' + ext}"
    dest = os.path.join(current_app.config["UPLOAD_FOLDER"], stored)
    shutil.copyfile(src, dest)
    facts = engagement_facts(engagement)
    filled = 0
    merge_note = ""
    try:   # the template's own {{merge fields}} first; a failure here never stops the paper being made
        report = wp_merge.merge_file(dest, merge_context(engagement))
        filled += report.filled
        merge_note = report.summary()
    except Exception:
        current_app.logger.exception("working paper merge failed")
    try:
        if ext == "docx":
            from docx import Document as DocxDocument
            d = DocxDocument(dest)
            filled += wp_docx.prefill(d, facts)
            wp_docx.save_atomic(d, dest)
        else:
            filled += wp_xlsx.prefill(dest, facts)
    except Exception:
        current_app.logger.exception("working paper prefill failed")
    version = Document.query.filter_by(engagement_id=engagement.id, original_filename=name, category=CATEGORY).count() + 1
    doc = Document(engagement_id=engagement.id, original_filename=name, stored_filename=stored, category=CATEGORY, reference=tpl.ref_code,
                   version=version, uploaded_by_id=current_user.id, uploaded_at=datetime.utcnow(), is_generated=True,
                   workpaper_kind=f"template_{tpl.id}", is_current_version=True, in_app=True, notes=f"Generated from template {tpl.ref_code}")
    db.session.add(doc)
    db.session.commit()
    flash(f"{tpl.ref_code} generated for {client_name}" + (f" - {filled} field(s) filled in from the engagement." if filled else "."), "success")
    if merge_note and (report.empty or report.unknown):
        flash("Merge fields: " + merge_note + ". These were left as they are in the paper.", "info")
    return redirect(url_for("wpedit.edit", doc_id=doc.id))


@wpedit_bp.route("/merge-fields")
@login_required
def merge_fields():
    """The list of {{merge fields}} a Word/Excel template can use, with the starter templates."""
    groups = {}
    for name, group, what in wp_merge.FIELDS:
        groups.setdefault(group, []).append((name, what))
    return render_template("wp_editor/merge_fields.html", groups=groups, collections=wp_merge.COLLECTIONS)


@wpedit_bp.route("/merge-fields/starter/<kind>")
@login_required
def merge_starter(kind):
    from flask import send_file
    if kind not in ("docx", "xlsx"):
        abort(404)
    buf = wp_merge.starter_docx() if kind == "docx" else wp_merge.starter_xlsx()
    return send_file(buf, as_attachment=True, download_name=f"Neverlank_working_paper_starter.{kind}")


@wpedit_bp.route("/<int:doc_id>/rebuild-from-template", methods=["POST"])
@login_required
def rebuild_from_template(doc_id):
    """Start a fresh paper from the CURRENT version of the template this paper was generated from (after the firm replaced the template).
    The old paper is left exactly as it is; the new one is a separate paper, refilled from the engagement. Typed-in changes are not carried over."""
    doc = _doc_or_404(doc_id)
    back = url_for("engagements.view_engagement", engagement_id=doc.engagement_id, tab="documents")
    kind = doc.workpaper_kind or ""
    if not (doc.is_generated and kind.startswith("template_")):
        flash("Only a paper generated from a template can be rebuilt from it.", "info")
        return redirect(back)
    if doc.is_partner_signed:
        flash("This paper is signed off by the partner; remove the sign-off first, or generate a new one from Document Templates.", "warning")
        return redirect(back)
    tpl = None
    try:
        tpl = DocumentTemplate.query.get(int(kind.split("_", 1)[1]))
    except (ValueError, IndexError):
        pass
    if tpl is None and doc.reference:
        tpl = DocumentTemplate.query.filter_by(ref_code=doc.reference, type=doc.engagement.type).first()
    if tpl is None:
        flash("The template this paper came from is no longer in the library.", "danger")
        return redirect(back)
    return generate(doc.engagement_id, tpl.id)


# ------------------------------------------------------------------ open / edit
@wpedit_bp.route("/<int:doc_id>/open")
@login_required
def open_doc(doc_id):
    """'Open in app': a paper made here opens as it is; an uploaded file is first copied to a new version (the upload stays untouched)."""
    doc = _doc_or_404(doc_id)
    if not editable(doc):
        flash("Only Word (.docx) and Excel (.xlsx) files can be opened in the app.", "info")
        return redirect(url_for("engagements.view_engagement", engagement_id=doc.engagement_id, tab="documents"))
    if not doc.in_app and doc.is_generated:
        # A paper the app itself generated (Financial Statements, checklists, letters) is opened where it is filed - no second copy.
        doc.in_app = True
        db.session.commit()
    elif not doc.in_app:
        stored = f"eng{doc.engagement_id}_wp_{uuid.uuid4().hex[:10]}_{secure_filename(doc.original_filename)}"
        shutil.copyfile(_path(doc), os.path.join(current_app.config["UPLOAD_FOLDER"], stored))
        version = Document.query.filter_by(engagement_id=doc.engagement_id, original_filename=doc.original_filename, category=doc.category).count() + 1
        new = Document(engagement_id=doc.engagement_id, original_filename=doc.original_filename, stored_filename=stored, category=doc.category,
                       reference=doc.reference, version=version, uploaded_by_id=current_user.id, uploaded_at=datetime.utcnow(),
                       filing_index_id=doc.filing_index_id, substantive_area_id=doc.substantive_area_id, in_app=True,
                       notes=f"Edited in the app from v{doc.version}")
        db.session.add(new)
        db.session.commit()
        flash(f"Opened as a new version (v{new.version}); v{doc.version} is kept unchanged.", "info")
        doc = new
    return redirect(url_for("wpedit.edit", doc_id=doc.id))


@wpedit_bp.route("/<int:doc_id>/edit")
@login_required
def edit(doc_id):
    doc = _doc_or_404(doc_id)
    if not editable(doc):
        abort(404)
    if not doc.in_app:
        return redirect(url_for("wpedit.open_doc", doc_id=doc.id))
    locked = doc.is_partner_signed
    common = dict(doc=doc, engagement=doc.engagement, locked=locked,
                  back=url_for("engagements.view_engagement", engagement_id=doc.engagement_id, tab="documents"))
    if _ext(doc) == "docx":
        from docx import Document as DocxDocument
        d = DocxDocument(_path(doc))
        body, width = wp_docx.render_page(d)
        return render_template("wp_editor/docx.html", body=body, page_width=width, metrics=wp_docx.page_metrics(d),
                               has_pagenum=wp_docx.has_page_numbers(d), **common)
    model = wp_xlsx.sheet_model(_path(doc))
    return render_template("wp_editor/xlsx.html", model=model, **common)


def _check_writable(doc):
    if not doc.in_app or not editable(doc):
        return jsonify(ok=False, error="This file is not open for editing."), 400
    if doc.is_partner_signed:
        return jsonify(ok=False, error="This working paper is signed off by the partner - remove the partner sign-off before changing it."), 409
    return None


@wpedit_bp.route("/<int:doc_id>/save", methods=["POST"])
@login_required
def save(doc_id):
    doc = _doc_or_404(doc_id)
    bad = _check_writable(doc)
    if bad:
        return bad
    data = request.get_json(silent=True) or {}
    try:
        with _locked(_path(doc)):
            if _ext(doc) == "docx":
                from docx import Document as DocxDocument
                d = DocxDocument(_path(doc))
                n = wp_docx.apply_changes(d, data.get("changes"))
                if n:
                    wp_docx.save_atomic(d, _path(doc))
            else:
                n = wp_xlsx.apply_changes(_path(doc), data.get("changes"))
    except Exception:
        current_app.logger.exception("working paper save failed")
        return jsonify(ok=False, error="Could not save that change."), 500
    if n:
        doc.uploaded_at = datetime.utcnow()
        # a paper that was reviewed / signed needs reviewing again once it has changed
        doc.reviewed_by_id = None
        doc.reviewed_at = None
        db.session.commit()
    return jsonify(ok=True, changed=n, saved_at=datetime.now().strftime("%H:%M:%S"))


@wpedit_bp.route("/<int:doc_id>/op", methods=["POST"])
@login_required
def op(doc_id):
    doc = _doc_or_404(doc_id)
    bad = _check_writable(doc)
    if bad:
        return bad
    if _ext(doc) != "docx":
        return jsonify(ok=False, error="Not available for Excel files."), 400
    data = request.get_json(silent=True) or {}
    from docx import Document as DocxDocument
    with _locked(_path(doc)):
        d = DocxDocument(_path(doc))
        ok, msg = wp_docx.structural(d, data.get("op"), data.get("path"))
        if ok:
            wp_docx.save_atomic(d, _path(doc))
    if ok:
        doc.uploaded_at = datetime.utcnow()
        doc.reviewed_by_id = None
        doc.reviewed_at = None
        db.session.commit()
    return jsonify(ok=ok, message=msg)


def _changed(doc):
    doc.uploaded_at = datetime.utcnow()
    doc.reviewed_by_id = None
    doc.reviewed_at = None
    db.session.commit()


def _docx_request(doc_id):
    """(doc, data, error response) for the paragraph routes below."""
    doc = _doc_or_404(doc_id)
    bad = _check_writable(doc)
    if bad:
        return doc, None, bad
    if _ext(doc) != "docx":
        return doc, None, (jsonify(ok=False, message="Not available for Excel files."), 400)
    return doc, request.get_json(silent=True) or {}, None


@wpedit_bp.route("/<int:doc_id>/format", methods=["POST"])
@login_required
def fmt(doc_id):
    """Paragraph formatting from the toolbar: style (Normal / Heading 1-3 / Title), alignment, bullets, numbering, indent, line spacing,
    page break, clear formatting. Returns the redrawn paragraphs, or reload=true when other paragraphs (list numbers) are affected."""
    doc, data, bad = _docx_request(doc_id)
    if bad:
        return bad
    from docx import Document as DocxDocument
    paths = [str(x) for x in (data.get("paths") or [])][:300]
    with _locked(_path(doc)):
        d = DocxDocument(_path(doc))
        ok, msg, reload = wp_docx.format_paragraphs(d, paths, data.get("action"), data.get("value"))
        if not ok:
            return jsonify(ok=False, message=msg)
        paras = [] if reload else wp_docx.render_paragraphs(d, paths)
        wp_docx.save_atomic(d, _path(doc))
    _changed(doc)
    return jsonify(ok=True, reload=reload, paras=paras)


@wpedit_bp.route("/<int:doc_id>/split", methods=["POST"])
@login_required
def split(doc_id):
    """Enter: split the paragraph at the caret. The page sends the formatted text before and after the caret."""
    doc, data, bad = _docx_request(doc_id)
    if bad:
        return bad
    from docx import Document as DocxDocument
    path = str(data.get("path") or "")
    with _locked(_path(doc)):
        d = DocxDocument(_path(doc))
        ok, msg, info = wp_docx.split_paragraph(d, path, data.get("before"), data.get("after"))
        if not ok:
            return jsonify(ok=False, message=msg)
        reload = bool(info.get("numbered"))
        paras = [] if reload else wp_docx.render_paragraphs(d, [path, info["path"]])
        wp_docx.save_atomic(d, _path(doc))
    _changed(doc)
    return jsonify(ok=True, reload=reload, new_path=info["path"], paras=paras)


@wpedit_bp.route("/<int:doc_id>/merge", methods=["POST"])
@login_required
def merge(doc_id):
    """Backspace at the start of a paragraph: join it to the one above (the page reloads, caret at the join)."""
    doc, data, bad = _docx_request(doc_id)
    if bad:
        return bad
    from docx import Document as DocxDocument
    with _locked(_path(doc)):
        d = DocxDocument(_path(doc))
        ok, msg, info = wp_docx.merge_paragraph(d, str(data.get("path") or ""))
        if not ok:
            return jsonify(ok=False, message=msg)
        wp_docx.save_atomic(d, _path(doc))
    _changed(doc)
    return jsonify(ok=True, path=info["path"], offset=info["offset"])


@wpedit_bp.route("/<int:doc_id>/toc", methods=["POST"])
@login_required
def toc(doc_id):
    """Table of contents: insert / rebuild it from the Heading 1-3 paragraphs (the page view sends the page number of each heading), or remove it."""
    doc, data, bad = _docx_request(doc_id)
    if bad:
        return bad
    from docx import Document as DocxDocument
    action = data.get("action")
    pages = {}
    for k, v in (data.get("pages") or {}).items():
        try:
            pages[str(k)] = max(1, min(int(v), 9999))
        except (TypeError, ValueError):
            pass
    with _locked(_path(doc)):
        d = DocxDocument(_path(doc))
        if action == "remove":
            ok, msg = wp_docx.remove_toc(d)
        else:
            try:
                levels = int(data.get("levels") or 3)
            except (TypeError, ValueError):
                levels = 3
            ok, msg = wp_docx.build_toc(d, pages, levels, data.get("at"))
        if ok:
            wp_docx.save_atomic(d, _path(doc))
    if ok:
        _changed(doc)
    return jsonify(ok=ok, message=msg)


@wpedit_bp.route("/<int:doc_id>/pagenum", methods=["POST"])
@login_required
def pagenum(doc_id):
    """Page numbers in the header / footer (real Word fields), or removed again."""
    doc, data, bad = _docx_request(doc_id)
    if bad:
        return bad
    from docx import Document as DocxDocument
    with _locked(_path(doc)):
        d = DocxDocument(_path(doc))
        if data.get("action") == "remove":
            ok, msg = wp_docx.remove_page_numbers(d)
        else:
            fmt = "page_of" if data.get("fmt") == "page_of" else "page"
            ok, msg = wp_docx.set_page_numbers(d, str(data.get("pos") or "footer_center"), fmt)
        if ok:
            wp_docx.save_atomic(d, _path(doc))
    if ok:
        _changed(doc)
    return jsonify(ok=ok, message=msg)


import wp_assist  # noqa: E402,F401  (the Claude side panel: routes /<doc_id>/assist)
