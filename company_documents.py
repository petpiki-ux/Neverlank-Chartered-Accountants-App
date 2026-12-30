"""Company Documents & Key People - lives on the Client (see models.
CompanyDocument, models.ClientKeyPerson), not on any one engagement, so
it's filled in once per client and reused by every engagement that client
ever has. Upload a company registration document (certificate of
incorporation, CR6, share register, etc); its text is extracted the same
way as a Regulatory Notice (sanctions_data.extract_pdf_text), and then the
Claude API is asked to pick out every Director/Shareholder/Beneficial
Owner/Company Secretary named in it (entity_extraction.py) - reading
scanned/photographed pages as images when there's no text layer to work
from. Every person found this way starts as "Suggested": a real person
still needs to review, correct if needed, and confirm each one (or add one
manually) before it's treated as settled - see models.ClientKeyPerson and
the conservative philosophy explained there and in entity_extraction.py.

Confirmed people can be pulled straight into an engagement's Sanctions &
Adverse Notice Screening list with one click (see acceptance.py's
add_key_person_to_screening) instead of being retyped in for every
engagement.

Certain document types (certificate of incorporation, CR6, share register,
etc - see models.COMPANY_DOCUMENT_TYPE_TO_FILING_CODE) are also exactly the
"continuing relevance" documents the Permanent File exists for, so
uploading one here automatically files a copy there too (see
permanent_file.file_upload_to_permanent_file) - a preparer never has to
upload the same document twice, once here and once to the Permanent File.
"""
import os
import uuid
from datetime import datetime

from flask import (
    Blueprint, redirect, url_for, request, flash, current_app, abort,
)
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename

from extensions import db
from models import (
    Client, CompanyDocument, ClientKeyPerson, EntityPublicResearch, PermanentFileDocument,
    COMPANY_DOCUMENT_TYPES, COMPANY_DOCUMENT_TYPE_TO_FILING_CODE, COMPANY_DOCUMENT_TYPES_NOT_READ_FOR_PEOPLE, COMPANY_DOCUMENT_NOT_READ_NOTES, PERSON_ROLES, PERSON_STATUSES, PUBLIC_RESEARCH_SCOPES,
    user_has_permission,
)
from config import Config
from client_scope import guard_blueprint
import sanctions_data
import entity_extraction
import entity_research
from permanent_file import file_upload_to_permanent_file

company_documents_bp = Blueprint("company_documents", __name__, url_prefix="/clients")

guard_blueprint(company_documents_bp, {
    "doc_id": lambda v: getattr(CompanyDocument.query.get(v), "client_id", None),
    "person_id": lambda v: getattr(ClientKeyPerson.query.get(v), "client_id", None),
})

ALLOWED_COMPANY_DOC_EXTENSIONS = {"pdf", "png", "jpg", "jpeg"}
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg"}


def editor_required(f):
    """Uploading/deleting company documents and confirming/editing/deleting
    the people found in them is gated by the configurable "Manage Company
    Documents" permission (Team > Permissions) - unrestricted by default,
    same granularity as the rest of Client Acceptance's own actions (see
    acceptance.py), since this is ordinary client-file-setup work rather
    than a firm-wide governed library like Document Templates/Policies."""
    from functools import wraps

    @wraps(f)
    def wrapped(*args, **kwargs):
        if not user_has_permission(current_user, "manage_company_documents"):
            abort(403)
        return f(*args, **kwargs)
    return wrapped


def _documents_dir():
    directory = Config.COMPANY_DOCUMENTS_DATA_DIR
    os.makedirs(directory, exist_ok=True)
    return directory


def _norm_name(name):
    return " ".join((name or "").split()).casefold()


ROLE_JOINER = "+"


def _canonical_roles(roles):
    """Known roles only, once each, in the standard order (Director first ... Company Secretary, Other last)."""
    chosen = {r for r in roles if r in PERSON_ROLES}
    return [r for r in PERSON_ROLES if r in chosen]


def _set_roles(person, roles):
    roles = _canonical_roles(roles) or ["Other"]
    if len(roles) > 1 and "Other" in roles:
        roles.remove("Other")
    person.role, person.also_roles = roles[0], (",".join(roles[1:]) or None)


