"""ZIMRA Notice Watch: new Public Notices are found, filed once, summarised (AI simulated) and shown; the button, the timer address and the safety checks work."""
import os, sys, tempfile, io
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="nl_")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flask
from flask.testing import FlaskClient
_orig = FlaskClient.open
def _open(self, *a, **k):
    flask.g.pop("_login_user", None) if flask.has_app_context() else None
    return _orig(self, *a, **k)
FlaskClient.open = _open
from app import create_app
from extensions import db
from models import *
import zimra_notices as Z
import zimra_notice_watch as W
import legislation_summary
app = create_app(); app.config["WTF_CSRF_ENABLED"] = False
W.BACKGROUND = False
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)

from reportlab.pdfgen import canvas
def make_pdf(text):
    buf = io.BytesIO(); c = canvas.Canvas(buf); c.drawString(72, 750, text); c.save(); return buf.getvalue()

class Resp:
    def __init__(self, body=b"", status=200, ctype="text/html"):
        self.content = body if isinstance(body, bytes) else body.encode(); self.text = self.content.decode("utf-8", "ignore")
        self.status_code = status; self.headers = {"Content-Type": ctype}
    def raise_for_status(self):
        if self.status_code >= 400: raise RuntimeError(f"HTTP {self.status_code}")

def row(i, title, host="https://www.zimra.co.zw", href=None):
    slug = title.lower().replace(" ", "-")
    href = href or f"/public-notices?download={i}:{slug}"
    return f'<tr><td><span>{title}</span></td><td><a href="{href}">{title}.pdf</a></td><td><a href="{href}">Download</a></td><td><a href="#">Details</a></td></tr>'
def page(rows): return "<html><body><table>" + "".join(rows) + "</table><a href='/public-notices?start=20'>2</a></body></html>"

SITE = {}                                    # url -> Resp
FETCHED = []
def fake_fetch(url, *a, **k):
    FETCHED.append(url)
    return SITE.get(url) or Resp("not found", 404)
Z._fetch = fake_fetch
Z._robots_allow = lambda path: True
def fake_summary(filepath, is_image, text, status):
    return {"summary": "SUMMARY of " + (text or "")[:30], "key_changes": ["one change"], "suggested_areas": []}, "done", None
legislation_summary.summarize_legislative_update = fake_summary
W.time.sleep = lambda s: None

BASE = "https://www.zimra.co.zw/public-notices"
def listing(items, start=0):
    SITE[BASE + (f"?start={start}" if start else "")] = Resp(page([row(i, t) for i, t in items]))
def pdf(i, title):
    SITE[f"https://www.zimra.co.zw/public-notices?download={i}:{title.lower().replace(' ', '-')}"] = Resp(make_pdf(title), ctype="application/pdf")

with app.app_context():
    aid = User.query.filter_by(role="admin").first().id
    pu = User(username="part1", name="Pat Partner", email="p@x.co", role="partner"); pu.set_password("pw")
    st = User(username="staff1", name="Sam Staff", email="s@x.co", role="staff"); st.set_password("pw")
    db.session.add_all([pu, st]); db.session.commit(); pid, sid = pu.id, st.id
def login(uid):
    c = app.test_client()
    with c.session_transaction() as s: s["_user_id"] = str(uid); s["_fresh"] = True
    return c
admin, partner, staff = login(aid), login(pid), login(sid)

