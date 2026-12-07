"""Treasury Watch: circulars and bulletins on zimtreasury.co.zw are found through the page's FileBird list, filed once (Notice / Pub), summarised (AI simulated) and shown;
the button, the timer address and the safety checks work."""
import os, sys, tempfile, io, json, html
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
import treasury_watch as T
import legislation_summary
app = create_app(); app.config["WTF_CSRF_ENABLED"] = False
T.BACKGROUND = False
T.time.sleep = lambda s: None
fails = []
def check(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)

from reportlab.pdfgen import canvas
def make_pdf(text):
    buf = io.BytesIO(); c = canvas.Canvas(buf); c.drawString(72, 750, text); c.save(); return buf.getvalue()

class Resp:
    def __init__(self, body=b"", status=200, ctype="text/html", js=None):
        self.content = body if isinstance(body, bytes) else body.encode(); self.text = self.content.decode("utf-8", "ignore")
        self.status_code = status; self.headers = {"Content-Type": ctype}; self._js = js
    def json(self): return self._js

CIRC, BULL = T.SOURCES[0]["page"], T.SOURCES[1]["page"]
def page_html(folder):
    data = {"request": {"pagination": {"current": 1, "limit": 6}, "search": "", "orderBy": "post_modified", "orderType": "DESC", "selectedFolder": [folder]}, "title": "Title", "layout": "grid"}
    return f'<html><body><div class="njt-fbdl" data-json="{html.escape(json.dumps(data), quote=True)}"></div></body></html>'
FILES = {"FOLDER_CIRC": [], "FOLDER_BULL": []}
SITE = {}
CALLS = []
def f(name, ext="pdf", host="https://zimtreasury.co.zw"):
    return {"title": name, "type": ext, "size": "1 MB", "url": f"{host}/wp-content/uploads/2026/08/{name}.{ext}", "link": "", "alt": "", "modified": "Aug 06, 2026"}
def fake_get(url, *a, **k):
    CALLS.append(url)
    return SITE.get(url) or Resp("not found", 404)
