"""ZIMRA Notice Watch: picks up ZIMRA's new Public Notices (https://www.zimra.co.zw/public-notices) by itself and files each one in the
Legislative Update Control library as a "Notice", with its text read and an AI summary, exactly as if a person had uploaded it.

zimra_notices.py is the one-off bulk importer for the whole back catalogue (run from the Render Shell). This module is the part that keeps the
library up to date afterwards:

- Opening Legislative Update Control checks ZIMRA in the background when the last check is over STALE_HOURS old (only on the live server, or when
  ZIMRA_NOTICE_WATCH=on; ZIMRA_NOTICE_WATCH=off switches it off).
- "Check ZIMRA now" on that page checks on demand.
- For a check with nobody on the page: set ZIMRA_NOTICES_TOKEN (or reuse NEWS_WATCH_TOKEN) on Render and have a Render Cron Job call
  /tax/legislative-updates/zimra-cron?token=... once or twice a day. Without a token that address returns 404.

How it decides what is new: every filed notice carries "ZIMRA Public Notice #<ZIMRA's own id>" in its source reference, so a notice is filed once
only. ZIMRA lists the newest first, so a check reads the first page and goes on to the next only while a page still holds notices not on file
(at most MAX_PAGES pages), then files the oldest of the new ones first, up to MAX_PER_CHECK (MAX_PER_CHECK_MANUAL when a person presses the
button); anything left over is picked up by the next check. A notice that fails (bad download, not a PDF) is skipped and retried on the next check
up to MAX_ATTEMPTS times, then left alone. Only ZIMRA's own site is ever contacted, robots.txt is honoured, and only the PDF is kept.

The summary is the AI's reading of a notice, never advice: a person still reads the notice (the entry links to the PDF)."""
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta

from flask import current_app

from config import Config
from extensions import db
from models import LegislativeUpdate, User
import zimra_notices as Z

STALE_HOURS = 6
MAX_PAGES = 3
MAX_PER_CHECK = 12
MAX_PER_CHECK_MANUAL = 25
MAX_ATTEMPTS = 3
SLEEP_SECONDS = 1.5
KEEP_RECENT = 12
STATE_NAME = "zimra_notice_watch.json"

_lock = threading.Lock()
_running = {"on": False}
BACKGROUND = True                    # tests turn this off so a check runs in the caller's thread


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
    """Automatic checks run on the live server (Render sets RENDER) or when ZIMRA_NOTICE_WATCH=on; never when it is set to off."""
    flag = (os.environ.get("ZIMRA_NOTICE_WATCH") or "").strip().lower()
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


def card_state():
    """What the Legislative Update Control page shows about the watch."""
    st = read_state()
    return {"running": _running["on"], "checked_at": last_checked(), "message": st.get("message", ""), "error": st.get("error", ""),
            "recent": st.get("recent", []), "waiting": st.get("waiting", 0), "auto": auto_enabled(),
            "token_set": bool(cron_secret())}


def cron_secret():
    return os.environ.get("ZIMRA_NOTICES_TOKEN") or os.environ.get("NEWS_WATCH_TOKEN") or ""


def clean_title(title):
    title = re.sub(r"\.pdf\s*$", "", (title or "").strip(), flags=re.I)
    return re.sub(r"\s+", " ", title)[:Z.TITLE_MAX_LEN]


def _filed_references():
    return {r for (r,) in db.session.query(LegislativeUpdate.source_reference).filter(LegislativeUpdate.source_reference.like("ZIMRA Public Notice #%")).all()}


def find_new(max_pages=MAX_PAGES, fetch=None, log=lambda *_: None):
    """(new notices, number of notices read, problem or ''). `fetch(url)` is replaced in tests."""
    fetch = fetch or Z._fetch
    filed = _filed_references()
    new, seen, problem = {}, 0, ""
    for page in range(max_pages):
        start = page * Z.ZIMRA_NOTICES_PER_PAGE
        url = f"{Z.ZIMRA_BASE_URL}{Z.ZIMRA_NOTICES_PATH}" + (f"?start={start}" if start else "")
        try:
            resp = fetch(url)
        except Exception as exc:
            problem = "" if page else f"Could not reach ZIMRA's site: {str(exc)[:160]}"      # a later page failing keeps what the first pages found
            break
        if resp.status_code != 200:
            problem = "" if page else f"ZIMRA's site answered HTTP {resp.status_code}."
            break
        notices = Z._parse_notice_list_page(resp.text)
        if not notices:
            if page == 0:
                problem = "No notices were found on ZIMRA's Public Notices page (the page may have changed)."
            break
        seen += len(notices)
        fresh = 0
        for n in notices:
            ref = f"ZIMRA Public Notice #{n['zimra_id']}"
            if ref in filed or n["zimra_id"] in new:
                continue
            if not Z.is_zimra_url(n["download_url"]):
                continue
            n["source_reference"] = ref
            n["title"] = clean_title(n["title"]) or ref
            new[n["zimra_id"]] = n
            fresh += 1
        if fresh == 0:
            break                        # a page with nothing new: everything older is already on file
        time.sleep(SLEEP_SECONDS if fetch is Z._fetch else 0)
    return sorted(new.values(), key=lambda n: -int(n["zimra_id"])), seen, problem   # newest first


