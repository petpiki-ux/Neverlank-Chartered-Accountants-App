"""The AI model names: a retired model (even one still set on Render) is never sent to the API."""
import os, sys, importlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)
for k in ("ANTHROPIC_MODEL", "NEWS_WATCH_MODEL", "WP_ASSIST_MODEL", "TAX_REPORT_MODEL", "AI_DEFAULT_MODEL"): os.environ.pop(k, None)
import ai_models as M
check(M.resolve(None) == M.CURRENT_MODEL == "claude-sonnet-5-5" and M.resolve("") == M.CURRENT_MODEL, "no setting gives the current default")
check(M.resolve("claude-sonnet-4-5") == M.CURRENT_MODEL and M.resolve("claude-sonnet-4-5-20250929") == M.CURRENT_MODEL and M.resolve("claude-3-5-sonnet-latest") == M.CURRENT_MODEL, "retired names are replaced")
check(M.resolve("claude-opus-9-9") == "claude-opus-9-9", "a name that is not retired is respected")
os.environ["AI_DEFAULT_MODEL"] = "claude-future-1"; check(M.resolve(None) == "claude-future-1", "AI_DEFAULT_MODEL moves every feature at once")
os.environ["AI_DEFAULT_MODEL"] = "claude-sonnet-4-5"; check(M.resolve(None) == M.CURRENT_MODEL, "...but not to a retired one"); os.environ.pop("AI_DEFAULT_MODEL")
# a Render variable still naming the retired model must not reach any feature
os.environ.update(ANTHROPIC_MODEL="claude-sonnet-4-5", NEWS_WATCH_MODEL="claude-sonnet-4-5", WP_ASSIST_MODEL="claude-sonnet-4-5", TAX_REPORT_MODEL="claude-sonnet-4-5")
import news_watch, wp_assist, tax_reports, zimra_ai, ocr_reader, legislation_summary, legislation_search, policy_search, policy_summary, entity_research, entity_extraction
for mod in (news_watch, wp_assist, tax_reports, zimra_ai, ocr_reader, legislation_summary, legislation_search, policy_search, policy_summary, entity_research, entity_extraction):
    importlib.reload(mod)
check(news_watch._model() == M.CURRENT_MODEL, "News Watch (and the social drafts and graphics that use it)")
check(wp_assist.MODEL == wp_assist.FALLBACK_MODEL == M.CURRENT_MODEL, "the working paper Claude panel")
check(tax_reports.DEFAULT_MODEL == tax_reports.REPORT_MODEL == M.CURRENT_MODEL, "tax reports")
check(all(m.DEFAULT_MODEL == M.CURRENT_MODEL for m in (zimra_ai, ocr_reader, legislation_summary, legislation_search, policy_search, policy_summary, entity_research, entity_extraction)), "ZIMRA, OCR, legislation, policy and entity features")
import glob, re
left = [f for f in glob.glob("*.py") if not f.startswith("smoke") and re.search(r'"claude-(sonnet-4|3|opus-4)', open(f).read()) and f != "ai_models.py"]
check(not left, "no feature still hard-codes a retired model: %s" % left)

# ---- forced tool use is relaxed for models that refuse it (claude-sonnet-5 says: tool_choice type "tool" and "any" are not supported)
from anthropic.resources import messages as _m
class _R:
    def __init__(s, c): s.content = c
class _B:
    def __init__(s, t, **k): s.type = t; s.__dict__.update(k)
_calls, _seq = [], []
def _fake(self, *a, **k):
    _calls.append(k); x = _seq.pop(0)
    if isinstance(x, Exception): raise x
    return x
_m.Messages.create = _fake; M._install_forced_tool_shim(); _create = _m.Messages.create
base = dict(max_tokens=5, system="SYS", tools=[{"name": "t"}], tool_choice={"type": "tool", "name": "t"}, messages=[{"role": "user", "content": "hi"}])
_calls.clear(); _seq[:] = [_R([_B("tool_use", name="t", input={})])]
r = _create(None, model="claude-sonnet-5-5", **base)
check(len(_calls) == 1 and _calls[0]["tool_choice"] == {"type": "auto"} and "`t` tool" in _calls[0]["system"] and _calls[0]["system"].startswith("SYS") and r.content[0].type == "tool_use", "claude-sonnet-5: the forced tool choice becomes 'auto' with an instruction to use the tool")
_calls.clear(); _seq[:] = [_R([_B("text", text="words")]), _R([_B("tool_use", name="t", input={})])]
r = _create(None, model="claude-sonnet-5-5", **base)
check(len(_calls) == 2 and _calls[1]["messages"][-1]["role"] == "user" and _calls[1]["messages"][-2]["content"] == "words" and r.content[0].type == "tool_use", "if it answers in words it is asked once more to call the tool")
_calls.clear(); _seq[:] = [_R([_B("tool_use", name="t", input={})])]
_create(None, model="claude-other-1", **base)
check(_calls[0]["tool_choice"] == {"type": "tool", "name": "t"} and _calls[0]["system"] == "SYS", "a model that accepts forced tool use is left alone")
_calls.clear(); _seq[:] = [Exception('Error code: 400 - tool_choice: type "tool" and "any" are not supported for this model.'), _R([_B("tool_use", name="t", input={})])]
r = _create(None, model="claude-other-1", **base)
check(len(_calls) == 2 and _calls[1]["tool_choice"] == {"type": "auto"}, "an unknown model that rejects it is retried the same way")
_calls.clear(); _seq[:] = [Exception("Error code: 500 server"), ]
try: _create(None, model="claude-other-1", **base); ok = False
except Exception: ok = True
check(ok and len(_calls) == 1, "other errors are not swallowed")
_calls.clear(); _seq[:] = [_R([_B("text", text="x")])]
_create(None, model="claude-sonnet-5-5", max_tokens=5, messages=[{"role": "user", "content": "hi"}])
check(len(_calls) == 1 and "tool_choice" not in _calls[0], "a plain call with no tool is untouched")
print(len(fails), "failure(s)"); sys.exit(1 if fails else 0)
