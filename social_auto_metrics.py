"""Automatic social media numbers, added to the Social blueprint (see the last lines of social.py).

In plain words
* A secure receiving address (POST /social/metrics): the firm's posting/automation service (Make, Buffer, Zapier, n8n) reads the numbers from LinkedIn, X,
  Facebook or Instagram with its own connectors and sends them here, so nobody types them. Protected by a secret (SOCIAL_METRICS_TOKEN, or the same
  SOCIAL_WEBHOOK_SECRET already used for posting). A post is found by its number (post_id + platform) or by the address of the live post.
* A direct Facebook and Instagram pull, using the firm's own Meta app (settings META_ACCESS_TOKEN, META_PAGE_ID and/or META_IG_USER_ID on Render; optional
  META_GRAPH_VERSION). The app lists the Page's / account's recent posts, matches them to the posts marked as posted (by address, then by wording) and reads
  views, likes, comments, shares and clicks. Read-only. The token is never shown, logged or sent anywhere but Meta.
* A daily refresh on the existing timer (/social/cron): posts of the last 30 days whose numbers are older than 20 hours are refreshed.
* Numbers typed by hand or imported from a platform report are never overwritten by an automatic update, unless the person asks (the "Refresh from ..."
  button on a post, or the "also replace numbers typed by hand" tick).
* Posts that have been live for 3 days or more and still have no numbers are listed on the Social page, so none is forgotten (for the platforms that cannot be
  pulled: LinkedIn, X, WhatsApp, YouTube, TikTok).
Each platform row shows where its numbers came from and when: typed by hand, imported from a report, sent by the posting service ("auto") or read from Meta ("meta").
"""
import hmac
import os
import re
from datetime import datetime, timedelta

import requests
from flask import abort, flash, jsonify, redirect, request, url_for
from flask_login import login_required

import social_analytics as SA
from extensions import db
from models import SocialPost, SocialVersion
from social import PLATFORMS, _need_manage, social_bp
from timeutil import to_cat

METRICS = ("impressions", "likes", "comments", "shares", "clicks")
HAND = ("typed", "import")                      # sources a person provided: never replaced by an automatic update
SOURCE_LABELS = {"typed": "typed by hand", "import": "imported from a report", "auto": "sent by the posting service", "meta": "read from Meta"}
META_PLATFORMS = ("facebook", "instagram")
STALE_HOURS = 20
RECENT_DAYS = 30
REMIND_AFTER_DAYS = 3
REMIND_WITHIN_DAYS = 60
MAX_ITEMS = 200
MAX_PER_RUN = 40                               # posts whose insights are read in one run (keeps a run short)
RETRY_AFTER_ERROR = timedelta(minutes=30)

ALIASES = {
    "impressions": ("impressions", "views", "view_count", "video_views", "reach"),
    "likes": ("likes", "reactions", "like_count", "favorites", "favourites"),
    "comments": ("comments", "replies", "comment_count", "reply_count"),
    "shares": ("shares", "reposts", "retweets", "share_count"),
    "clicks": ("clicks", "link_clicks", "url_clicks"),
}
PLATFORM_ALIASES = {"twitter": "x", "fb": "facebook", "ig": "instagram", "li": "linkedin"}

_STATE = {"last_run": None, "last_text": "", "last_ok": None, "next_try": None}      # what the last automatic refresh did (kept in memory)


def _env(name):
    return (os.environ.get(name) or "").strip()


# ------------------------------------------------------------------ numbers

def _num(value):
    """A whole number >= 0, or None (blank, text, negative, a boolean)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, str):
            value = value.replace(",", "").replace(" ", "").strip()
            if not value:
                return None
        n = float(value)
    except (TypeError, ValueError):
        return None
    if n != n or n < 0 or n == float("inf"):
        return None
    return min(int(n), 2_000_000_000)


def numbers_from(item):
    """{field: int or None} from a dict that may use the platforms' own names (views, reactions, replies, retweets ...)."""
    src = dict(item or {})
    if isinstance(src.get("metrics"), dict):
        src = {**src, **src["metrics"]}
    out = {}
    for field, names in ALIASES.items():
        out[field] = None
        for name in names:
            n = _num(src.get(name))
            if n is not None:
                out[field] = n
                break
    return out