def fake_post(url, body):
    CALLS.append(url)
    items = FILES[body["selectedFolder"][0]]
    lim, cur = body["pagination"]["limit"], body["pagination"]["current"]
    return Resp(b"{}", js={"files": items[(cur - 1) * lim: cur * lim], "foundPosts": len(items), "maxNumPages": max(1, -(-len(items) // lim))})
T._get, T._post = fake_get, fake_post
SITE[CIRC] = Resp(page_html("FOLDER_CIRC")); SITE[BULL] = Resp(page_html("FOLDER_BULL"))
def add_pdf(name, host="https://zimtreasury.co.zw"):
    SITE[f"{host}/wp-content/uploads/2026/08/{name}.pdf"] = Resp(make_pdf(name.replace("-", " ")), ctype="application/pdf")

NOTICE_CALLS, PUB_CALLS = [], []
def fake_notice(path, is_image, text, status):
    NOTICE_CALLS.append(1); return {"summary": "SUMMARY of " + (text or "")[:30], "key_changes": ["one change"], "suggested_areas": []}, "done", None
def fake_pub(path, is_image, text, status):
    PUB_CALLS.append(1); return {"summary": "PUBSUM " + (text or "")[:20], "key_changes": [], "suggested_areas": []}, "done", None
legislation_summary.summarize_legislative_update = fake_notice
legislation_summary.summarize_publication_update = fake_pub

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

# ---- reading the page and the file names
check(T.page_requests(page_html("ABC==")) == [{"search": "", "orderBy": "post_modified", "orderType": "DESC", "selectedFolder": ["ABC=="]}], "the folder is read from the page's own data-json")
check(T.page_requests("<html>nothing</html>") == [], "a page without a list gives no request")
check(T.clean_title("Treasury-Circular-No-3-of-2025-on-2024-IPS") == "Treasury Circular No 3 of 2025 on 2024 IPS" and T.clean_title("Mid-Term Budget (1).pdf") == "Mid Term Budget" or T.clean_title("Treasury Circular 4 of 2026 - 2") == "Treasury Circular 4 of 2026", "file names become readable titles")
check(T.is_treasury_url("https://zimtreasury.co.zw/a.pdf") and not T.is_treasury_url("https://evil.example.com/a.pdf") and not T.is_treasury_url("http://zimtreasury.co.zw/a.pdf") and not T.is_treasury_url("https://zimtreasury.co.zw.evil.com/a.pdf"), "only https zimtreasury.co.zw links are accepted")

# ---- first check
FILES["FOLDER_CIRC"] = [f("Treasury-Circular-No-3-of-2025-on-2024-IPS"), f("Treasury-Circular-No-1-of-2026-Budget"), f("Price-List", "jpg"), f("Elsewhere-Circular", host="https://evil.example.com")]
FILES["FOLDER_BULL"] = [f("Q2-2026-Treasury-Bulletin")]
for n in ("Treasury-Circular-No-3-of-2025-on-2024-IPS", "Treasury-Circular-No-1-of-2026-Budget", "Q2-2026-Treasury-Bulletin"): add_pdf(n)
with app.app_context():
    res = T.check_now(get=fake_get, post=fake_post, fetch=fake_get, sleep=0)
    rows = LegislativeUpdate.query.filter(LegislativeUpdate.source_reference.like("Treasury file: %")).all()
    check(len(rows) == 3, "the three PDFs are filed; the picture and the link elsewhere are not")
    c = next(r for r in rows if "No-1-of-2026" in r.source_reference)
    check(c.instrument_type == "Notice" and c.title == "Treasury Circular No 1 of 2026 Budget" and c.ai_summary.startswith("SUMMARY of"), "a circular is filed as a Notice with a readable title and the AI summary")
    b = next(r for r in rows if "Q2-2026" in r.source_reference)
    check(b.instrument_type == "Pub" and b.ai_summary.startswith("PUBSUM") and len(PUB_CALLS) == 1 and len(NOTICE_CALLS) == 2, "a bulletin is filed as a Publication and read with the publication summariser")
    check(c.created_by_id == aid and "Filed automatically" in c.summary and (c.extracted_text or "").strip() and os.path.exists(os.path.join(app.config["LEGISLATIVE_UPDATES_DATA_DIR"], c.stored_filename)), "filed by the admin, marked automatic, PDF kept, text read")
    check("3 new filed" in res["message"] and len(res["recent"]) == 3, "the result says what was filed")

# ---- nothing twice
with app.app_context():
    n = LegislativeUpdate.query.count()
    res = T.check_now(get=fake_get, post=fake_post, fetch=fake_get, sleep=0)
    check(LegislativeUpdate.query.count() == n and "nothing new" in res["message"], "a file already on the library is not filed again")

# ---- paging: a long list is read in pages
FILES["FOLDER_CIRC"] = [f(f"Circular-{i}") for i in range(230)]
SITE.update({f"https://zimtreasury.co.zw/wp-content/uploads/2026/08/Circular-{i}.pdf": Resp(make_pdf(f"Circular {i}"), ctype="application/pdf") for i in range(230)})
with app.app_context():
    new, seen, problems = T.find_new(get=fake_get, post=fake_post)
    check(len(new) == 230 and not problems, "a list of more than one page (230 files) is read in full")
    res = T.check_now(get=fake_get, post=fake_post, fetch=fake_get, sleep=0)
    check("12 new filed" in res["message"] and "218 more waiting" in res["message"], "an ordinary check files 12 and leaves the rest for the next check")
    res = T.check_now(manual=True, get=fake_get, post=fake_post, fetch=fake_get, sleep=0)
    check("25 new filed" in res["message"], "the button files up to 25")
FILES["FOLDER_CIRC"] = FILES["FOLDER_CIRC"][:3]

# ---- bad files
FILES["FOLDER_CIRC"] = [f("Broken-One"), f("Good-One")]
SITE[CIRC + "x"] = None
SITE["https://zimtreasury.co.zw/wp-content/uploads/2026/08/Broken-One.pdf"] = Resp("<html>error</html>")
add_pdf("Good-One")
with app.app_context():
    res = T.check_now(get=fake_get, post=fake_post, fetch=fake_get, sleep=0)
    check("1 new filed" in res["message"] and "1 could not be filed" in res["message"], "a file that is not a PDF is skipped and reported")
    for _ in range(3): T.check_now(get=fake_get, post=fake_post, fetch=fake_get, sleep=0)
    check(T.read_state()["attempts"].get("Broken-One.pdf") == T.MAX_ATTEMPTS, "a file that keeps failing is tried a few times, then left alone")

# ---- the site is down / changed
SITE.pop(CIRC); SITE.pop(BULL)
with app.app_context():
    res = T.check_now(get=fake_get, post=fake_post, fetch=fake_get, sleep=0)
    check(res["error"] and "404" in res["error"] and "could not be completed" in res["message"], "an unreachable site is reported, not hidden")
SITE[CIRC] = Resp("<html>Maintenance</html>"); SITE[BULL] = Resp(page_html("FOLDER_BULL"))
with app.app_context():
    res = T.check_now(get=fake_get, post=fake_post, fetch=fake_get, sleep=0)
    check("page may have changed" in res["error"], "a page with no list says the page may have changed")
SITE[CIRC] = Resp(page_html("FOLDER_CIRC"))

# ---- switches, button, timer address, page
with app.app_context():
    check(not T.auto_enabled(), "automatic checks do not run in a test or local copy")
    os.environ["TREASURY_WATCH"] = "on"
    check(T.auto_enabled() and not T.needs_check(), "TREASURY_WATCH=on turns them on; a check made minutes ago is not repeated")
    import datetime as dtm
    s = T.read_state(); s["checked_at"] = (dtm.datetime.utcnow() - dtm.timedelta(hours=7)).strftime("%Y-%m-%d %H:%M:%S"); T._write_state(s)
    check(T.needs_check(), "a check over six hours old is due")
    s["checked_at"] = dtm.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"); T._write_state(s)
    os.environ["TREASURY_WATCH"] = "off"; check(not T.auto_enabled(), "off switches them off"); os.environ.pop("TREASURY_WATCH")
pg = partner.get("/tax/legislative-updates").get_data(as_text=True)
check("Treasury circulars" in pg and "Check Treasury now" in pg and "Last checked" in pg, "the Legislative Update Control page shows the Treasury card and button")
check("Check Treasury now" not in staff.get("/tax/legislative-updates").get_data(as_text=True), "someone without the filing permission does not get the button")
FILES["FOLDER_CIRC"] = [f("Button-Test-Circular")]; add_pdf("Button-Test-Circular")
r = partner.post("/tax/legislative-updates/treasury-check")
with app.app_context():
    check(r.status_code == 302 and LegislativeUpdate.query.filter_by(source_reference="Treasury file: Button-Test-Circular.pdf").count() == 1, "the button checks Treasury and files what is new")
check(staff.post("/tax/legislative-updates/treasury-check").status_code == 403, "staff cannot press it")
check(app.test_client().get("/tax/legislative-updates/treasury-cron?token=x").status_code == 404, "the timer address does not exist without a token")
os.environ["ZIMRA_NOTICES_TOKEN"] = "s3cret"
check(app.test_client().get("/tax/legislative-updates/treasury-cron?token=wrong").status_code == 404, "a wrong token is refused")
FILES["FOLDER_CIRC"] = [f("Timer-Test-Circular")]; add_pdf("Timer-Test-Circular")
r = app.test_client().get("/tax/legislative-updates/treasury-cron?token=s3cret")
with app.app_context():
    check(r.status_code == 200 and LegislativeUpdate.query.filter_by(source_reference="Treasury file: Timer-Test-Circular.pdf").count() == 1, "the timer address with the right token runs a check")
os.environ.pop("ZIMRA_NOTICES_TOKEN")

# ---- opening the page
os.environ["TREASURY_WATCH"] = "on"
s = T.read_state(); s["checked_at"] = (dtm.datetime.utcnow() - dtm.timedelta(hours=9)).strftime("%Y-%m-%d %H:%M:%S"); T._write_state(s)
FILES["FOLDER_CIRC"] = [f("Opened-Page-Circular")]; add_pdf("Opened-Page-Circular")
staff.get("/tax/legislative-updates")
with app.app_context():
    check(LegislativeUpdate.query.filter_by(source_reference="Treasury file: Opened-Page-Circular.pdf").count() == 0, "a person who cannot file does not start a check")
partner.get("/tax/legislative-updates")
with app.app_context():
    check(LegislativeUpdate.query.filter_by(source_reference="Treasury file: Opened-Page-Circular.pdf").count() == 1, "opening the page after six hours checks Treasury by itself")
os.environ.pop("TREASURY_WATCH")

# ---- fallback: PDFs chosen by a person (site refuses the server)
SITE.clear()
def _upload(client, names, big=False):
    data = {"pdfs": [(io.BytesIO(make_pdf(n.replace("-", " ")) + (b"\n%" + b"x" * 60000 if big else b"")), n) for n in names]}
    return client.post("/tax/legislative-updates/treasury-upload", data=data, content_type="multipart/form-data")
r = _upload(partner, ["Treasury-Circular-No-9-of-2026-Upload.pdf", "Q3-2026-Treasury-Bulletin.pdf", "readme.txt"])
with app.app_context():
    a = LegislativeUpdate.query.filter_by(source_reference="Treasury file: Treasury-Circular-No-9-of-2026-Upload.pdf").first()
    b = LegislativeUpdate.query.filter_by(source_reference="Treasury file: Q3-2026-Treasury-Bulletin.pdf").first()
    check(r.status_code == 302 and a and a.instrument_type == "Notice" and a.title == "Treasury Circular No 9 of 2026 Upload" and a.ai_summary, "uploaded circulars are filed as Notices with a readable title and the AI summary")
    check(b and b.instrument_type == "Pub", "an uploaded file with 'bulletin' in its name is filed as a Publication")
    check(LegislativeUpdate.query.filter(LegislativeUpdate.source_reference.like("Treasury file: readme%")).count() == 0, "a file that is not a PDF is ignored")
    n = LegislativeUpdate.query.count()
_upload(partner, ["Treasury-Circular-No-9-of-2026-Upload.pdf"])
with app.app_context():
    check(LegislativeUpdate.query.count() == n and "already on the library" in T.read_state()["message"], "a PDF already on the library is not filed twice")
app.config["MAX_CONTENT_LENGTH"] = 100000
r = _upload(partner, ["Big-One-Circular.pdf", "Big-Two-Circular.pdf", "Big-Three-Circular.pdf"], big=True)
with app.app_context():
    check(r.status_code == 302 and LegislativeUpdate.query.filter(LegislativeUpdate.source_reference.like("Treasury file: Big-%")).count() == 3, "a batch larger than the usual 25 MB request limit is accepted on this page")
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024
check(_upload(staff, ["Staff-Try.pdf"]).status_code == 403, "staff cannot upload")
r = partner.post("/tax/legislative-updates/treasury-upload", data={}, content_type="multipart/form-data")
check(r.status_code == 302, "pressing upload with nothing chosen just goes back with a message")
SITE.update({CIRC: Resp(page_html("FOLDER_CIRC")), BULL: Resp(page_html("FOLDER_BULL"))})
pg = partner.get("/tax/legislative-updates").get_data(as_text=True)
check("download_treasury_pdfs.py" in pg and "treasury-upload" in pg, "the card shows the upload box")

# ---- the script that runs on the person's own computer
import importlib.util
spec = importlib.util.spec_from_file_location("dl", os.path.join(os.path.dirname(os.path.abspath(__file__)), "download_treasury_pdfs.py")); dl = importlib.util.module_from_spec(spec); spec.loader.exec_module(dl)
check(dl.folders_on_page(page_html("ABC==")) == [{"search": "", "orderBy": "post_modified", "orderType": "DESC", "selectedFolder": ["ABC=="]}], "the script reads the folder from the page")
def dl_fetch(url, data=None, headers=None):
    if url == dl.PAGES[0]: return page_html("FOLDER_CIRC").encode()
    if url == dl.PAGES[1]: return page_html("FOLDER_BULL").encode()
    if url == dl.API:
        body = json.loads(data); items = FILES[body["selectedFolder"][0]]
        return json.dumps({"files": items, "maxNumPages": 1}).encode()
    return make_pdf(url)
dl.fetch = dl_fetch; dl.time.sleep = lambda s: None
FILES["FOLDER_CIRC"] = [f("Script-Circular-A"), f("Script-Picture", "jpg"), f("Script-Elsewhere", host="https://evil.example.com")]; FILES["FOLDER_BULL"] = [f("Script-Bulletin-B")]
out = tempfile.mkdtemp(prefix="dl_"); sys.argv = ["x", out]
check(dl.main() == 0 and sorted(os.listdir(out)) == ["Script-Bulletin-B.pdf", "Script-Circular-A.pdf"], "the script saves the PDFs (not pictures or other sites) into the folder")
check(dl.main() == 0 and len(os.listdir(out)) == 2, "running it again skips files already saved")

print("\nFAILED: %d" % len(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