def _parse_role_choice(raw):
    """The Role dropdown's value ('Director' or 'Director + Company Secretary') -> (main role, also_roles text or None)."""
    roles = _canonical_roles(x.strip() for x in (raw or "").split(ROLE_JOINER))
    if not roles:
        return "Other", None
    return roles[0], (",".join(roles[1:]) or None)


def _merge_role_into(person, role, also=None):
    """Give an existing person another role instead of adding them a second time. Returns True if anything changed."""
    wanted = [role] + [r for r in (also or "").split(",") if r]
    have = person.roles   # includes Shareholder when they hold shares
    if not any(r in PERSON_ROLES and r != "Other" and r not in have for r in wanted):
        return False
    _set_roles(person, person.explicit_roles + wanted)
    return True


def _new_people_only(client_id, people):
    """People read from a document, minus anyone already on this client's list (matched by name, any role), so a document
    read again, or a second document, never adds the same person twice. When the document gives an already-listed person
    a role they don't hold yet (e.g. a Company Secretary who is also named as a Director), that role is added to them.
    Returns (people to add, how many were already on file, names that gained a role)."""
    existing = {_norm_name(k.full_name): k for k in ClientKeyPerson.query.filter_by(client_id=client_id).all()}
    fresh, seen, matched, gained = [], set(), 0, []
    for p in people:
        key = _norm_name(p["full_name"])
        if key in existing:
            matched += 1
            if _merge_role_into(existing[key], p["role"], p.get("also_roles")):
                gained.append(f"{existing[key].full_name} ({existing[key].roles_label})")
            continue
        if key in seen:
            continue
        seen.add(key)
        fresh.append(p)
    return fresh, matched, gained


def _suggested_person(client_id, doc_id, p):
    return ClientKeyPerson(
        client_id=client_id, full_name=p["full_name"], role=p["role"], also_roles=p.get("also_roles") or None,
        number_of_shares=p.get("number_of_shares") or None, shareholding_percentage=p.get("shareholding_percentage") or None,
        id_number=p.get("id_number") or None, nationality=p.get("nationality") or None, address=p.get("address") or None,
        details=p["details"] or None, status="Suggested", source_document_id=doc_id,
    )