def has_numbers(v):
    return any(getattr(v, f) is not None for f in METRICS)


def apply_numbers(v, values, source, overwrite=False, now=None):
    """Writes the numbers that are given (a blank never clears a number). Returns 'updated', 'kept' (typed or imported numbers are left alone) or 'empty'."""
    given = {f: n for f, n in values.items() if n is not None}
    if not given:
        return "empty"
    if not overwrite and v.metrics_source in HAND and has_numbers(v):
        return "kept"
    for f, n in given.items():
        setattr(v, f, n)
    v.metrics_at = now or datetime.utcnow()
    v.metrics_source = source
    return "updated"


def source_label(v):
    """'typed by hand, 26 Dec 08:00' for the row of a platform, or '' when there are no numbers."""
    if not v or not has_numbers(v):
        return ""
    label = SOURCE_LABELS.get(v.metrics_source or "", "")
    when = to_cat(v.metrics_at).strftime("%d %b %H:%M") if v.metrics_at else ""
    return ", ".join(x for x in (label, when) if x)


social_bp.app_template_global("metric_source")(source_label)


# ------------------------------------------------------------------ 1. the receiving address

def receiver_token():
    return _env("SOCIAL_METRICS_TOKEN") or _env("SOCIAL_WEBHOOK_SECRET")


def _truthy(value):
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _find_version(item):
    platform = str(item.get("platform") or "").strip().lower()
    platform = PLATFORM_ALIASES.get(platform, platform)
    if platform not in PLATFORMS:
        return None, platform
    try:
        post_id = int(item.get("post_id"))
    except (TypeError, ValueError):
        post_id = None
    if post_id:
        return SocialVersion.query.filter_by(post_id=post_id, platform=platform).first(), platform
    key = SA.url_key(str(item.get("url") or item.get("post_url") or ""))
    if key:
        found = [v for v in SocialVersion.query.filter_by(platform=platform, status="posted").all() if v.post_url and SA.url_key(v.post_url) == key]
        if len(found) == 1:
            return found[0], platform
    return None, platform


@social_bp.route("/metrics", methods=["POST"])
def metrics_receive():
    """From the automation service: header X-Neverlank-Token (or ?token=). One post {post_id|url, platform, views, likes ...} or {"items": [...]}, up to 200."""
    given = request.headers.get("X-Neverlank-Token") or request.args.get("token") or ""
    token = receiver_token()
    if not token or not hmac.compare_digest(token.encode(), given.encode()):
        abort(404)
    data = request.get_json(silent=True)
    if data is None:
        data = request.form.to_dict()
    if isinstance(data, list):
        items, overwrite = data, False
    elif isinstance(data, dict):
        items = data["items"] if isinstance(data.get("items"), list) else [data]
        overwrite = _truthy(data.get("overwrite"))
    else:
        abort(400)
    results = []
    for item in items[:MAX_ITEMS]:
        if not isinstance(item, dict):
            results.append({"status": "bad_item"})
            continue
        v, platform = _find_version(item)
        row = {"post_id": item.get("post_id"), "platform": platform}
        if v is None:
            row["status"] = "not_found"
        elif v.status != "posted":
            row["status"] = "not_posted"
        else:
            row["status"] = apply_numbers(v, numbers_from(item), "auto", overwrite)
            row["post_id"] = v.post_id
        results.append(row)
    db.session.commit()
    return jsonify(ok=True, updated=sum(1 for r in results if r["status"] == "updated"), results=results)


# ------------------------------------------------------------------ 2. Facebook and Instagram (the firm's own Meta app)

class MetaError(Exception):
    def __init__(self, text, code=None):
        super().__init__(text)
        self.code = code


def graph_version():
    v = _env("META_GRAPH_VERSION")
    return v if re.fullmatch(r"v\d{1,2}\.\d", v) else "v25.0"


def meta_token():
    return _env("META_ACCESS_TOKEN")


def page_id():
    v = _env("META_PAGE_ID")
    return v if v.isdigit() else ""


def ig_id():
    v = _env("META_IG_USER_ID")
    return v if v.isdigit() else ""


def meta_platforms():
    if not meta_token():
        return []
    return [p for p, ident in (("facebook", page_id()), ("instagram", ig_id())) if ident]


def meta_configured():
    return bool(meta_platforms())


