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
print(len(fails), "failure(s)"); sys.exit(1 if fails else 0)