# ---- the first check files what is new
T = {4556: "Public Notice 61 of 2026 Returns and Payments November 2026", 4555: "Public Notice 60 of 2026 on Issuance of TIPs", 4553: "Public Notice 58 of 2026 Forth QPD 2026"}
listing(T.items())
for i, t in T.items(): pdf(i, t)
with app.app_context():
    res = W.check_now(fetch=fake_fetch)
    rows = LegislativeUpdate.query.filter(LegislativeUpdate.source_reference.like("ZIMRA Public Notice #%")).all()
    check(len(rows) == 3 and {r.source_reference for r in rows} == {"ZIMRA Public Notice #4556", "ZIMRA Public Notice #4555", "ZIMRA Public Notice #4553"}, "three new notices are filed, each tagged with ZIMRA's own id")
    r = next(r for r in rows if r.source_reference.endswith("4556"))
    check(r.title == T[4556] and r.instrument_type == "Notice" and not r.title.lower().endswith(".pdf"), "the title is clean (no .pdf) and the entry is a Notice")
    check(r.created_by_id == aid and "Filed automatically" in r.summary and r.ai_status == "done" and r.ai_summary.startswith("SUMMARY of"), "filed by the admin user, marked as automatic, with the AI summary")
    check(r.stored_filename and os.path.exists(os.path.join(app.config["LEGISLATIVE_UPDATES_DATA_DIR"], r.stored_filename)) and (r.extracted_text or "").strip(), "the PDF is kept and its text read")
    check("3 new filed" in res["message"] and len(res["recent"]) == 3 and res["recent"][0]["id"], "the result says what was filed")
    st1 = W.read_state(); check(st1["checked_at"] and "3 new filed" in st1["message"], "the result is remembered for the page")

# ---- a second check files nothing twice
with app.app_context():
    n_before = LegislativeUpdate.query.count(); FETCHED.clear()
    res = W.check_now(fetch=fake_fetch)
    check(LegislativeUpdate.query.count() == n_before and "nothing new" in res["message"], "a notice already on file is not filed again")
    check(len([u for u in FETCHED if "start=20" in u]) == 0, "it does not read further pages when the first holds nothing new")

# ---- a new notice appears; the next page is read only while it still holds new ones
T2 = {4560: "Public Notice 63 of 2026 Customs Update", 4559: "Public Notice 62 of 2026 Excise Return"}
listing(list(T2.items()) + list(T.items()))
for i, t in T2.items(): pdf(i, t)
with app.app_context():
    res = W.check_now(fetch=fake_fetch)
    check("2 new filed" in res["message"] and LegislativeUpdate.query.filter_by(source_reference="ZIMRA Public Notice #4560").count() == 1, "only the newly published notices are filed")
    check(res["recent"][0]["title"].startswith("Public Notice 6") and len(res["recent"]) == 5, "the page lists the latest filed first")

# ---- bad files and bad links
SITE[BASE] = Resp(page([row(4570, "Public Notice 70 Broken File"), row(4571, "Public Notice 71 Elsewhere", href="https://evil.example.com/x.pdf?download=4571:x"), row(4572, "Public Notice 72 Good")]))
SITE["https://www.zimra.co.zw/public-notices?download=4570:public-notice-70-broken-file"] = Resp("<html>an error page</html>", ctype="text/html")
pdf(4572, "Public Notice 72 Good")
with app.app_context():
    res = W.check_now(fetch=fake_fetch)
    check("1 new filed" in res["message"] and "1 could not be filed" in res["message"], "a file that is not a PDF is skipped and reported, the good one is filed")
    check(LegislativeUpdate.query.filter_by(source_reference="ZIMRA Public Notice #4571").count() == 0 and not Z.is_zimra_url("https://evil.example.com/a") and not Z.is_zimra_url("http://www.zimra.co.zw/a") and Z.is_zimra_url("https://www.zimra.co.zw/a"), "a link that does not lead to zimra.co.zw is never downloaded")
    for _ in range(3): W.check_now(fetch=fake_fetch)
    attempts = W.read_state()["attempts"]
    check(attempts.get("4570") == W.MAX_ATTEMPTS, "a notice that keeps failing is tried a few times, then left alone")

