"""Audit Vault: checking a filed document against the engagement's scope. No AI - the app does the matching itself.

What the scope is: the Audit objective, Scope and Limitations/exclusions written on the engagement's Overview tab (engagement_brief.py),
the Terms of reference / instruction documents filed there, and the "term of reference" typed on issues in the Vault. Each line, bullet,
"(a)" / "1." item or sentence of the scope becomes one scope item with its own keywords.

What a check does: the words of a document (its text, file name, title and category) are compared with the words of every scope item.
The best-matching item gives the score (share of that item's weighted words found in the document, 0-100), and the result is one of
    in_scope   - 45 or more: the document speaks to an item of the scope
    related    - 20 to 44: some of an item's words appear; a person should look
    no_link    - under 20: nothing in the document links to the scope (it may still be filed; it is just not shown as relevant)
    excluded   - the document matches a limitation / exclusion more strongly than any scope item
    unread     - the document has no readable text yet (a scan not read, an error), so it cannot be checked
    no_scope   - no scope has been written yet, so nothing can be checked
The result stores which scope items matched and which words, so a person can see WHY. It is a guide for sorting a large bundle, not a
conclusion: relevance is still decided by the auditor. Words, not meaning, are matched.
"""
import json
import math
import re
from datetime import datetime

from extensions import db

IN_SCOPE_AT = 45
RELATED_AT = 20
MAX_DOC_CHARS = 400000            # the text scored per document (the start is enough to place a document)

STATUS_LABELS = {"in_scope": "In scope", "related": "Possibly related", "no_link": "No link to scope found", "excluded": "Matches an exclusion",
                 "no_scope": "No scope written", "unread": "No text to check"}
STATUS_COLOURS = {"in_scope": "#1b7f3b", "related": "#8a6d00", "no_link": "#777777", "excluded": "#b00020", "no_scope": "#999999", "unread": "#999999"}

STOP = set("""a an and are as at be been being but by can could did do does for from had has have he her his if in into is it its may might
more must no not of on or our shall she should so such than that the their them then there these they this those to under upon us was were
we what when where which who whom will with would you your also any all each other others per via within without including include
includes relating relate relates respect respects regard regarding whether further ensure ensuring review reviewing audit audits auditor
auditors company limited ltd pvt private report reports period year years document documents information records record
schedule schedules page pages copy copies dated date number no.""".split())
GENERIC_SHORT = {"etc", "per", "ref", "inc"}