def _allowed_company_doc_file(filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return ext in ALLOWED_COMPANY_DOC_EXTENSIONS


@company_documents_bp.route("/<int:client_id>/company-documents/upload", methods=["POST"])
@login_required
@editor_required
def upload_document(client_id):
    client = Client.query.get_or_404(client_id)
    document_type = request.form.get("document_type", "").strip()
    title = request.form.get("title", "").strip()
    if document_type not in COMPANY_DOCUMENT_TYPES:
        flash("Please choose a document type.", "danger")
        return redirect(url_for("clients.view_client", client_id=client_id))
    file = request.files.get("file")
    if not file or file.filename == "":
        flash("Please choose a file to upload.", "danger")
        return redirect(url_for("clients.view_client", client_id=client_id))
    if not _allowed_company_doc_file(file.filename):
        flash("Only PDF, JPG and PNG files are accepted for company documents.", "danger")
        return redirect(url_for("clients.view_client", client_id=client_id))

    original_name = secure_filename(file.filename)
    ext = original_name.rsplit(".", 1)[-1].lower() if "." in original_name else ""
    is_image = ext in IMAGE_EXTENSIONS

    doc = CompanyDocument(
        client_id=client_id,
        document_type=document_type,
        title=title or document_type,
        original_filename="pending",
        stored_filename="pending",
        notes=request.form.get("notes", "").strip(),
        uploaded_by_id=current_user.id,
    )
    db.session.add(doc)
    db.session.flush()  # assign doc.id without committing yet

    stored_name = f"doc{doc.id}_{uuid.uuid4().hex[:8]}_{original_name}"
    filepath = os.path.join(_documents_dir(), stored_name)
    file.save(filepath)
    doc.original_filename = original_name
    doc.stored_filename = stored_name

    if is_image:
        doc.extraction_status = None  # not applicable - no PDF text layer to try
    else:
        text, extraction_status, page_count = sanctions_data.extract_pdf_text(filepath)
        doc.extracted_text = text
        doc.extraction_status = extraction_status
        doc.page_count = page_count

    db.session.commit()  # save the upload itself before attempting the AI call, so a slow/failed AI step never loses the file

    # The Company Secretary typed on the upload form is recorded straight away as a confirmed key person (the preparer is vouching for it),
    # linked to this document - whatever the document type, including the ones that are not read for people. It feeds the Client Details page
    # of the Financial Statements. The same name already on the client's list is not added twice.
    secretary_note = ""
    secretary = " ".join(request.form.get("company_secretary", "").split())[:200]
    if secretary:
        same = [p for p in ClientKeyPerson.query.filter_by(client_id=client_id).all() if _norm_name(p.full_name) == _norm_name(secretary)]
        if same:
            for p in same:
                if _merge_role_into(p, "Company Secretary"):
                    secretary_note = f" {p.full_name} is already on file as {p.role}, so is now also recorded as Company Secretary."
                else:
                    secretary_note = f" {secretary} is already recorded as Company Secretary."
                if p.status != "Confirmed":
                    p.status, p.confirmed_by_id, p.confirmed_at = "Confirmed", current_user.id, datetime.utcnow()
        else:
            db.session.add(ClientKeyPerson(client_id=client_id, full_name=secretary, role="Company Secretary", status="Confirmed",
                                           details=request.form.get("secretary_details", "").strip() or None, source_document_id=doc.id,
                                           created_by_id=current_user.id, confirmed_by_id=current_user.id, confirmed_at=datetime.utcnow()))
            secretary_note = f" {secretary} recorded as Company Secretary."
        db.session.commit()

    # Auto-file a copy to the Permanent File for document types that belong
    # there (see models.COMPANY_DOCUMENT_TYPE_TO_FILING_CODE and this
    # module's docstring) - best-effort: a Permanent File filing hiccup
    # (e.g. disk full, or the P-code not seeded yet) never costs the
    # preparer the Company Document upload itself, which has already
    # succeeded above.
    filing_code = COMPANY_DOCUMENT_TYPE_TO_FILING_CODE.get(document_type)
    permanent_file_note = None
    if filing_code:
        try:
            filed = file_upload_to_permanent_file(
                client_id, filepath, original_name, filing_code,
                notes=f"Auto-filed from Company Documents: {doc.title}",
                uploaded_by_id=current_user.id, source_company_document_id=doc.id,
            )
            if filed:
                permanent_file_note = f" Also filed to the Permanent File as {filed.reference_code}."
        except OSError:
            pass

    if document_type in COMPANY_DOCUMENT_TYPES_NOT_READ_FOR_PEOPLE:
        # a share transfer form names the person leaving as well as the person arriving - not read for people (see models)
        doc.ai_status = "skipped"
        doc.ai_error = None
        doc.ai_processed_at = datetime.utcnow()
        db.session.commit()
        why = COMPANY_DOCUMENT_NOT_READ_NOTES.get(document_type, ("", "it names people whose roles need a person's judgement"))[1]
        flash(f"'{doc.title}' uploaded.{permanent_file_note or ''}{secretary_note} It is not read for people, because {why}: "
              "update the directors and shareholders below by hand if it changes who they are.", "success")
        return redirect(url_for("clients.view_client", client_id=client_id))

    people, ai_status, ai_error = entity_extraction.extract_people_from_document(
        filepath, is_image, doc.extracted_text, doc.extraction_status,
    )
    doc.ai_status = ai_status
    doc.ai_error = ai_error
    doc.ai_processed_at = datetime.utcnow()
    people, already, gained = _new_people_only(client_id, people)
    if gained:
        secretary_note += " Roles added to people already on file: " + "; ".join(gained) + "."
    for p in people:
        db.session.add(_suggested_person(client_id, doc.id, p))
    db.session.commit()

    if ai_status == "done":
        if people:
            flash(f"'{doc.title}' uploaded - {len(people)} person(s) suggested below for review under Directors & Shareholders.{permanent_file_note or ''}{secretary_note}", "success")
        else:
            flash(f"'{doc.title}' uploaded - no directors/shareholders/etc were found in it.{permanent_file_note or ''}{secretary_note}", "info")
    elif ai_status == "not_configured":
        flash(f"'{doc.title}' uploaded, but automatic extraction isn't set up yet ({ai_error}) - add people manually below, or reprocess this document once it's configured.{permanent_file_note or ''}{secretary_note}", "warning")
    else:
        flash(f"'{doc.title}' uploaded, but automatic extraction failed ({ai_error}) - add people manually below, or use \"Reprocess\" to try again.{permanent_file_note or ''}{secretary_note}", "warning")
    return redirect(url_for("clients.view_client", client_id=client_id))


@company_documents_bp.route("/company-documents/<int:doc_id>/reprocess", methods=["POST"])
@login_required
@editor_required
def reprocess_document(doc_id):
    """Re-run AI extraction against an already-uploaded document, without
    re-uploading the file - for when the API key wasn't configured yet at
    upload time, or the previous attempt failed transiently."""
    doc = CompanyDocument.query.get_or_404(doc_id)
    filepath = os.path.join(_documents_dir(), doc.stored_filename or "")
    if not os.path.exists(filepath):
        flash("The original file can no longer be found on disk - re-upload the document.", "danger")
        return redirect(url_for("clients.view_client", client_id=doc.client_id))

    if doc.document_type in COMPANY_DOCUMENT_TYPES_NOT_READ_FOR_PEOPLE:
        flash(f"A {doc.document_type.split(' - ')[0]} form is not read for people: update the directors and shareholders by hand.", "info")
        return redirect(url_for("clients.view_client", client_id=doc.client_id))
    is_image = doc.file_ext in IMAGE_EXTENSIONS
    people, ai_status, ai_error = entity_extraction.extract_people_from_document(
        filepath, is_image, doc.extracted_text, doc.extraction_status,
    )
    doc.ai_status = ai_status
    doc.ai_error = ai_error
    doc.ai_processed_at = datetime.utcnow()
    people, skipped, gained = _new_people_only(doc.client_id, people)
    for p in people:
        db.session.add(_suggested_person(doc.client_id, doc.id, p))
    db.session.commit()
    if ai_status == "done":
        flash(f"Reprocessed - {len(people)} person(s) newly suggested (corporate shareholders included)."
              + (f" {skipped} already on file by name, so not added again." if skipped else "")
              + (" Roles added to people already on file: " + "; ".join(gained) + "." if gained else ""), "success")
    else:
        flash(f"Reprocessing failed: {ai_error}", "danger")
    return redirect(url_for("clients.view_client", client_id=doc.client_id))


@company_documents_bp.route("/company-documents/<int:doc_id>/download")
@login_required
def download_document(doc_id):
    from flask import send_from_directory
    doc = CompanyDocument.query.get_or_404(doc_id)
    directory = _documents_dir()
    if not os.path.exists(os.path.join(directory, doc.stored_filename or "")):
        abort(404)
    return send_from_directory(directory, doc.stored_filename, as_attachment=True)


@company_documents_bp.route("/company-documents/<int:doc_id>/delete", methods=["POST"])
@login_required
@editor_required
def delete_document(doc_id):
    doc = CompanyDocument.query.get_or_404(doc_id)
    client_id = doc.client_id
    path = os.path.join(_documents_dir(), doc.stored_filename or "")
    if os.path.exists(path):
        os.remove(path)
    # Detach (not delete) any people suggested from this document - they
    # still describe the client even once the source file is gone,
    # especially any that have since been reviewed and confirmed.
    ClientKeyPerson.query.filter_by(source_document_id=doc.id).update({"source_document_id": None})
    # Same treatment for an auto-filed Permanent File copy (see
    # permanent_file.file_upload_to_permanent_file) - it's an independent
    # copy with its own P-reference, so it stays in the Permanent File even
    # once the Company Document it was filed from is gone; only the "filed
    # from" link is cleared.
    PermanentFileDocument.query.filter_by(source_company_document_id=doc.id).update({"source_company_document_id": None})
    title = doc.title
    db.session.delete(doc)
    db.session.commit()
    flash(f"'{title}' deleted.", "info")
    return redirect(url_for("clients.view_client", client_id=client_id))


# ---------- Directors & Shareholders (ClientKeyPerson) ----------

@company_documents_bp.route("/<int:client_id>/key-people/add", methods=["POST"])
@login_required
@editor_required
def add_key_person(client_id):
    Client.query.get_or_404(client_id)
    full_name = request.form.get("full_name", "").strip()
    if not full_name:
        flash("Enter a name before adding a director/shareholder.", "danger")
        return redirect(url_for("clients.view_client", client_id=client_id))
    role, also = _parse_role_choice(request.form.get("role", "Other"))
    # the same person already on the list: give them the extra role rather than adding them twice
    existing = next((k for k in ClientKeyPerson.query.filter_by(client_id=client_id).all() if _norm_name(k.full_name) == _norm_name(full_name)), None)
    if existing:
        changed = _merge_role_into(existing, role, also)
        if existing.status != "Confirmed":
            existing.status, existing.confirmed_by_id, existing.confirmed_at = "Confirmed", current_user.id, datetime.utcnow()
            changed = True
        extra = request.form.get("details", "").strip()
        if extra and extra not in (existing.details or ""):
            existing.details = ((existing.details + "; ") if existing.details else "") + extra
            changed = True
        db.session.commit()
        flash(f"{existing.full_name} was already on the list as {existing.role} - now recorded as {existing.roles_label}." if changed
              else f"{existing.full_name} is already on the list as {existing.roles_label}.", "success" if changed else "info")
        return redirect(url_for("clients.view_client", client_id=client_id))
    db.session.add(ClientKeyPerson(
        client_id=client_id,
        full_name=full_name,
        role=role,
        also_roles=also,
        number_of_shares=request.form.get("number_of_shares", "").strip() or None,
        shareholding_percentage=request.form.get("shareholding_percentage", "").strip() or None,
        id_number=request.form.get("id_number", "").strip() or None,
        nationality=request.form.get("nationality", "").strip() or None,
        address=request.form.get("address", "").strip() or None,
        details=request.form.get("details", "").strip() or None,
        status="Confirmed",  # a person typing this in directly is already vouching for it
        created_by_id=current_user.id,
        confirmed_by_id=current_user.id,
        confirmed_at=datetime.utcnow(),
    ))
    db.session.commit()
    flash(f"{full_name} added.", "success")
    return redirect(url_for("clients.view_client", client_id=client_id))


@company_documents_bp.route("/key-people/<int:person_id>/update", methods=["POST"])
@login_required
@editor_required
def update_key_person(person_id):
    person = ClientKeyPerson.query.get_or_404(person_id)
    full_name = request.form.get("full_name", "").strip()
    if not full_name:
        flash("Name can't be blank.", "danger")
        return redirect(url_for("clients.view_client", client_id=person.client_id))
    person.full_name = full_name
    role = request.form.get("role", person.role).strip()
    person.role, person.also_roles = _parse_role_choice(role) if role else (person.role, person.also_roles)
    person.number_of_shares = request.form.get("number_of_shares", "").strip() or None
    person.shareholding_percentage = request.form.get("shareholding_percentage", "").strip() or None
    person.id_number = request.form.get("id_number", "").strip() or None
    person.nationality = request.form.get("nationality", "").strip() or None
    person.address = request.form.get("address", "").strip() or None
    person.details = request.form.get("details", "").strip() or None
    db.session.commit()
    return redirect(url_for("clients.view_client", client_id=person.client_id))


@company_documents_bp.route("/key-people/<int:person_id>/confirm-detail-review", methods=["POST"])
@login_required
@editor_required
def confirm_detail_review(person_id):
    """A person's identity (status) may already be Confirmed - this instead
    clears needs_detail_review, i.e. "I checked the AI-split fields below
    (edit them first via update_key_person above if anything needs fixing)
    against what we actually know". It never touches `status`."""
    person = ClientKeyPerson.query.get_or_404(person_id)
    person.needs_detail_review = False
    db.session.commit()
    flash(f"{person.full_name}'s split details marked as checked.", "success")
    return redirect(url_for("clients.view_client", client_id=person.client_id))


@company_documents_bp.route("/<int:client_id>/key-people/split-legacy-details", methods=["POST"])
@login_required
@editor_required
def split_legacy_details_for_client(client_id):
    """One-off backfill button: for every one of this client's directors/
    shareholders added before Shareholding %/ID/Nationality/Address existed
    as their own fields (i.e. they still only have the old free-text
    "details" note, and none of the four newer fields), ask Claude to split
    that note into them. Each split is flagged needs_detail_review=True -
    never trusted automatically, and never changes the person's existing
    Suggested/Confirmed status - see ClientKeyPerson.needs_detail_review."""
    client = Client.query.get_or_404(client_id)
    candidates = [
        p for p in client.key_people
        if (p.details or "").strip()
        and not p.needs_detail_review
        and not (p.number_of_shares or p.shareholding_percentage or p.id_number or p.nationality or p.address)
    ]
    if not candidates:
        flash("Nothing to split - every director/shareholder already has separate fields (or no notes to split).", "info")
        return redirect(url_for("clients.view_client", client_id=client_id))

    split_count = 0
    for person in candidates:
        fields, status, error = entity_extraction.split_legacy_details(person.details)
        if status == "not_configured":
            flash(f"Couldn't split existing notes: {error}", "warning")
            break
        if status != "done":
            continue  # skip this one, leave their note untouched, carry on with the rest
        person.number_of_shares = fields["number_of_shares"] or None
        person.shareholding_percentage = fields["shareholding_percentage"] or None
        person.id_number = fields["id_number"] or None
        person.nationality = fields["nationality"] or None
        person.address = fields["address"] or None
        person.details = fields["details"] or None
        person.needs_detail_review = True
        split_count += 1
    db.session.commit()
    if split_count:
        flash(f"{split_count} existing note(s) split into separate fields below - review each one under Directors & Shareholders and confirm it's correct.", "success")
    return redirect(url_for("clients.view_client", client_id=client_id))


# ---------- Understanding the Entity's Business - public information scan ----------

@company_documents_bp.route("/<int:client_id>/public-research/run", methods=["POST"])
@login_required
@editor_required
def run_public_research(client_id):
    client = Client.query.get_or_404(client_id)
    scope = request.form.get("scope", "both").strip()
    if scope not in dict(PUBLIC_RESEARCH_SCOPES):
        scope = "both"
    confirmed_names = [p.full_name for p in client.key_people if p.status == "Confirmed"]

    result, status, error = entity_research.research_entity_public_info(
        company_name=client.name, people=confirmed_names, industry=client.industry, scope=scope,
    )
    run = EntityPublicResearch(
        client_id=client_id, scope=scope, status=status,
        requested_by_id=current_user.id,
    )
    if status == "done":
        run.business_profile = result["business_profile"] or None
        run.risk_findings = result["risk_findings"] or None
        run.set_sources(result["sources"])
    else:
        run.error_message = error
    db.session.add(run)
    db.session.commit()

    if status == "done":
        flash("Public information scan complete - see Understanding the Entity's Business below.", "success")
    elif status == "not_configured":
        flash(f"Couldn't run the scan: {error}", "warning")
    else:
        flash(f"The scan failed: {error}", "danger")
    return redirect(url_for("clients.view_client", client_id=client_id))


@company_documents_bp.route("/key-people/<int:person_id>/confirm", methods=["POST"])
@login_required
@editor_required
def confirm_key_person(person_id):
    """Review action for an AI-suggested row: mark it Confirmed once a
    person has checked it against the source document (edit first via
    update_key_person above if anything needs correcting)."""
    person = ClientKeyPerson.query.get_or_404(person_id)
    person.status = "Confirmed"
    person.confirmed_by_id = current_user.id
    person.confirmed_at = datetime.utcnow()
    db.session.commit()
    flash(f"{person.full_name} confirmed.", "success")
    return redirect(url_for("clients.view_client", client_id=person.client_id))


@company_documents_bp.route("/key-people/<int:person_id>/delete", methods=["POST"])
@login_required
@editor_required
def delete_key_person(person_id):
    person = ClientKeyPerson.query.get_or_404(person_id)
    client_id = person.client_id
    db.session.delete(person)
    db.session.commit()
    return redirect(url_for("clients.view_client", client_id=client_id))
