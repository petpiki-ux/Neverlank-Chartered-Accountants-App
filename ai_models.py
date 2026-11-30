"""The one place that decides which Claude model the app's AI features use.

Anthropic retires old models (claude-sonnet-4-5 stopped working on 30 Nov 2026 and every AI feature then answered "model not found"). Every
feature now asks this module, so (a) the default is set here once, and (b) a Render environment variable that still names a retired model
(ANTHROPIC_MODEL, NEWS_WATCH_MODEL, WP_ASSIST_MODEL, TAX_REPORT_MODEL, SOCIAL_MODEL) is quietly replaced by the current default instead of
breaking the feature.

To move to a newer model later: set AI_DEFAULT_MODEL on Render, or change CURRENT_MODEL below. Names starting with any prefix in RETIRED_PREFIXES
are never sent to the API."""
import os

CURRENT_MODEL = "claude-sonnet-5-5"
RETIRED_PREFIXES = ("claude-sonnet-4-5", "claude-sonnet-4-2025", "claude-sonnet-4-0", "claude-opus-4-2025", "claude-opus-4-0", "claude-opus-4-1",
                    "claude-3", "claude-2", "claude-instant")


def default_model():
    value = (os.environ.get("AI_DEFAULT_MODEL") or "").strip()
    return CURRENT_MODEL if not value or is_retired(value) else value


def is_retired(name):
    return bool(name) and name.strip().lower().startswith(RETIRED_PREFIXES)


def resolve(name=None):
    """`name` (usually an environment variable's value) unless it is empty or a retired model, then the current default."""
    name = (name or "").strip()
    return default_model() if not name or is_retired(name) else name
