"""Treasury Watch: files the Ministry of Finance's Treasury circulars, policies and quarterly Treasury bulletins
(https://zimtreasury.co.zw) in the Legislative Update Control library by itself, with the text read and an AI summary, exactly as if a person
had uploaded each PDF.

Where the files are: the Ministry's website lists its documents with the FileBird Document Library plugin, which fills each list in after the
page loads (the file links are not in the page's HTML). Each list is a "folder" in the plugin, and the page's own HTML says which folder it
shows (an element with class "njt-fbdl" and a data-json attribute). This module reads that attribute, then asks the plugin's public address
(/wp-json/filebird/v1/get-attachments, the same one the page's own script calls) for the folder's files, 100 at a time.

Pages read (SOURCES):
- Policies and Circulars  (https://zimtreasury.co.zw/policies-publications/)   filed as a Notice
- Quarterly Treasury Bulletins (https://zimtreasury.co.zw/treasury-bulletins/)  filed as a Publication

How it runs, as for ZIMRA Notice Watch (zimra_notice_watch.py): when Legislative Update Control is opened and the last check is over STALE_HOURS
old (live server only, or TREASURY_WATCH=on; TREASURY_WATCH=off stops it), the "Check Treasury now" button, and a timer address
(/tax/legislative-updates/treasury-cron?token=..., which needs ZIMRA_NOTICES_TOKEN or NEWS_WATCH_TOKEN, else 404).

A file is filed once: its entry's source reference is "Treasury file: <file name>". A check files at most MAX_PER_CHECK (MAX_PER_CHECK_MANUAL
for the button) and leaves the rest for the next check; a file that fails is retried up to MAX_ATTEMPTS times. Only zimtreasury.co.zw is
contacted, only PDFs are filed (pictures and Word files on the page are left), files over 25 MB are skipped, and the summary is the AI's
reading, never advice: a person still reads the circular."""
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from flask import current_app

from config import Config
from extensions import db
from models import LegislativeUpdate, User
import sanctions_data
import legislation_summary
import legislation_chunking

BASE_URL = "https://zimtreasury.co.zw"
API_PATH = "/wp-json/filebird/v1/get-attachments"
SOURCES = [
    {"key": "circulars", "label": "Policies and Circulars", "page": BASE_URL + "/policies-publications/", "type": "Notice"},
    {"key": "bulletins", "label": "Quarterly Treasury Bulletins", "page": BASE_URL + "/treasury-bulletins/", "type": "Pub"},
]
# The Ministry's site refuses (HTTP 403) requests that announce themselves as a program, so the requests look like an ordinary browser's.
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
PAGE_HEADERS = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9", "Upgrade-Insecure-Requests": "1", "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "none", "Sec-Fetch-User": "?1"}
_session = {"s": None}
REQUEST_TIMEOUT = 30
PAGE_SIZE = 100
MAX_LIST_PAGES = 5
MAX_BYTES = 25 * 1024 * 1024
STALE_HOURS = 6
MAX_PER_CHECK = 12
MAX_PER_CHECK_MANUAL = 25
MAX_ATTEMPTS = 3
SLEEP_SECONDS = 1.5
KEEP_RECENT = 12
STATE_NAME = "treasury_watch.json"
REF_PREFIX = "Treasury file: "
TITLE_MAX = 200

_lock = threading.Lock()
_running = {"on": False}
BACKGROUND = True                    # tests turn this off so a check runs in the caller's thread


# ------------------------------------------------------------------ state
def _state_path():
    os.makedirs(Config.LEGISLATIVE_UPDATES_DATA_DIR, exist_ok=True)
    return os.path.join(Config.LEGISLATIVE_UPDATES_DATA_DIR, STATE_NAME)


def read_state():
    try:
        with open(_state_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(state):
    try:
        tmp = _state_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False)
        os.replace(tmp, _state_path())
    except OSError:
        pass


def auto_enabled():
    flag = (os.environ.get("TREASURY_WATCH") or "").strip().lower()
    if flag in ("off", "0", "no", "false"):
        return False
    return flag in ("on", "1", "yes", "true") or bool(os.environ.get("RENDER"))


def is_running():
    return _running["on"]


def last_checked():
    raw = read_state().get("checked_at")
    try:
        return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S") if raw else None
    except ValueError:
        return None


def needs_check():
    if _running["on"] or not auto_enabled():
        return False
    last = last_checked()
    return last is None or (datetime.utcnow() - last) > timedelta(hours=STALE_HOURS)


def cron_secret():
    return os.environ.get("ZIMRA_NOTICES_TOKEN") or os.environ.get("NEWS_WATCH_TOKEN") or ""


