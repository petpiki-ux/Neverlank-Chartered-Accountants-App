"""Plant and equipment valuations (cost approach): the worked-out figures, net of input VAT, the report sections on screen, in Word and in the PDF,
placeholders and figures blocking the signature, the signature dropping when a component changes, and the trial balance import. Invented data."""
import io, os, re, sys, tempfile, zipfile
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="nl_")
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flask
from flask.testing import FlaskClient
_orig = FlaskClient.open
def _open(self, *a, **k):
    flask.g.pop("_login_user", None) if flask.has_app_context() else None
    return _orig(self, *a, **k)
FlaskClient.open = _open
from datetime import date
from app import create_app
from extensions import db
from models import *
import brand_docs as brand
import valuation_docs as VD
import valuation_plant as VP

app = create_app(); app.config["WTF_CSRF_ENABLED"] = False
fails = []
def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond: fails.append(msg)
def login(uid):
    c = app.test_client()
    with c.session_transaction() as s:
        s["_user_id"] = str(uid); s["_fresh"] = True
    return c
def docx_text(data):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf8")))
def pdf_text(data):
    from pypdf import PdfReader
    return re.sub(r"\s+", " ", " ".join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages))

# --- the arithmetic
d = dict(VP.DEFAULT_DETAILS, components=[{"name": "Kiln", "cost": 900000.0, "deduction": 100000.0, "prior": 300000.0, "vat": 139500.0},
                                         {"name": "Boiler house", "cost": 200000.0, "deduction": None, "prior": None, "vat": 31000.0}],
         check_component="boiler HOUSE", check_capacity=500.0, check_ref_cost=1000000.0, check_ref_capacity=1000.0)
r = VP.compute(d)
check((r["value"], r["low"], r["high"]) == (1000000.0, 900000.0, 1100000.0), "value 1,000,000 with 900,000 to 1,100,000 at 10%")
check(r["vat"] == 170500.0 and r["additions"] == 800000.0, "VAT is totalled beside the value; additions are cost less last year's cost")
check(r["check"]["own"] == 400.0 and r["check"]["ref"] == 1000.0 and r["check"]["component"] == "Boiler house", "cross-check uses the named component")
odd = VP.compute(dict(VP.DEFAULT_DETAILS, components=[{"name": x, "cost": c} for x, c in (("a", 33.4), ("b", 33.4), ("c", 33.5))]))
check(odd["value"] == sum(x["value"] for x in odd["rows"]) == 100.0, "printed rows add up to the printed total")
check(VP.problems(dict(d, components=[])) and VP.problems(dict(d, low_pct=100.0)) and VP.problems(dict(d, check_component="Mill"))
      and VP.problems(dict(d, check_ref_cost=None)) and VP.problems(dict(d, components=[{"name": "x", "cost": 5.0, "deduction": 6.0}])), "unusable inputs are caught")
check(VP.problems(d) == [], "good inputs have no problems")
for bad in ("abc", "nan", "inf", "-5"):
    try:
        VP.number(bad); check(False, f"{bad} refused")
    except ValueError:
        check(True, f"{bad} refused")
check(VP.number("(1,200)", signed=True) == -1200.0, "brackets read as a minus in the sensitivities")

with app.app_context():
    mp = User(username="mp", name="Petros Piki", role="admin"); ptn = User(username="ptn", name="Other Partner", role="partner")
    stf = User(username="stf", name="Staff", role="staff")
    for u in (mp, ptn, stf): u.set_password("x")
    cl = Client(name="Example Works (Private) Limited")
    db.session.add_all([mp, ptn, stf, cl]); db.session.flush()
    eng = Engagement(client_id=cl.id, title="Audit 2026", type="Audit", period_end=date(2026, 11, 30))
    db.session.add(eng); db.session.flush()
    tb = TrialBalance(engagement_id=eng.id); db.session.add(tb); db.session.flush()
    for n, cat, cd, cc, pd in (("Kiln under construction", "ppe", 900000, 0, 300000), ("Accumulated depreciation - vehicles", "ppe", 0, 5000, 0),
                               ("Bank", "cash", 777, 0, 0)):
        db.session.add(TrialBalanceLine(trial_balance_id=tb.id, account_name=n, fs_category=cat, current_debit=cd, current_credit=cc, prior_debit=pd))
    db.session.commit()
    ids = dict(mp=mp.id, ptn=ptn.id, stf=stf.id, cl=cl.id, eng=eng.id)
admin, partner, staff = login(ids["mp"]), login(ids["ptn"]), login(ids["stf"])

# --- the form
check(b"Plant and equipment - cost approach" in admin.get("/valuations/new").data, "offered as a starting point")
check(staff.get("/valuations/new?template=plant").status_code == 403, "staff cannot write one")
body = admin.get("/valuations/new?template=plant").get_data(as_text=True)
check("Why other methods are not applicable" in body and "components_cost" in body and "Example Works (Private) Limited - Audit 2026" in body, "form has its tables and the trial balance list")
check('id="low_value"' not in body and "PSPA" not in body, "no typed low / adopted / high; signatory without PSPA Program")
check("components_cost" not in admin.get("/valuations/new?template=blank").get_data(as_text=True), "other certificates do not show the plant tables")
j = admin.get(f"/valuations/plant/trial-balance/{ids['eng']}").get_json()
check([c["name"] for c in j["components"]] == ["Kiln under construction"] and j["components"][0]["prior"] == 300000.0 and j["depreciation"] == -5000.0,
      "trial balance: plant accounts only, depreciation reported and not deducted")