def check_now(manual=False, fetch=None, sleep=SLEEP_SECONDS):
    """Look for new ZIMRA notices and file them. Returns the state dict (also saved for the page). Safe to call from a thread with an app context."""
    if not _lock.acquire(blocking=False):
        return {"message": "A check is already running."}
    _running["on"] = True
    state = read_state()
    attempts = state.get("attempts", {})
    result = {"checked_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"), "message": "", "error": "", "waiting": 0,
              "recent": state.get("recent", []), "attempts": attempts}
    try:
        try:
            if fetch is None and not Z._robots_allow(Z.ZIMRA_NOTICES_PATH):
                raise RuntimeError("ZIMRA's robots.txt does not allow reading the Public Notices page.")
            new, seen, problem = find_new(fetch=fetch)
        except Exception as exc:
            result["error"] = str(exc)[:200]
            result["message"] = "The check could not be completed."
            return result
        if problem:
            result["error"] = problem
            result["message"] = "The check could not be completed."
            return result
        todo = [n for n in new if attempts.get(n["zimra_id"], 0) < MAX_ATTEMPTS]
        limit = MAX_PER_CHECK_MANUAL if manual else MAX_PER_CHECK
        batch, result["waiting"] = todo[:limit], max(0, len(todo) - limit)
        admin = User.query.filter_by(role="admin").order_by(User.id).first()
        filed = failed = 0
        for n in batch:
            try:
                note = f"Filed automatically from ZIMRA's Public Notices page on {datetime.utcnow():%d %b %Y}. The summary below is the AI's reading; open the notice (PDF) to read it yourself."
                update = Z._import_one_notice(n, created_by_id=admin.id if admin else None, log=lambda *_: None, note=note)
                filed += 1
                attempts.pop(n["zimra_id"], None)
                result["recent"] = ([{"id": update.id, "title": n["title"], "at": datetime.utcnow().strftime("%d %b %Y %H:%M")}] + result["recent"])[:KEEP_RECENT]
            except Exception:
                db.session.rollback()
                failed += 1
                attempts[n["zimra_id"]] = attempts.get(n["zimra_id"], 0) + 1
            if sleep:
                time.sleep(sleep)
        parts = [f"{seen} notice(s) read on ZIMRA's site", f"{filed} new filed"]
        if failed:
            parts.append(f"{failed} could not be filed (will be tried again)")
        if result["waiting"]:
            parts.append(f"{result['waiting']} more waiting for the next check")
        if not new:
            parts = [f"{seen} notice(s) read on ZIMRA's site, nothing new"]
        result["message"] = ", ".join(parts) + "."
        return result
    except Exception as exc:
        db.session.rollback()
        result["error"] = str(exc)[:200]
        result["message"] = "The check failed."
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


# ------------------------------------------------------------------ order on the Legislative Update Control page
_NUMBER_RE = re.compile(r"public\s+notice\s+(?:no\.?\s*)?(\d+)(?:\s+of\s+(\d{4}))?", re.I)
_ID_RE = re.compile(r"ZIMRA Public Notice #(\d+)")


def _zimra_id(update):
    m = _ID_RE.search(getattr(update, "source_reference", None) or "")
    return int(m.group(1)) if m else None


def sort_notices(notices):
    """The filed Notices with ZIMRA's Public Notices first, highest number first (Public Notice 61 of 2026, 60 of 2026 ... 17 of 2025), then
    any other Notice in the order it came in. A ZIMRA title without a year ("Public Notice 45 Excise ...") or without a number ("Notice on
    Repatriation ...") takes its place from the numbered notices ZIMRA filed next to it (ZIMRA's own ids run in the order it posted them)."""
    notices = list(notices)
    info = {}
    numbered = []                                        # (zimra id, year, number) of titles that give both
    for u in notices:
        zid = _zimra_id(u)
        if zid is None:
            continue
        m = _NUMBER_RE.search(u.title or "")
        num = int(m.group(1)) if m else None
        year = int(m.group(2)) if m and m.group(2) else None
        info[id(u)] = [zid, year, num]
        if num is not None and year is not None:
            numbered.append((zid, year, num))
    numbered.sort()
    for u in notices:
        row = info.get(id(u))
        if not row or (row[1] is not None and row[2] is not None) or not numbered:
            continue
        before = [n for n in numbered if n[0] <= row[0]]
        near = before[-1] if before else numbered[0]       # the numbered notice posted just before it (or the first after)
        if row[1] is None:
            row[1] = near[1]
        if row[2] is None:
            row[2] = near[2] + 0.5
    def key(item):
        pos, u = item
        row = info.get(id(u))
        if row and row[1] is not None and row[2] is not None:
            return (0, -row[1], -row[2], -row[0], pos)
        if row:
            return (0, 0, 0, -row[0], pos)                  # no year or number could be worked out: after the numbered ones, newest filed first
        return (1, 0, 0, 0, pos)
    return [u for _pos, u in sorted(enumerate(notices), key=key)]


def order_for_page(updates):
    """`updates` with the Notice entries put in that order, in the places Notices already occupy, so every other class keeps its order."""
    updates = list(updates)
    slots = [i for i, u in enumerate(updates) if u.instrument_type == "Notice"]
    for i, u in zip(slots, sort_notices([updates[i] for i in slots])):
        updates[i] = u
    return updates

