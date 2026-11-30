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


# ---------------------------------------------------------------------------------------------------------------------------------------------
# Forced tool use. Every AI feature asks the model to answer by calling one named tool (tool_choice type "tool"), which is how the answer comes back
# as tidy fields. Newer models (claude-sonnet-5-*) refuse that setting: 'tool_choice: type "tool" and "any" are not supported for this model'.
# Rather than edit all the call sites, messages.create is wrapped once, here: for such a model the forced choice becomes "auto" plus a plain
# instruction to answer by calling the tool; if the model still answers in text, it is asked once more to call the tool. For a model that does
# accept forced tool use nothing changes, and an unknown model that rejects it is retried the same way.
NO_FORCED_TOOL_PREFIXES = ("claude-sonnet-5",)


def _forced_tool_names(kwargs):
    tc = kwargs.get("tool_choice")
    if not isinstance(tc, dict) or tc.get("type") not in ("tool", "any"):
        return None
    if tc.get("type") == "tool" and tc.get("name"):
        return [tc["name"]]
    return [t.get("name") for t in (kwargs.get("tools") or []) if isinstance(t, dict) and t.get("name")]


def _relax(kwargs, names):
    """A copy of the call with tool_choice 'auto' and the instruction to use the tool added to the system prompt."""
    kw = dict(kwargs)
    kw["tool_choice"] = {"type": "auto"}
    note = ("Give your answer by calling the " + (f"`{names[0]}` tool" if len(names) == 1 else "appropriate tool") +
            " exactly once. Do not answer in plain text; put the whole answer in the tool's fields.")
    system = kw.get("system")
    if isinstance(system, str) or system is None:
        kw["system"] = ((system + "\n\n") if system else "") + note
    elif isinstance(system, (list, tuple)):
        kw["system"] = list(system) + [{"type": "text", "text": note}]
    return kw


def _has_tool_call(response):
    return any(getattr(b, "type", None) == "tool_use" for b in (getattr(response, "content", None) or []))


def _install_forced_tool_shim():
    try:
        from anthropic.resources import messages as _m
    except Exception:
        return
    cls = _m.Messages
    if getattr(cls.create, "_neverlank_shim", False):
        return
    original = cls.create

    def create(self, *args, **kwargs):
        names = _forced_tool_names(kwargs)
        if not names or kwargs.get("stream"):
            return original(self, *args, **kwargs)
        model = str(kwargs.get("model") or "")
        if model.startswith(NO_FORCED_TOOL_PREFIXES):
            return _create_relaxed(self, original, args, kwargs, names)
        try:
            return original(self, *args, **kwargs)
        except Exception as exc:
            text = str(exc).lower()
            if "tool_choice" in text and ("not supported" in text or "invalid" in text):
                return _create_relaxed(self, original, args, kwargs, names)
            raise

    create._neverlank_shim = True
    cls.create = create


def _create_relaxed(self, original, args, kwargs, names):
    response = original(self, *args, **_relax(kwargs, names))
    if _has_tool_call(response):
        return response
    # It answered in words: ask once more, with its words in the conversation, to put the answer in the tool.
    said = " ".join(getattr(b, "text", "") for b in (getattr(response, "content", None) or []) if getattr(b, "type", None) == "text").strip()
    kw = _relax(kwargs, names)
    kw["messages"] = list(kwargs.get("messages") or []) + [
        {"role": "assistant", "content": said or "(no answer given)"},
        {"role": "user", "content": "Now give that answer by calling the tool, with every field filled in. Do not reply in plain text."}]
    return original(self, *args, **kw)


_install_forced_tool_shim()