def card_state():
    st = read_state()
    return {"running": _running["on"], "checked_at": last_checked(), "message": st.get("message", ""), "error": st.get("error", ""),
            "recent": st.get("recent", []), "waiting": st.get("waiting", 0), "auto": auto_enabled(), "token_set": bool(cron_secret())}


# ------------------------------------------------------------------ reading the website
def is_treasury_url(url):
    p = urlparse(url or "")
    host = (p.hostname or "").lower()
    return p.scheme == "https" and (host == "zimtreasury.co.zw" or host.endswith(".zimtreasury.co.zw"))


def _sess():
    """One browser-like session (keeps the site's cookies between the page, the list and the files)."""
    if _session["s"] is None:
        _session["s"] = requests.Session()
    return _session["s"]


def _get(url):
    headers = dict(PAGE_HEADERS)
    if "/wp-content/" in url:
        headers.update({"Accept": "application/pdf,*/*;q=0.8", "Referer": BASE_URL + "/policies-publications/", "Sec-Fetch-Dest": "document", "Sec-Fetch-Site": "same-origin"})
    resp = _sess().get(url, headers=headers, timeout=REQUEST_TIMEOUT)
    if resp.status_code in (403, 429, 503):               # one more try after a pause, with a fresh session
        time.sleep(3)
        _session["s"] = None
        resp = _sess().get(url, headers=headers, timeout=REQUEST_TIMEOUT)
    return resp


def _post(url, payload):
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9", "Content-Type": "application/json",
               "Origin": BASE_URL, "Referer": BASE_URL + "/policies-publications/", "X-Requested-With": "XMLHttpRequest",
               "Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Site": "same-origin"}
    return _sess().post(url, json=payload, headers=headers, timeout=REQUEST_TIMEOUT)


def page_requests(html):
    """The list requests a page's own script would make: one per FileBird list on the page (each carries the folder it shows)."""
    out = []
    for el in BeautifulSoup(html or "", "html.parser").select(".njt-fbdl[data-json]"):
        try:
            req = (json.loads(el["data-json"]) or {}).get("request") or {}
        except ValueError:
            continue
        folders = [f for f in (req.get("selectedFolder") or []) if isinstance(f, str) and f]
        if folders:
            out.append({"search": "", "orderBy": req.get("orderBy") or "post_modified", "orderType": req.get("orderType") or "DESC", "selectedFolder": folders})
    return out


def clean_title(title):
    """A readable title from a file name: slug-style names lose their hyphens and underscores, a trailing copy number like ' (1)' or '-1' goes."""
    t = (title or "").strip()
    t = re.sub(r"\.(pdf|docx?|png|jpe?g)\s*$", "", t, flags=re.I)
    if " " not in t:
        t = re.sub(r"[-_]+", " ", t)
    t = t.replace("_", " ")
    t = re.sub(r"\s*\(\d+\)\s*$", "", t)
    t = re.sub(r"\s+-\s*\d+\s*$", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:TITLE_MAX]


def file_key(url):
    return os.path.basename(urlparse(url or "").path)


def list_source(source, get=None, post=None, log=lambda *_: None):
    """(files, problem). Every file the page lists: {title, url, type, size, modified, source}. `get`/`post` are replaced in tests."""
    get, post = get or _get, post or _post
    try:
        resp = get(source["page"])
    except Exception as exc:
        return [], f"Could not reach {source['label']}: {str(exc)[:140]}"
    if resp.status_code != 200:
        hint = " The site is refusing this server (it may block cloud servers)." if resp.status_code == 403 else ""
        return [], f"{source['label']}: the page answered HTTP {resp.status_code}.{hint}"
    requests_ = page_requests(resp.text)
    if not requests_:
        return [], f"{source['label']}: no document list was found on the page (the page may have changed)."
    files, seen = [], set()
    for req in requests_:
        for page in range(1, MAX_LIST_PAGES + 1):
            body = dict(req, pagination={"current": page, "limit": PAGE_SIZE})
            try:
                r = post(BASE_URL + API_PATH, body)
                data = r.json() if r.status_code == 200 else {}
            except Exception as exc:
                return files, f"{source['label']}: the document list could not be read ({str(exc)[:120]})."
            if r.status_code != 200 or not isinstance(data, dict):
                return files, f"{source['label']}: the document list answered HTTP {r.status_code}."
            for f in data.get("files") or []:
                url = f.get("url") or f.get("link") or ""
                if not url or url in seen:
                    continue
                seen.add(url)
                files.append({"title": f.get("title") or file_key(url), "url": url, "type": (f.get("type") or "").lower(), "size": f.get("size") or "",
                              "modified": f.get("modified") or "", "source": source})
            if page >= int(data.get("maxNumPages") or 1):
                break
    return files, ""