def _meta_error_text(err, status):
    code = err.get("code")
    msg = " ".join(str(err.get("message") or "").split())[:160]
    if code == 190:
        return "Meta no longer accepts the access token (it expired or was revoked). Make a new one and replace META_ACCESS_TOKEN on Render."
    if code in (10, 283) or (isinstance(code, int) and 200 <= code <= 299):
        return ("The token is not allowed to read this. It needs pages_read_engagement and read_insights for Facebook, and instagram_basic and "
                "instagram_manage_insights for Instagram, and the person who made it must manage the Page.")
    if code in (4, 17, 32, 613):
        return "Meta says there have been too many requests. It will be tried again later."
    if code == 100:
        return "Meta did not accept the request (a field or number is not available for this post)." + (f" Meta said: {msg}" if msg else "")
    return f"Meta answered with an error ({status})." + (f" Meta said: {msg}" if msg else "")


def _graph(path, params):
    """One read-only call to Meta's Graph API. Errors come back in words; the token is never put in a message."""
    url = f"https://graph.facebook.com/{graph_version()}/{path.lstrip('/')}"
    p = dict(params)
    p["access_token"] = meta_token()
    try:
        r = requests.get(url, params=p, timeout=20)
    except requests.RequestException:
        raise MetaError("Meta could not be reached. Try again later.") from None
    try:
        payload = r.json()
    except ValueError:
        payload = {}
    err = payload.get("error") if isinstance(payload, dict) else None
    if r.status_code >= 400 or err:
        raise MetaError(_meta_error_text(err or {}, r.status_code), (err or {}).get("code"))
    return payload


def _insight_values(payload):
    out = {}
    for entry in (payload or {}).get("data") or []:
        vals = entry.get("values") or []
        if vals:
            raw = vals[0].get("value")
            if isinstance(raw, dict):
                raw = sum(n for n in raw.values() if isinstance(n, (int, float)))
            out[entry.get("name")] = _num(raw)
    return out


def fb_recent(limit=50):
    """The Page's recent posts: [{url, text, id, likes, comments, shares}]."""
    fields = "id,message,created_time,permalink_url,shares,reactions.summary(true).limit(0),comments.summary(true).limit(0)"
    data = _graph(f"{page_id()}/published_posts", {"fields": fields, "limit": min(limit, 100)})
    rows = []
    for p in data.get("data") or []:
        rows.append({"id": p.get("id"), "url": p.get("permalink_url") or "", "text": p.get("message") or "",
                     "likes": _num(((p.get("reactions") or {}).get("summary") or {}).get("total_count")),
                     "comments": _num(((p.get("comments") or {}).get("summary") or {}).get("total_count")),
                     "shares": _num((p.get("shares") or {}).get("count")) or 0})
    return rows


def fb_insights(post_id):
    """(views, clicks, note): the post's lifetime views and clicks. A failure leaves them out and says why."""
    for metrics in ("post_media_view,post_clicks", "post_media_view"):
        try:
            got = _insight_values(_graph(f"{post_id}/insights", {"metric": metrics}))
            return got.get("post_media_view"), got.get("post_clicks"), ""
        except MetaError as exc:
            last = exc
            if exc.code != 100:
                break
    return None, None, str(last)


def ig_recent(limit=50):
    data = _graph(f"{ig_id()}/media", {"fields": "id,caption,permalink,timestamp,like_count,comments_count,media_type", "limit": min(limit, 100)})
    return [{"id": m.get("id"), "url": m.get("permalink") or "", "text": m.get("caption") or "", "likes": _num(m.get("like_count")),
             "comments": _num(m.get("comments_count"))} for m in data.get("data") or []]


def ig_insights(media_id):
    """(views, shares, note): views (or reach when views is not offered for that post) and shares."""
    for metrics in ("views,reach,shares", "reach,shares", "reach"):
        try:
            got = _insight_values(_graph(f"{media_id}/insights", {"metric": metrics}))
            return (got.get("views") if got.get("views") is not None else got.get("reach")), got.get("shares"), ""
        except MetaError as exc:
            last = exc
            if exc.code != 100:
                break
    return None, None, str(last)