check(staff.get(f"/valuations/plant/trial-balance/{ids['eng']}").status_code == 403, "staff cannot pull a trial balance this way")
check(partner.get(f"/valuations/plant/trial-balance/{ids['eng']}").status_code == 403, "nor can a partner who is not on the engagement")

# --- save
f = {k: ("" if v is None else v) for k, v in VD.PLANT_TEMPLATE.items()}
f.update(reference="NCA/DVC/2026/070", valuation_date="2026-11-30", certificate_date="2026-12-31", client_name="Example Works (Private) Limited",
         client_id=str(ids["cl"]), purpose="Reorganisation", low_pct="10", high_pct="10", unpaid="650,000", unpaid_note="Owed to two suppliers.",
         components_name=["Kiln", "Boiler house", ""], components_cost=["900,000", "200000", ""], components_deduction=["100,000", "", ""],
         components_prior=["300000", "", ""], components_vat=["139500", "31000", ""],
         exclusions_item=["Land"], exclusions_amount=["50000"], exclusions_why=["Valued separately"],
         methods_method=[m["method"] for m in VP.DEFAULT_METHODS], methods_needs=[m["needs"] for m in VP.DEFAULT_METHODS],
         methods_position=[m["position"] for m in VP.DEFAULT_METHODS], methods_conclusion=[m["conclusion"] for m in VP.DEFAULT_METHODS],
         check_component="Boiler house", check_capacity="500", check_unit="kW", check_ref_name="Published plant", check_ref_cost="1000000",
         check_ref_capacity="1000", check_comment="Costs may be missing.", sensitivities_item=["Missing invoice", "Appeal"],
         sensitivities_effect=["-250,000", ""], sensitivities_why=["No invoice seen", "Outcome unknown"], audit_use=VP.AUDIT_USE)
r = admin.post("/valuations/new?template=plant", data=dict(f, components_cost=["9x", "200000", ""]))
check(r.status_code == 200 and b"is not a usable number" in r.data and b"Boiler house" in r.data, "a bad figure is refused and the typed rows come back")
r = admin.post("/valuations/new?template=plant", data=f)
check(r.status_code == 302, f"saved ({r.status_code})")
with app.app_context():
    c = ValuationCertificate.query.filter_by(reference="NCA/DVC/2026/070").first(); cid = c.id
    check((c.low_value, c.adopted_value, c.high_value) == (900000.0, 1000000.0, 1100000.0), "worked-out figures are on the certificate")
    left = VD.unresolved(c)
    check(any("cost records available" in x for x in left) and any("also the auditor" in x for x in left), "placeholders inside the tables and the audit paragraph count")
r = admin.post(f"/sign/valuation/{cid}", follow_redirects=True)
check(b"placeholder(s) are still" in r.data, "cannot be signed with placeholders")

wanted = ["Value by component", "What the cost consists of", "Not included in the value", "Why other methods are not applicable",
          "Cross-check against a published plant cost", "Key judgements and sensitivities", "Use in an audit", "Opinion of value"]
page = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", admin.get(f"/valuations/{cid}").get_data(as_text=True)))
word = docx_text(admin.get(f"/valuations/{cid}/download/docx").data)
pdf = pdf_text(admin.get(f"/valuations/{cid}/download/pdf").data)
for name, text in (("screen", page), ("Word", word), ("PDF", pdf)):
    check(all(w in text for w in wanted), f"{name}: every section ({[w for w in wanted if w not in text]})")
    check("US$170,500" in text and "US$650,000" in text and "750,000" in text and "Not measured" in text and "40%" in text,
          f"{name}: VAT, unpaid amount, sensitivity result and cross-check")
check("also has an audit engagement" in page, "warns that the firm audits the client")

# --- complete, sign, change
clean = lambda v: [clean(x) for x in v] if isinstance(v, list) else re.sub(r"\[CONFIRM:[^\]]*\]", "Done.", v)
g = {k: clean(v) for k, v in f.items()}
admin.post(f"/valuations/{cid}/edit", data=g)
check(b"now carries the Managing Partner" in admin.post(f"/sign/valuation/{cid}", follow_redirects=True).data, "signed once complete")
admin.post(f"/valuations/{cid}/edit", data=g)
with app.app_context():
    check(brand.signature_valid(ValuationCertificate.query.get(cid)), "re-saving unchanged keeps the signature")
r = admin.post(f"/valuations/{cid}/edit", data=dict(g, components_name=["Kiln", "", ""], components_cost=["900000", "1", ""]))
check(r.status_code == 200 and b"needs a name" in r.data, "a refused edit says why")
with app.app_context():
    check(brand.signature_valid(ValuationCertificate.query.get(cid)), "and saves nothing")
r = admin.post(f"/valuations/{cid}/edit", data=dict(g, components_vat=["1", "31000", ""]), follow_redirects=True)
check(b"signature was dropped" in r.data, "changing only a component's VAT drops the signature")
with app.app_context():
    old = ValuationCertificate(reference="X", currency="USD", adopted_value=5.0, valuation_date=date(2026, 1, 1))
    import hashlib
    parts = [old.reference, old.valuation_date, None, "USD", None, None, 5.0, None] + [None] * len(VD.TEXT_FIELDS)
    check(brand.content_key(old) == hashlib.sha1("|".join(str(x or "") for x in parts).encode()).hexdigest(), "ordinary certificates keep their signature fingerprint")

print("\nFAILED:" if fails else "\nALL PASSED", fails if fails else "")
sys.exit(1 if fails else 0)