# ---- limits
SITE.clear()
many = {5000 + i: f"Public Notice {i} Batch" for i in range(15)}
listing(many.items())
for i, t in many.items(): pdf(i, t)
with app.app_context():
    res = W.check_now(fetch=fake_fetch)
    check("12 new filed" in res["message"] and "3 more waiting" in res["message"], "an ordinary check files up to 12 and leaves the rest for the next check")
    check(LegislativeUpdate.query.filter_by(source_reference="ZIMRA Public Notice #5014").count() == 1, "the newest are filed first")
    res = W.check_now(manual=True, fetch=fake_fetch)
    check("3 new filed" in res["message"], "the next check picks up the rest")

# ---- problems with ZIMRA's site
SITE.clear()
with app.app_context():
    res = W.check_now(fetch=fake_fetch)
    check(res["error"] and "404" in res["error"], "an unreachable listing is reported, not hidden")
SITE[BASE] = Resp("<html><body>Maintenance</body></html>")
with app.app_context():
    res = W.check_now(fetch=fake_fetch)
    check("page may have changed" in res["error"], "a page with no notices says the page may have changed")

# ---- the button, the timer address, the page
with app.app_context():
    check(not W.auto_enabled(), "automatic checks do not run in a test or local copy")
    os.environ["ZIMRA_NOTICE_WATCH"] = "on"
    check(W.auto_enabled() and not W.needs_check(), "ZIMRA_NOTICE_WATCH=on turns them on, but a check made minutes ago is not repeated")
    import json, datetime as dtm
    stt = W.read_state(); stt["checked_at"] = (dtm.datetime.utcnow() - dtm.timedelta(hours=7)).strftime("%Y-%m-%d %H:%M:%S"); W._write_state(stt)
    check(W.needs_check(), "a check over six hours old is due when the page is opened")
    stt["checked_at"] = dtm.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"); W._write_state(stt)
    os.environ["ZIMRA_NOTICE_WATCH"] = "off"; check(not W.auto_enabled(), "off switches them off"); os.environ.pop("ZIMRA_NOTICE_WATCH")
pg = partner.get("/tax/legislative-updates").get_data(as_text=True)
check("ZIMRA public notices" in pg and "Check ZIMRA now" in pg and "Last checked" in pg, "the Legislative Update Control page shows the watch and the button")
check("Check ZIMRA now" not in staff.get("/tax/legislative-updates").get_data(as_text=True), "someone without the filing permission does not get the button")
SITE[BASE] = Resp(page([row(6001, "Public Notice 90 Button Test")])); pdf(6001, "Public Notice 90 Button Test")
r = partner.post("/tax/legislative-updates/zimra-check")
with app.app_context():
    check(r.status_code == 302 and LegislativeUpdate.query.filter_by(source_reference="ZIMRA Public Notice #6001").count() == 1, "the button checks ZIMRA and files what is new")
check(staff.post("/tax/legislative-updates/zimra-check").status_code == 403, "staff cannot press it")
check(app.test_client().get("/tax/legislative-updates/zimra-cron?token=x").status_code == 404, "the timer address does not exist without a token")
os.environ["ZIMRA_NOTICES_TOKEN"] = "s3cret-zimra-token"
check(app.test_client().get("/tax/legislative-updates/zimra-cron?token=wrong").status_code == 404 and app.test_client().get("/tax/legislative-updates/zimra-cron").status_code == 404, "a wrong or missing token is refused")
SITE[BASE] = Resp(page([row(6002, "Public Notice 91 Timer Test")])); pdf(6002, "Public Notice 91 Timer Test")
Z._fetch = fake_fetch
r = app.test_client().get("/tax/legislative-updates/zimra-cron?token=s3cret-zimra-token")
with app.app_context():
    check(r.status_code == 200 and r.get_json()["ok"] and LegislativeUpdate.query.filter_by(source_reference="ZIMRA Public Notice #6002").count() == 1, "the timer address with the right token runs a check")
os.environ.pop("ZIMRA_NOTICES_TOKEN")