def pull_meta(versions, overwrite=False, now=None):
    """Reads Facebook / Instagram numbers for these posted versions. Returns {'updated', 'kept', 'unmatched', 'errors': [text], 'notes': [text]}."""
    now = now or datetime.utcnow()
    result = {"updated": 0, "kept": 0, "unmatched": 0, "errors": [], "notes": []}
    ready = meta_platforms()
    reads = 0
    for platform in META_PLATFORMS:
        wanted = [v for v in versions if v.platform == platform and v.status == "posted"]
        if not wanted:
            continue
        label = PLATFORMS[platform]["label"]
        if platform not in ready:
            result["errors"].append(f"{label} is not connected (set the {'META_PAGE_ID' if platform == 'facebook' else 'META_IG_USER_ID'} and META_ACCESS_TOKEN settings on Render).")
            continue
        try:
            rows = fb_recent() if platform == "facebook" else ig_recent()
        except MetaError as exc:
            result["errors"].append(f"{label}: {exc}")
            continue
        matches = SA.match_rows(rows, platform)
        by_id = {v.id: v for v in wanted}
        seen = set()
        for row, (vid, _how) in zip(rows, matches):
            v = by_id.get(vid)
            if v is None or vid in seen:
                continue
            seen.add(vid)
            if not overwrite and v.metrics_source in HAND and has_numbers(v):
                result["kept"] += 1
                continue
            values = {"likes": row.get("likes"), "comments": row.get("comments")}
            note = ""
            if reads < MAX_PER_RUN:
                reads += 1
                if platform == "facebook":
                    values["shares"] = row.get("shares")
                    values["impressions"], values["clicks"], note = fb_insights(row["id"])
                else:
                    values["impressions"], values["shares"], note = ig_insights(row["id"])
            if note:
                result["notes"].append(f"{label} - {v.post.title[:40]}: views and shares not read ({note})")
            state = apply_numbers(v, values, "meta", overwrite, now)
            if state == "empty":
                result["notes"].append(f"{label} - {v.post.title[:40]}: Meta gave no numbers for this post yet")
            else:
                result["updated" if state == "updated" else "kept"] += 1
        result["unmatched"] += len([v for v in wanted if v.id not in seen])
    db.session.commit()
    return result


def summary_text(r):
    bits = []
    if r["updated"]:
        bits.append(f"{r['updated']} post{'s' if r['updated'] != 1 else ''} updated")
    if r["kept"]:
        bits.append(f"{r['kept']} left as typed or imported")
    if r["unmatched"]:
        bits.append(f"{r['unmatched']} not found on the platform (check the post's address)")
    return ", ".join(bits) or "nothing to update"


# ------------------------------------------------------------------ 3. the daily refresh (called by /social/cron)

def _recent_versions(days=RECENT_DAYS, now=None):
    now = now or datetime.utcnow()
    return (SocialVersion.query.filter(SocialVersion.platform.in_(META_PLATFORMS), SocialVersion.status == "posted", SocialVersion.posted_at >= now - timedelta(days=days))
            .order_by(SocialVersion.posted_at.desc()).all())


def due_for_refresh(now=None):
    now = now or datetime.utcnow()
    limit = now - timedelta(hours=STALE_HOURS)
    return [v for v in _recent_versions(now=now) if (v.metrics_at is None or v.metrics_at < limit) and not (v.metrics_source in HAND and has_numbers(v))]


def daily_refresh(now=None):
    """Called by the timer. Does nothing unless Meta is connected and some post's numbers are older than 20 hours. After an error it waits 30 minutes."""
    now = now or datetime.utcnow()
    if not meta_configured():
        return {"configured": False}
    if _STATE["next_try"] and now < _STATE["next_try"]:
        return {"configured": True, "waiting": True}
    due = due_for_refresh(now)
    if not due:
        return {"configured": True, "checked": 0}
    result = pull_meta(due, now=now)
    _STATE.update(last_run=now, last_ok=not result["errors"], last_text=("; ".join(result["errors"]) if result["errors"] else summary_text(result)))
    _STATE["next_try"] = (now + RETRY_AFTER_ERROR) if result["errors"] else None
    return {"configured": True, "checked": len(due), "updated": result["updated"], "errors": len(result["errors"])}


# ------------------------------------------------------------------ 4. buttons and the connection test

def _back(default):
    ref = request.referrer or ""
    return redirect(ref if ref.startswith(request.url_root) else default)