def _stem(w):
    for suf in ("ations", "ation", "ingly", "ings", "ing", "edly", "ed", "ies", "es", "s"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[:-len(suf)] + ("y" if suf == "ies" else "")
    return w


def tokens(text):
    """The matching words of a text: lower case, 3+ letters (or a 4-digit year), no filler words, lightly stemmed."""
    out = []
    for w in re.findall(r"[A-Za-z][A-Za-z'\-]{2,}|\b(?:19|20)\d{2}\b", text or ""):
        w = w.lower().strip("'-")
        if w in STOP or w in GENERIC_SHORT or len(w) < 3:
            continue
        out.append(_stem(w))
    return out


# ------------------------------------------------------------------------------------------------------------------ the scope
_BULLET = re.compile(r"^\s*(?:[-*\u2022\u25cf]|\(?[a-zA-Z]\)|\(?[ivxIVX]{1,5}\)|\d{1,2}[.)])\s+")


def split_items(text, min_words=3):
    """The items of a written scope: one per bullet / "(a)" / "1." line, or one per sentence when it is plain prose."""
    items = []
    for block in re.split(r"\n\s*\n|\r\n\s*\r\n", text or ""):
        lines = [l.strip() for l in block.splitlines() if l.strip()]
        if not lines:
            continue
        if any(_BULLET.match(l) for l in lines):
            cur = []
            for l in lines:
                if _BULLET.match(l) and cur:
                    items.append(" ".join(cur))
                    cur = []
                cur.append(_BULLET.sub("", l))
            if cur:
                items.append(" ".join(cur))
        else:
            for s in re.split(r"(?<=[.;:])\s+(?=[A-Z(])", " ".join(lines)):
                items.append(s)
    return [re.sub(r"\s+", " ", i).strip() for i in items if len(re.findall(r"\w+", i)) >= min_words]


def build_profile(engagement):
    """{'items': [{'text','source','words': {word: weight}}], 'limits': [...], 'years': (lo, hi) or None, 'parties': {words}, 'empty': bool}"""
    raw = []          # (text, source, kind)
    try:
        from engagement_brief import EngagementBrief, EngagementInstruction
        brief = EngagementBrief.query.filter_by(engagement_id=engagement.id).first()
        if brief is not None:
            for t in split_items(brief.objective or ""):
                raw.append((t, "Audit objective", "scope"))
            for t in split_items(brief.scope or ""):
                raw.append((t, "Scope", "scope"))
            for t in split_items(brief.limitations or ""):
                raw.append((t, "Limitations / exclusions", "limit"))
        for ins in EngagementInstruction.query.filter_by(engagement_id=engagement.id).all():
            if ins.kind in ("Terms of reference", "Letter of instruction") and (ins.extracted_text or "").strip():
                for t in split_items(ins.extracted_text[:60000])[:80]:
                    raw.append((t, ins.kind + (": " + ins.title if ins.title else ""), "scope"))
    except Exception:
        pass
    try:
        from models import AuditIssue
        seen = set()
        for (term,) in db.session.query(AuditIssue.term).filter(AuditIssue.engagement_id == engagement.id, AuditIssue.term.isnot(None)).distinct():
            term = (term or "").strip()
            if len(re.findall(r"\w+", term)) >= 2 and term.lower() not in seen:
                seen.add(term.lower())
                raw.append((term, "Term of reference (issues register)", "scope"))
    except Exception:
        pass
    return profile_from_raw(raw, engagement)


def profile_from_raw(raw, engagement=None):
    """The profile for a list of (text, source, kind) scope lines - split out of build_profile so it can be used without the database."""
    docs_per_word = {}
    parsed = []
    for text, source, kind in raw:
        ws = set(tokens(text))
        if len(ws) < 2:
            continue
        parsed.append((text, source, kind, ws))
        for w in ws:
            docs_per_word[w] = docs_per_word.get(w, 0) + 1
    n = max(len(parsed), 1)
    items, limits = [], []
    for text, source, kind, ws in parsed:
        weights = {w: (1.0 + (0.4 if len(w) >= 8 else 0.0)) / (1.0 + math.log(docs_per_word[w])) for w in ws}
        (items if kind == "scope" else limits).append({"text": text, "source": source, "words": weights})
    years = [int(y) for t, _s, _k in raw for y in re.findall(r"\b((?:19|20)\d{2})\b", t)]
    lo, hi = (min(years), max(years)) if years else (None, None)
    a, b = getattr(engagement, "period_start", None), getattr(engagement, "period_end", None)
    if a and b:
        lo, hi = a.year, b.year
    parties = set()
    client = getattr(engagement, "client", None)
    for nm in [getattr(client, "name", None), getattr(client, "trading_name", None)]:
        parties.update(tokens(nm or ""))
    return {"items": items, "limits": limits, "years": (lo, hi) if lo else None, "parties": parties, "empty": not items and not limits}


# ------------------------------------------------------------------------------------------------------------------ scoring
def _coverage(item_words, doc_words):
    total = sum(item_words.values()) or 1.0
    hit = [w for w in item_words if w in doc_words]
    return 100.0 * sum(item_words[w] for w in hit) / total, hit


def score_text(profile, text, *, filename="", title="", category=""):
    """-> dict(status, score, matches=[{text, source, pct, words}], note). `profile` comes from build_profile."""
    if profile["empty"]:
        return {"status": "no_scope", "score": 0, "matches": [], "note": "Write the audit objective and scope on the engagement's Overview tab first."}
    body = (text or "")[:MAX_DOC_CHARS]
    doc_words = set(tokens(body + " " + (filename or "").replace("_", " ").replace("-", " ") + " " + (title or "")))
    best = []
    for it in profile["items"]:
        pct, hit = _coverage(it["words"], doc_words)
        if hit:
            best.append((pct, it, hit))
    best.sort(key=lambda x: -x[0])
    limit_best = None
    for lm in profile["limits"]:
        pct, hit = _coverage(lm["words"], doc_words)
        if hit and (limit_best is None or pct > limit_best[0]):
            limit_best = (pct, lm, hit)
    top = best[0][0] if best else 0.0
    mentions_party = bool(profile["parties"]) and len(profile["parties"] & doc_words) >= max(1, len(profile["parties"]) // 2)
    score = min(100.0, top + (8.0 if mentions_party and top >= 10 else 0.0))
    note = []
    if profile["years"] and body:
        lo, hi = profile["years"]
        yrs = [int(y) for y in re.findall(r"\b((?:19|20)\d{2})\b", body)]
        if len(yrs) >= 3 and hi and all(y < lo or y > hi for y in yrs):
            note.append(f"Every year mentioned ({min(yrs)}-{max(yrs)}) is outside the period in the scope ({lo}-{hi}).")
    if limit_best and limit_best[0] >= max(50.0, top + 10.0):
        status = "excluded"
        matches = [{"text": limit_best[1]["text"], "source": limit_best[1]["source"], "pct": int(round(limit_best[0])), "words": sorted(limit_best[2])[:12]}]
    else:
        status = "in_scope" if score >= IN_SCOPE_AT else ("related" if score >= RELATED_AT else "no_link")
        matches = [{"text": it["text"][:300], "source": it["source"], "pct": int(round(p)), "words": sorted(h)[:12]} for p, it, h in best[:3] if p >= 10]
    if status in ("in_scope", "related") and note:
        note.append("Check the dates before relying on it.")
    return {"status": status, "score": int(round(score)), "matches": matches, "note": " ".join(note)}


def evidence_text(ev, limit=MAX_DOC_CHARS):
    parts, n = [], 0
    for t in ev.texts:
        parts.append(t.text or "")
        n += len(t.text or "")
        if n >= limit:
            break
    return "\n".join(parts)


def check_evidence(ev, profile=None, engagement=None, commit=True):
    """Score one filed document and store the result on it. Returns the result dict."""
    if profile is None:
        engagement = engagement or ev.engagement if hasattr(ev, "engagement") else engagement
        from models import Engagement
        engagement = engagement or db.session.get(Engagement, ev.engagement_id)
        profile = build_profile(engagement)
    body = evidence_text(ev)
    if not body.strip():
        res = {"status": "unread" if not profile["empty"] else "no_scope", "score": 0, "matches": [],
               "note": "The document has no readable text yet (see why under Text), so it cannot be compared with the scope."}
    else:
        res = score_text(profile, body, filename=ev.original_filename, title=ev.title or "")
    ev.scope_status, ev.scope_score = res["status"], res["score"]
    ev.scope_note = json.dumps({"matches": res["matches"], "note": res["note"]})
    ev.scope_checked_at = datetime.utcnow()
    if commit:
        db.session.commit()
    return res


def check_engagement(engagement_id, only_unchecked=False):
    """Score every filed document of an engagement (background job). Returns how many were scored."""
    from models import AuditEvidence, Engagement
    eng = db.session.get(Engagement, engagement_id)
    if eng is None:
        return 0
    profile = build_profile(eng)
    q = AuditEvidence.query.filter_by(engagement_id=engagement_id)
    if only_unchecked:
        q = q.filter(AuditEvidence.scope_checked_at.is_(None))
    n = 0
    for ev in q.order_by(AuditEvidence.id).all():
        if (ev.text_status or "") == "pending":
            continue
        check_evidence(ev, profile, eng, commit=False)
        n += 1
        if n % 25 == 0:
            db.session.commit()
    db.session.commit()
    return n


def explain(ev):
    """The stored result of a check as a dict for the page: {'status','label','score','matches','note'}."""
    try:
        data = json.loads(ev.scope_note or "{}")
    except Exception:
        data = {}
    st = ev.scope_status or ""
    return {"status": st, "label": STATUS_LABELS.get(st, "Not checked yet"), "score": ev.scope_score or 0, "matches": data.get("matches", []),
            "note": data.get("note", ""), "colour": STATUS_COLOURS.get(st, "#999999")}