def _filed_keys():
    return {r[len(REF_PREFIX):] for (r,) in db.session.query(LegislativeUpdate.source_reference).filter(LegislativeUpdate.source_reference.like(REF_PREFIX + "%")).all()}


def find_new(get=None, post=None):
    """(new files, number of files seen, problems). A new file is a PDF on zimtreasury.co.zw not yet filed."""
    filed = _filed_keys()
    new, seen, problems = [], 0, []
    for source in SOURCES:
        files, problem = list_source(source, get=get, post=post)
        if problem:
            problems.append(problem)
        for f in files:
            seen += 1
            key = file_key(f["url"])
            if not key or key in filed or not is_treasury_url(f["url"]):
                continue
            if f["type"] != "pdf" and not key.lower().endswith(".pdf"):
                continue
            f["key"] = key
            f["title"] = clean_title(f["title"]) or key
            new.append(f)
            filed.add(key)
    return new, seen, problems


# ------------------------------------------------------------------ filing one file
def _better_title(title, text):
    """A name like 'Treasury' or 'Circular' says nothing: use the document's own first line instead."""
    words = re.findall(r"[A-Za-z]+", title)
    if len(words) > 2 or re.search(r"\d", title):
        return title
    for line in (text or "").splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if len(line) >= 12 and not re.fullmatch(r"[\W\d_]+", line):
            return line[:TITLE_MAX]
    return title


def file_one(f, created_by_id, note=None, fetch=None):
    """Downloads and files one PDF. Returns the new LegislativeUpdate. Raises on a bad download so the caller can count it as failed."""
    if not is_treasury_url(f["url"]):
        raise ValueError("the link is not on zimtreasury.co.zw")
    resp = (fetch or _get)(f["url"])
    if resp.status_code != 200:
        raise ValueError(f"HTTP {resp.status_code}")
    return file_pdf(f, resp.content, resp.headers.get("Content-Type") or "", created_by_id, note)


def file_pdf(f, content, content_type, created_by_id, note=None):
    """Files one PDF's bytes (downloaded by the app or uploaded by a person). f needs key, title, source {type, label}."""
    if len(content) > MAX_BYTES:
        raise ValueError("over 25 MB")
    if not content[:5].startswith(b"%PDF") and "pdf" not in (content_type or "").lower():
        raise ValueError("not a PDF")
    kind = f["source"]["type"]
    update = LegislativeUpdate(instrument_type=kind, title=f["title"], source_reference=REF_PREFIX + f["key"],
                               summary=note or f"Filed from the Ministry of Finance website ({f['source']['label']}).", created_by_id=created_by_id)
    db.session.add(update)
    db.session.flush()
    directory = Config.LEGISLATIVE_UPDATES_DATA_DIR
    os.makedirs(directory, exist_ok=True)
    stored = f"leg{update.id}_{uuid.uuid4().hex[:8]}_{re.sub(r'[^A-Za-z0-9._-]+', '_', f['key'])[:80]}"
    path = os.path.join(directory, stored)
    with open(path, "wb") as fh:
        fh.write(content)
    update.original_filename, update.stored_filename = f["key"][:200], stored
    text, status, pages = sanctions_data.extract_pdf_text(path)
    update.extracted_text, update.extraction_status, update.page_count = text, status, pages
    update.title = _better_title(update.title, text)[:TITLE_MAX]
    db.session.commit()                  # keep the download even if the AI step fails
    summarise = legislation_summary.summarize_publication_update if kind == "Pub" else legislation_summary.summarize_legislative_update
    result, ai_status, ai_error = summarise(path, False, update.extracted_text, update.extraction_status)
    update.ai_status, update.ai_error, update.ai_processed_at = ai_status, ai_error, datetime.utcnow()
    if ai_status == "done":
        update.ai_summary = result["summary"]
        update.set_ai_key_changes(result["key_changes"])
        update.set_ai_suggested_areas(result["suggested_areas"])
    legislation_chunking.ensure_chunks(update)
    db.session.commit()
    return update


# ------------------------------------------------------------------ PDFs uploaded by a person (when the site refuses the server)
def _source_for(name):
    return SOURCES[1] if "bulletin" in name.lower() else SOURCES[0]