@social_bp.route("/<int:post_id>/version/<platform>/refresh", methods=["POST"])
@login_required
def metrics_refresh_one(post_id, platform):
    """The person asked for this post's numbers from Meta: that is also permission to replace numbers typed by hand."""
    _need_manage()
    post = SocialPost.query.get_or_404(post_id)
    v = SocialVersion.query.filter_by(post_id=post.id, platform=platform).first_or_404()
    if platform not in META_PLATFORMS or v.status != "posted":
        flash("Only a posted Facebook or Instagram post can be refreshed from Meta.", "warning")
    elif not meta_configured():
        flash("Meta is not connected yet. See Analytics, Connections.", "warning")
    else:
        r = pull_meta([v], overwrite=True)
        if r["errors"]:
            flash(" ".join(r["errors"]), "danger")
        elif r["unmatched"]:
            flash("That post was not found on the platform's recent posts. Check that the address saved on the post is the live post's address.", "warning")
        else:
            flash("Numbers read from Meta. " + " ".join(r["notes"]), "success")
    return redirect(url_for("social.detail", post_id=post.id))


@social_bp.route("/metrics/refresh", methods=["POST"])
@login_required
def metrics_refresh_all():
    _need_manage()
    if not meta_configured():
        flash("Meta is not connected yet. Set the settings on Render first.", "warning")
        return redirect(url_for("social.analytics_connect"))
    r = pull_meta(_recent_versions(), overwrite=request.form.get("overwrite") == "1")
    _STATE.update(last_run=datetime.utcnow(), last_ok=not r["errors"], last_text=("; ".join(r["errors"]) if r["errors"] else summary_text(r)))
    _STATE["next_try"] = None
    flash(("Refreshed: " + summary_text(r) + ".") if not r["errors"] else " ".join(r["errors"]), "success" if not r["errors"] else "danger")
    for n in r["notes"][:3]:
        flash(n, "info")
    return _back(url_for("social.analytics_connect"))


@social_bp.route("/analytics/connect/test-meta", methods=["POST"])
@login_required
def metrics_test_meta():
    _need_manage()
    if not meta_configured():
        flash("Meta is not connected yet: META_ACCESS_TOKEN and META_PAGE_ID or META_IG_USER_ID are missing on Render.", "danger")
        return redirect(url_for("social.analytics_connect"))
    try:
        if "facebook" in meta_platforms():
            name = _graph(page_id(), {"fields": "name"}).get("name") or "the Page"
            flash(f"Facebook connected: {name}.", "success")
        if "instagram" in meta_platforms():
            name = _graph(ig_id(), {"fields": "username"}).get("username") or "the account"
            flash(f"Instagram connected: {name}.", "success")
    except MetaError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("social.analytics_connect"))


# ------------------------------------------------------------------ 5. posts still without numbers

def results_due(now=None):
    """Posted versions older than 3 days (and newer than 60) that still have no numbers. Facebook and Instagram are left out once Meta is connected,
    because the daily refresh fills them in."""
    now = now or datetime.utcnow()
    skip = set(meta_platforms())
    rows = (SocialVersion.query.filter(SocialVersion.status == "posted", SocialVersion.posted_at <= now - timedelta(days=REMIND_AFTER_DAYS),
                                       SocialVersion.posted_at >= now - timedelta(days=REMIND_WITHIN_DAYS)).order_by(SocialVersion.posted_at).all())
    return [v for v in rows if v.platform not in skip and not has_numbers(v)]


def status():
    """For the Connections page."""
    return {"meta_ready": meta_configured(), "meta_token": bool(meta_token()), "page_id": bool(page_id()), "ig_id": bool(ig_id()), "version": graph_version(),
            "platforms": meta_platforms(), "receiver_token": bool(receiver_token()), "receiver_own": bool(_env("SOCIAL_METRICS_TOKEN")), "cron_set": bool(_env("SOCIAL_CRON_TOKEN")),
            "last_run": to_cat(_STATE["last_run"]).strftime("%d %b %H:%M") if _STATE["last_run"] else "", "last_text": _STATE["last_text"], "last_ok": _STATE["last_ok"]}


social_bp.app_template_global("meta_connected")(meta_configured)
social_bp.app_template_global("metrics_results_due")(results_due)
