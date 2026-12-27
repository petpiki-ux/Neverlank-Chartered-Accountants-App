"""AI use log: every call the app makes to the Anthropic API leaves a line (who, which feature, size, errors), without its content.

How: `install(app)` wraps `anthropic...Messages.create` once. All the AI features in the app go through that one method, so none of them
needed editing and any added later is covered too. What is stored: time, person, feature (worked out from the calling module), model, size of what
was sent, tokens used, whether pictures were attached (pictures cannot be masked), whether the text carried client-identifier tokens
({client_name} ...), whether the call worked. Never the prompt or the answer.

Writing the line never disturbs the page that made the call: it is written after the response is built on its own database connection
(or at once when there is no page, e.g. a scheduled job), and any failure here is swallowed.
"""
import re
import sys
import time

from flask import g, has_request_context, request

# friendly names for the modules that call the AI; anything else shows its module name
FEATURE_NAMES = {
    "zimra_ai": "ZIMRA letter drafting",
    "engagement_brief": "Instruction document summary",
    "risk_engine": "Risk assessment (AI ideas)",
    "procedure_plan": "Planned procedures",
    "wp_assist": "Working-paper Claude panel",
    "tax_reports": "Tax report writer",
    "tax_ai_reports": "Tax report writer",
    "legislation": "Firm Library search",
    "firm_library": "Firm Library search",
    "ocr_reader": "Scan reader",
    "social_ai": "Social media drafting",
    "social_images": "Social graphic words",
    "news_watch": "News Watch summaries",
    "leads": "Leads follow-up",
    "cyber_client": "Cyber review",
}
TOKEN_RE = re.compile(r"\{(client|entity|company)_[a-z_]+\}|\[email removed\]|\[phone removed\]")
_SKIP_MODULES = ("anthropic", "cyber_ai_log", "httpx", "httpcore", "sys", "threading", "concurrent")


def _feature_from_stack():
    f = sys._getframe(2)
    seen = 0
    while f is not None and seen < 25:
        mod = f.f_globals.get("__name__", "") or ""
        if mod.split(".")[0] not in _SKIP_MODULES:
            return FEATURE_NAMES.get(mod, mod or "unknown")
        f = f.f_back
        seen += 1
    return "unknown"


def _scan(kwargs):
    """(characters of text, has_images, has_tokens) from a messages.create call, looking at text only."""
    chars, images, tokens = 0, False, False

    def text_of(block):
        nonlocal chars, images, tokens
        if isinstance(block, str):
            chars += len(block)
            tokens = tokens or bool(TOKEN_RE.search(block))
        elif isinstance(block, dict):
            t = block.get("type")
            if t == "text":
                text_of(block.get("text") or "")
            elif t in ("image", "document"):
                images = True
            elif t == "tool_result":
                text_of(block.get("content") or "")
            elif "text" in block:
                text_of(block.get("text") or "")
        elif isinstance(block, (list, tuple)):
            for b in block:
                text_of(b)

    text_of(kwargs.get("system") or "")
    for m in kwargs.get("messages") or []:
        text_of((m or {}).get("content") if isinstance(m, dict) else "")
    return chars, images, tokens


def _entry(kwargs, response, error, seconds, feature):
    chars, images, tokens = _scan(kwargs)
    usage = getattr(response, "usage", None)
    user_id = user_name = path = None
    if has_request_context():
        try:
            from flask_login import current_user
            if current_user.is_authenticated:
                user_id, user_name = current_user.id, current_user.name
            path = (request.path or "")[:200]
        except Exception:
            pass
    return dict(user_id=user_id, user_name=user_name or ("system" if not has_request_context() else None), feature=(feature or "unknown")[:120],
                model=str(kwargs.get("model") or "")[:80], input_chars=chars, input_tokens=getattr(usage, "input_tokens", None),
                output_tokens=getattr(usage, "output_tokens", None), has_images=images, masked_tokens=tokens, ok=error is None,
                error=(str(error)[:300] if error is not None else None), seconds=round(seconds, 2), path=path)


def _write_now(values):
    from extensions import db
    from cyber_gov import AIUseLog
    with db.engine.begin() as conn:
        conn.execute(AIUseLog.__table__.insert().values(**values))


def record(kwargs, response, error, seconds, feature):
    try:
        values = _entry(kwargs, response, error, seconds, feature)
        if has_request_context():
            if not hasattr(g, "_ai_log"):
                g._ai_log = []
            g._ai_log.append(values)
        else:
            _write_now(values)
    except Exception:
        pass


def _wrap(cls):
    original = getattr(cls, "create", None)
    if original is None or getattr(original, "_nl_logged", False):
        return False

    def create(self, *args, **kwargs):
        t0 = time.time()
        feature = _feature_from_stack()
        response, error = None, None
        try:
            response = original(self, *args, **kwargs)
            return response
        except Exception as exc:
            error = exc
            raise
        finally:
            if not kwargs.get("stream"):
                record(kwargs, response, error, time.time() - t0, feature)

    create._nl_logged = True
    create.__wrapped__ = original
    cls.create = create
    return True


def flush_pending():
    """Called after each response: writes the lines the request collected, on their own connection so the page's own
    database work is never touched. Failure never reaches the user."""
    pending = getattr(g, "_ai_log", None)
    if not pending:
        return
    g._ai_log = []
    for values in pending:
        try:
            _write_now(values)
        except Exception:
            pass


def install(app):
    """Wrap the SDK and flush the log after each response. Safe to call twice; does nothing if the SDK is missing."""
    @app.after_request
    def _ai_log_after(response):
        flush_pending()
        return response

    wrapped = 0
    for path in ("anthropic.resources.messages", "anthropic.resources.messages.messages", "anthropic.resources.beta.messages",
                 "anthropic.resources.beta.messages.messages"):
        try:
            mod = __import__(path, fromlist=["Messages"])
            cls = getattr(mod, "Messages", None)
            if cls is not None and _wrap(cls):
                wrapped += 1
        except Exception:
            continue
    return wrapped