# ---- opening the page starts a check when one is due (live server setting on)
os.environ["ZIMRA_NOTICE_WATCH"] = "on"
import datetime as _dt
_st = W.read_state(); _st["checked_at"] = (_dt.datetime.utcnow() - _dt.timedelta(hours=9)).strftime("%Y-%m-%d %H:%M:%S"); W._write_state(_st)
SITE[BASE] = Resp(page([row(6100, "Public Notice 95 Opened Page")])); pdf(6100, "Public Notice 95 Opened Page")
staff.get("/tax/legislative-updates")
with app.app_context():
    check(LegislativeUpdate.query.filter_by(source_reference="ZIMRA Public Notice #6100").count() == 0, "a person who cannot file does not start a check by opening the page")
partner.get("/tax/legislative-updates")
with app.app_context():
    check(LegislativeUpdate.query.filter_by(source_reference="ZIMRA Public Notice #6100").count() == 1, "opening the page after six hours checks ZIMRA by itself")
n_fetch = len(FETCHED); partner.get("/tax/legislative-updates")
check(len(FETCHED) == n_fetch, "and does not check again straight away")
os.environ.pop("ZIMRA_NOTICE_WATCH")

# ---- order on the page: highest notice number first
class U:
    def __init__(self, title, zid=None, typ="Notice"):
        self.title, self.instrument_type = title, typ
        self.source_reference = f"ZIMRA Public Notice #{zid}" if zid else None
mix = [U("Public Notice 17 of 2025 Old one", 4473), U("Public Notice 9 of 2026 Early", 4400), U("Public Notice 61 of 2026 Returns", 4556), U("Public Notice 100 of 2026 Big number", 4600),
       U("Public Notice 60 of 2026 TIPs", 4555), U("Public Notice 45 Excise Special Surtax Return", 4532), U("Notice on Repatriation of Zimbabweans", 4526),
       U("Government Notice 5 of 2026", None), U("Some Act", None, "Act"), U("Public Notice 58 of 2026 QPD", 4553)]
out = [u.title for u in W.sort_notices([u for u in mix if u.instrument_type == "Notice"])]
check(out[:3] == ["Public Notice 100 of 2026 Big number", "Public Notice 61 of 2026 Returns", "Public Notice 60 of 2026 TIPs"], "ZIMRA notices run from the highest number down (100 comes before 61, not after it)")
check(out.index("Public Notice 58 of 2026 QPD") < out.index("Public Notice 9 of 2026 Early") < out.index("Public Notice 17 of 2025 Old one"), "2026 notices come before 2025 ones, and 9 comes after 58")
check(out.index("Public Notice 45 Excise Special Surtax Return") > out.index("Public Notice 58 of 2026 QPD") and out.index("Notice on Repatriation of Zimbabweans") > out.index("Public Notice 45 Excise Special Surtax Return"), "a title without a year or a number takes its place from its neighbours on ZIMRA's list")
check(out[-1] == "Government Notice 5 of 2026", "a Notice that did not come from ZIMRA goes after them")
page_order = W.order_for_page(mix)
check([u.title for u in page_order if u.instrument_type != "Notice"] == ["Some Act"] and page_order[8].title == "Some Act", "other kinds of entry keep their places")
with app.app_context():
    for i, n in ((7001, 9), (7002, 100), (7003, 61)):
        db.session.add(LegislativeUpdate(instrument_type="Notice", title=f"Public Notice {n} of 2026 Order test", source_reference=f"ZIMRA Public Notice #{i}", created_by_id=aid))
    db.session.commit()
pg = partner.get("/tax/legislative-updates").get_data(as_text=True)
pos = [pg.find(f"Public Notice {n} of 2026 Order test") for n in (100, 61, 9)]
check(all(p > 0 for p in pos) and pos == sorted(pos), "the Legislative Update Control page lists them highest number first")
print(len(fails), "failure(s)"); sys.exit(1 if fails else 0)