def file_uploaded(items, created_by_id):
    """items: [(file name, bytes)] already read from the upload. Files each PDF not yet on the library, one by one. Returns the state dict."""
    if not _lock.acquire(blocking=False):
        return {"message": "A check is already running."}
    _running["on"] = True
    state = read_state()
    result = {"checked_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"), "message": "", "error": "", "waiting": 0, "recent": state.get("recent", []),
              "attempts": state.get("attempts", {})}
    try:
        filed_keys = _filed_keys()
        filed = skipped = failed = 0
        for name, content in items:
            key = os.path.basename(name or "")
            if key in filed_keys:
                skipped += 1
                continue
            f = {"key": key, "title": clean_title(key) or key, "source": _source_for(key)}
            try:
                note = (f"Filed on {datetime.utcnow():%d %b %Y} from a PDF taken from the Ministry of Finance website ({f['source']['label']}). "
                        "The summary below is the AI's reading; open the PDF to read the circular yourself.")
                update = file_pdf(f, content, "", created_by_id, note)
                filed += 1
                filed_keys.add(key)
                result["recent"] = ([{"id": update.id, "title": update.title, "at": datetime.utcnow().strftime("%d %b %Y %H:%M")}] + result["recent"])[:KEEP_RECENT]
            except Exception:
                db.session.rollback()
                failed += 1
        parts = [f"{filed} uploaded file(s) filed"]
        if skipped:
            parts.append(f"{skipped} already on the library")
        if failed:
            parts.append(f"{failed} could not be filed (not a PDF, or over 25 MB)")
        result["message"] = ", ".join(parts) + "."
        return result
    except Exception as exc:
        db.session.rollback()
        result["error"], result["message"] = str(exc)[:200], "The upload could not be completed."
        return result
    finally:
        _write_state(result)
        _running["on"] = False
        _lock.release()


def start_upload(items, created_by_id):
    """File uploaded PDFs in the background (or at once in tests). Returns True if started."""
    if _running["on"]:
        return False
    if not BACKGROUND:
        file_uploaded(items, created_by_id)
        return True
    app = current_app._get_current_object()

    def run():
        with app.app_context():
            try:
                file_uploaded(items, created_by_id)
            finally:
                db.session.remove()
    threading.Thread(target=run, daemon=True).start()
    return True


# ------------------------------------------------------------------ the check
def check_now(manual=False, get=None, post=None, fetch=None, sleep=SLEEP_SECONDS):
    """Looks for new circulars and bulletins and files them. Returns the state dict (also saved for the page)."""
    if not _lock.acquire(blocking=False):
        return {"message": "A check is already running."}
    _running["on"] = True
    state = read_state()
    attempts = state.get("attempts", {})
    result = {"checked_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"), "message": "", "error": "", "waiting": 0,
              "recent": state.get("recent", []), "attempts": attempts}
    try:
        try:
            new, seen, problems = find_new(get=get, post=post)
        except Exception as exc:
            result["error"], result["message"] = str(exc)[:200], "The check could not be completed."
            return result
        if problems:
            result["error"] = " ".join(problems)[:300]
        if problems and seen == 0:
            result["message"] = "The check could not be completed."
            return result
        todo = [f for f in new if attempts.get(f["key"], 0) < MAX_ATTEMPTS]
        limit = MAX_PER_CHECK_MANUAL if manual else MAX_PER_CHECK
        batch, result["waiting"] = todo[:limit], max(0, len(todo) - limit)
        admin = User.query.filter_by(role="admin").order_by(User.id).first()
        filed = failed = 0
        for f in batch:
            try:
                note = (f"Filed automatically from the Ministry of Finance website ({f['source']['label']}) on {datetime.utcnow():%d %b %Y}"
                        f"{', last changed on the site ' + f['modified'] if f['modified'] else ''}. "
                        "The summary below is the AI's reading; open the PDF to read the circular yourself.")
                update = file_one(f, admin.id if admin else None, note=note, fetch=fetch)
                filed += 1
                attempts.pop(f["key"], None)
                result["recent"] = ([{"id": update.id, "title": update.title, "at": datetime.utcnow().strftime("%d %b %Y %H:%M")}] + result["recent"])[:KEEP_RECENT]
            except Exception:
                db.session.rollback()
                failed += 1
                attempts[f["key"]] = attempts.get(f["key"], 0) + 1
            if sleep:
                time.sleep(sleep)
        parts = [f"{seen} file(s) listed on the Ministry's pages"]
        parts.append(f"{filed} new filed" if new else "nothing new")
        if failed:
            parts.append(f"{failed} could not be filed (will be tried again)")
        if result["waiting"]:
            parts.append(f"{result['waiting']} more waiting for the next check")
        result["message"] = ", ".join(parts) + "."
        return result
    except Exception as exc:
        db.session.rollback()
        result["error"], result["message"] = str(exc)[:200], "The check failed."
        return result
    finally:
        _write_state(result)
        _running["on"] = False
        _lock.release()


def start_check(manual=False):
    """Check in the background (or at once in tests). Returns True if a check was started."""
    if _running["on"]:
        return False
    if not BACKGROUND:
        check_now(manual)
        return True
    app = current_app._get_current_object()

    def run():
        with app.app_context():
            try:
                check_now(manual)
            finally:
                db.session.remove()
    threading.Thread(target=run, daemon=True).start()
    return True
