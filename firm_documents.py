"""Firm policies that ship with the app and are filed in Policies and Procedures at start-up.

Each one is filed once. If a document with the same name is already in the library it is left as it is, and one that has been
filed and later removed is not put back (a marker file in the policies data folder records that it was filed).
"""
import os
import shutil

import file_text_extraction
import policy_chunking
from config import Config, RESOURCE_DIR
from extensions import db
from models import PolicyDocument

BUNDLED = (
    {
        "file": "Neverlank QPD Procedure Manual.docx", "stored": "Neverlank_QPD_Procedure_Manual.docx",
        "title": "QPD Procedure Manual", "category": "Firm Procedure", "marker": ".filed_qpd_manual",
        "description": "How staff prepare, review, file and pay quarterly provisional tax (QPDs).",
    },
)


def file_bundled_policies():
    folder = Config.POLICIES_DATA_DIR
    os.makedirs(folder, exist_ok=True)
    for item in BUNDLED:
        source = os.path.join(RESOURCE_DIR, "firm_policies", item["file"])
        marker = os.path.join(folder, item["marker"])
        if os.path.exists(marker) or not os.path.exists(source):
            continue
        if not PolicyDocument.query.filter(PolicyDocument.title.ilike(f"%{item['title']}%")).first():
            policy = PolicyDocument(category=item["category"], title=item["title"], description=item["description"], filename="pending")
            db.session.add(policy)
            db.session.flush()
            policy.filename = f"pol{policy.id}_{item['stored']}"
            target = os.path.join(folder, policy.filename)
            shutil.copyfile(source, target)
            # Text only, so the library search finds it; the AI summary is left to the page's "Reprocess" button.
            text, status, pages = file_text_extraction.extract_text_for_file(target, "docx")
            policy.extracted_text, policy.extraction_status, policy.page_count = text or None, status, pages
            if policy.extracted_text:
                policy_chunking.ensure_chunks(policy)
            db.session.commit()
        with open(marker, "w", encoding="utf-8") as handle:
            handle.write("filed\n")
