"""Plant and equipment valuations on the cost approach (the "Plant and equipment" starting point in Valuations).

Built for plant under construction or newly installed, where the value can be traced to named assets and cost records. The person types the
components (cost excluding input VAT, any deduction for wear or obsolescence, last year's cost, the input VAT), and this module works out the
adopted value, the low and high values from the range percentages, the share of each component, the movement since the last year end, a cost per
unit of capacity cross-check, and what each sensitivity would do to the value. Nothing worked out is typed a second time, so the tables and the
wording cannot disagree.

The value is of the plant only: liabilities are never deducted here, and input VAT is shown beside the value, never inside it. To carry the
plant into a company value, bring the certificate into a Valuation Model as a component and enter the cash and debt there.

Everything is kept as JSON on ValuationCertificate.details_json. Pure Python (no Flask / database).
"""
import json
import math

KIND = "plant"
MAX_ROWS = 60

# (key, column heading, is a number) for every repeating table on the form
TABLES = {
    "components": [("name", "Component", False), ("cost", "Cost, excluding input VAT", True), ("deduction", "Less wear / obsolescence", True),
                   ("prior", "Cost at last year end", True), ("vat", "Input VAT (not in the value)", True)],
    "exclusions": [("item", "Not included in the value", False), ("amount", "Amount (optional)", True), ("why", "Why it is left out", False)],
    "methods": [("method", "Method", False), ("needs", "What it needs", False), ("position", "The position here", False),
                ("conclusion", "Conclusion", False)],
    "sensitivities": [("item", "Matter", False), ("effect", "Effect on the value (+ or -)", True), ("why", "Explanation", False)],
}
NAME_OF = {"components": "name", "exclusions": "item", "methods": "method", "sensitivities": "item"}
SCALARS_NUM = ("low_pct", "high_pct", "unpaid", "check_capacity", "check_ref_cost", "check_ref_capacity")
SCALARS_TEXT = ("check_component", "check_unit", "check_ref_name", "check_comment", "unpaid_note", "audit_use")

DEFAULT_METHODS = [
    {"method": "Discounted cash flow (DCF)", "needs": "Capacity, output, selling price, operating cost, cost to complete, tax, timing and a discount rate",
     "position": "[CONFIRM: which of these are not yet documented]", "conclusion": "Not applicable yet"},
    {"method": "Income capitalisation", "needs": "Stable, maintainable income", "position": "No income: the plant is not commissioned",
     "conclusion": "Not applicable"},
    {"method": "Market comparison", "needs": "Sales of similar part-built plants", "position": "[CONFIRM: what search was made and what it found]",
     "conclusion": "Not applicable"},
    {"method": "Liquidation (forced sale) basis", "needs": "Evidence of a forced sale", "position": "Construction is continuing",
     "conclusion": "Not applicable"},
    {"method": "Cost approach", "needs": "Current cost of each asset", "position": "[CONFIRM: the cost records available and whether they agree with the accounts]",
     "conclusion": "Adopted"},
]
DEFAULT_EXCLUSIONS = [
    {"item": "The company and its shares", "amount": None, "why": "This is a value of the plant only"},
    {"item": "Liabilities", "amount": None, "why": "Not deducted from the value"},
    {"item": "Land, licences and permits", "amount": None, "why": "[CONFIRM: not valued, or valued separately]"},
]
AUDIT_USE = ("[CONFIRM: whether Neverlank is also the auditor. If it is, keep the next sentences; if not, replace this paragraph.] The cost approach "
             "starts from the client's own cost records. This report therefore does not independently confirm the carrying amount of the plant, and it "
             "is not an audit opinion. The audit file needs separate evidence: supplier confirmations, customs entries, inspection and an engineer's "
             "report.")

DEFAULT_DETAILS = {
    "kind": KIND, "low_pct": 10.0, "high_pct": 10.0, "unpaid": None, "unpaid_note": "",
    "components": [], "exclusions": DEFAULT_EXCLUSIONS, "methods": DEFAULT_METHODS, "sensitivities": [],
    "check_component": "", "check_capacity": None, "check_unit": "kW", "check_ref_name": "", "check_ref_cost": None, "check_ref_capacity": None,
    "check_comment": "", "audit_use": AUDIT_USE,
}

TEMPLATE = {
    "certificate_title": "Plant and Equipment Valuation Report",
    "client_name": "",
    "intro": ("[CONFIRM: one or two sentences on what is being built, where, and how far it has got.] The plant and equipment is valued on a cost "
              "approach, net of input VAT."),
    "subject_asset": "[CONFIRM: the plant and equipment, its owner and where it stands]",
    "title_reference": "[CONFIRM: what evidence of ownership was seen]",
    "asset_stage": "Under construction, not commissioned",
    "purpose": "",
    "basis_of_value": ("Market value: the estimated amount for which an asset should exchange between a willing buyer and a willing seller in an "
                       "arm's length transaction, after proper marketing, where the parties had each acted knowledgeably, prudently and without "
                       "compulsion. Premise: construction continues to completion and the plant is used where it stands"),
    "valuation_type": ("Desktop valuation, prepared with regard to the International Valuation Standards (IVS 103 on valuation approaches and "
                       "IVS 300 on plant, equipment and infrastructure). No site inspection and no engineer's report"),
    "currency": "USD", "area_ha": None, "low_value": None, "adopted_value": None, "high_value": None, "asset_noun": "plant and equipment",
    "range_note": ("This is a value of the plant and equipment only. It is not a value of the company or its shares, and no liabilities have been "
                   "deducted. The width of the range is our judgement, not a market observation."),
    "approach": ("The plant is valued at what it would cost a buyer today to acquire the same equipment and bring it to the same condition and "
                 "place.\n\n"
                 "- **New and unfinished.** [CONFIRM: when the cost was incurred, and whether price indexation is needed]\n"
                 "- **No income yet.** The plant is not commissioned, so its value cannot be read from earnings.\n"
                 "- **Traceable.** The figure can be traced to named assets, suppliers and import records.\n\n"
                 "**Wear and obsolescence.** No deduction is made for physical wear where the plant has not operated. Functional and economic "
                 "obsolescence, meaning a plant that is badly specified or cannot earn a return on its cost, could not be tested. Either would "
                 "reduce the value.\n\n"
                 "**When to update.** Once capacity, selling price, supply contracts and cost to complete are documented, a discounted cash flow "
                 "should become the primary method and this report should be updated."),
    "assumptions": ("This valuation holds only on the following assumptions and conditions.\n\n"
                    "- **Existence and ownership.** The equipment exists, is on site or in transit to it, belongs to the client and is free of "
                    "charges. This was not verified.\n"
                    "- **Completion.** The client can lawfully occupy the site, will hold the licences and approvals it needs, and will have the "
                    "funds to complete construction.\n"
                    "- **Prices paid.** Recorded cost is assumed to be a market price. Equipment bought from or through related parties may "
                    "include a mark-up or a discount, and should be checked against the manufacturers' invoices.\n"
                    "- **Information supplied.** [CONFIRM: the records relied on without verification]\n"
                    "- **Not a technical report.** This is not an engineering survey, a feasibility study, a fairness opinion, an insurance "
                    "valuation or a valuation of the company or its shares.\n"
                    "- **Reliance and currency.** It is for the client and the stated purpose only, and should be revisited if material "
                    "information emerges or after six months."),
    "certification": ("I certify that this valuation was prepared on the information and assumptions stated above, and that the conclusion is my "
                      "opinion of the market value of the plant and equipment, net of input VAT, at the valuation date. [CONFIRM: I have no "
                      "interest in the subject assets - signatory to confirm] [CONFIRM: state whether Neverlank Chartered Accountants is also the "
                      "auditor of the client]"),
    "sources_heading": "Public reports, not independently verified, plus documents supplied by the client:",
    "sources": "",
}


# --------------------------------------------------------------------------------------------- reading and writing

def load(cert):
    """The plant details of a certificate, or None when it is an ordinary certificate."""
    raw = getattr(cert, "details_json", None)
    if not raw:
        return None
    try:
        d = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(d, dict) or d.get("kind") != KIND:
        return None
    out = json.loads(json.dumps(DEFAULT_DETAILS))
    out.update(d)
    return out


def dump(details):
    return json.dumps(details, sort_keys=True)


def number(value, signed=False):
    """A typed amount -> float or None. Raises ValueError for text, for a negative where it makes no sense, and for nan / inf."""
    text = str(value or "").replace(",", "").replace(" ", "").replace("\u2212", "-").strip()
    if not text:
        return None
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    v = float(text)
    if not math.isfinite(v) or (v < 0 and not signed):
        raise ValueError(value)
    return v


def read_form(form):
    """(details, error) from the posted form. Row fields are posted as <table>_<key> lists; wholly blank rows are dropped."""
    d = {"kind": KIND}
    labels = {"low_pct": "Range below", "high_pct": "Range above", "unpaid": "Amount still unpaid", "check_capacity": "Capacity",
              "check_ref_cost": "Comparison cost", "check_ref_capacity": "Comparison capacity"}
    for k in SCALARS_NUM:
        try:
            d[k] = number(form.get(k))
        except ValueError:
            return d, f"{labels[k]}: '{form.get(k)}' is not a usable number."
    for k in SCALARS_TEXT:
        d[k] = (form.get(k) or "").strip()
    d["low_pct"] = 0.0 if d["low_pct"] is None else d["low_pct"]
    d["high_pct"] = 0.0 if d["high_pct"] is None else d["high_pct"]
    for table, cols in TABLES.items():
        lists = {k: form.getlist(f"{table}_{k}") for k, _h, _n in cols}
        rows = []
        for i in range(min(MAX_ROWS, max([len(v) for v in lists.values()] + [0]))):
            raw = {k: (v[i] if i < len(v) else "").strip() for k, v in lists.items()}
            if not any(raw.values()):
                continue
            row = {}
            for k, head, is_num in cols:
                if is_num:
                    try:
                        row[k] = number(raw[k], signed=(table == "sensitivities"))
                    except ValueError:
                        d[table] = rows
                        return d, f"{raw[NAME_OF[table]] or 'Row ' + str(i + 1)}: '{raw[k]}' is not a usable number for \"{head}\"."
                else:
                    row[k] = raw[k]
            rows.append(row)
        d[table] = rows
    return d, None


# --------------------------------------------------------------------------------------------- the arithmetic

def _whole(v):
    """Round half up to whole units (the report is printed in whole units, so the printed rows must add up)."""
    return float(math.floor(v + 0.5))


def compute(details):
    """Every worked-out figure. Component values are rounded to whole units first, so each printed column adds to its printed total."""
    lo_k, hi_k = 1 - (details.get("low_pct") or 0) / 100.0, 1 + (details.get("high_pct") or 0) / 100.0
    rows = []
    for c in details.get("components") or []:
        cost, ded = _whole(c.get("cost") or 0), _whole(c.get("deduction") or 0)
        value = cost - ded
        rows.append({"name": c.get("name") or "", "cost": cost, "deduction": ded, "value": value, "low": _whole(value * lo_k),
                     "high": _whole(value * hi_k), "prior": c.get("prior"), "vat": c.get("vat")})
    out = {"rows": rows}
    for k in ("cost", "deduction", "value", "low", "high"):
        out[k] = sum(r[k] for r in rows)
    for r in rows:
        r["share"] = r["value"] / out["value"] if out["value"] else 0.0
    out["has_prior"] = any(r["prior"] is not None for r in rows)
    out["prior"] = sum(_whole(r["prior"] or 0) for r in rows)
    out["additions"] = out["cost"] - out["prior"]
    out["vat"] = sum(_whole(r["vat"] or 0) for r in rows)
    out["check"] = crosscheck(details, out)
    return out


def crosscheck(details, res):
    """Cost per unit of capacity against a published plant, or None when the inputs are not all there."""
    cap, rc, rk = details.get("check_capacity"), details.get("check_ref_cost"), details.get("check_ref_capacity")
    if not (cap and rc and rk):
        return None
    name = (details.get("check_component") or "").strip()
    match = [r for r in res["rows"] if r["name"].strip().lower() == name.lower()] if name else []
    cost = sum(r["cost"] for r in match) if match else res["cost"]
    if not cost:
        return None
    own, ref = cost / cap, rc / rk
    return {"component": match[0]["name"] if match else "the plant and equipment", "cost": cost, "capacity": cap, "unit": details.get("check_unit") or "unit",
            "own": own, "ref": ref, "ref_name": details.get("check_ref_name") or "the comparison plant", "ref_cost": rc, "ref_capacity": rk,
            "ratio": own / ref}


def problems(details):
    """Why the plant figures cannot be used, or []."""
    out = []
    comps = details.get("components") or []
    if not comps:
        return ["Enter at least one component with its cost."]
    for i, c in enumerate(comps, start=1):
        label = c.get("name") or f"Component {i}"
        if not c.get("name"):
            out.append(f"Component {i} needs a name.")
        if c.get("cost") is None:
            out.append(f"{label} needs a cost.")
        elif (c.get("deduction") or 0) > c["cost"]:
            out.append(f"{label}: the deduction is more than the cost.")
    if (details.get("low_pct") or 0) >= 100:
        out.append("The range below the adopted value must be less than 100%.")
    name = (details.get("check_component") or "").strip().lower()
    if name and name not in [(c.get("name") or "").strip().lower() for c in comps]:
        out.append("The cross-check names a component that is not in the table.")
    given = [details.get(k) for k in ("check_capacity", "check_ref_cost", "check_ref_capacity")]
    if any(given) and not all(given):
        out.append("The cross-check needs the capacity, the comparison cost and the comparison capacity, or none of them.")
    if not out and compute(details)["value"] <= 0:
        out.append("The adopted value is nil. Enter the cost of the components.")
    return out


def apply_figures(cert, details):
    """Put the worked-out low / adopted / high on the certificate, so the list, the conclusion and the valuation model all use them."""
    res = compute(details)
    cert.adopted_value = res["value"]
    has_range = bool(details.get("low_pct") or details.get("high_pct"))
    cert.low_value = res["low"] if has_range else None
    cert.high_value = res["high"] if has_range else None
    cert.area_ha = None
    cert.details_json = dump(details)


def texts(details):
    """Every piece of text in the details (searched for [CONFIRM: ...] placeholders)."""
    out = [details.get(k) or "" for k in SCALARS_TEXT]
    for table, cols in TABLES.items():
        for row in details.get(table) or []:
            out += [row.get(k) or "" for k, _h, is_num in cols if not is_num]
    return out


# --------------------------------------------------------------------------------------------- the report sections

def _n(v):
    if v is None:
        return "\u2014"
    return f"({abs(v):,.0f})" if v < 0 else f"{v:,.0f}"


def _pct(v):
    return f"{v:g}%"


def _table(head, rows, widths, numeric=(), total=False, mark=None):
    return {"head": head, "rows": rows, "widths": widths, "numeric": set(numeric), "total": total, "mark": mark}


def sections(cert, details, prefix):
    """The extra sections, as [{"slot", "title", "paras", "table", "after"}]. slot is "value" (after the conclusion), "approach" (after the approach)
    or "use" (after the assumptions). Paragraphs use the same **bold** and [CONFIRM: ...] conventions as the rest of the certificate."""
    res, cur = compute(details), prefix.strip()
    m = lambda v: f"{'-' if v < 0 else ''}{prefix}{abs(v):,.0f}"
    out = []

    rows = [[r["name"], _n(r["low"]), _n(r["value"]), _n(r["high"])] for r in res["rows"]]
    rows.append(["Plant and equipment", _n(res["low"]), _n(res["value"]), _n(res["high"])])
    after = []
    if cert.low_value is not None:
        lo, hi = details.get("low_pct") or 0, details.get("high_pct") or 0
        after.append((f"The range takes {_pct(lo)} either side of the adopted value." if lo == hi else
                      f"The range takes {_pct(lo)} below and {_pct(hi)} above the adopted value.") +
                     f" Each 1% change in cost moves the value by about {m(res['value'] / 100)}.")
        table = _table([f"{cur}, net of input VAT", "Low", "Adopted", "High"], rows, (0.46, 0.18, 0.18, 0.18), (1, 2, 3), total=True)
    else:
        table = _table([f"{cur}, net of input VAT", "Adopted"], [[r[0], r[2]] for r in rows], (0.7, 0.3), (1,), total=True)
    out.append({"slot": "value", "title": "Value by component", "paras": [], "table": table, "after": after})

    ded = bool(res["deduction"])
    head = ["Component", "Cost"] + (["Less wear / obsolescence", "Value"] if ded else []) + ["% of total"]
    rows = [[r["name"], _n(r["cost"])] + ([_n(-r["deduction"]) if r["deduction"] else "\u2014", _n(r["value"])] if ded else []) + [f"{r['share']:.1%}"]
            for r in res["rows"]]
    rows.append(["Plant and equipment", _n(res["cost"])] + ([_n(-res["deduction"]), _n(res["value"])] if ded else []) + ["100.0%"])
    after = []
    if res["has_prior"]:
        after.append(f"**Change since the last year end.** Cost was {m(res['prior'])} at the last year end. A net "
                     f"{'increase' if res['additions'] >= 0 else 'decrease'} of {m(abs(res['additions']))} brought it to {m(res['cost'])}.")
    if res["vat"]:
        after.append(f"**Input VAT.** Input VAT of {m(res['vat'])} on the plant is recorded separately and is excluded from the value. The client expects "
                     "ZIMRA to refund it. The claim was not tested. If it is refused, the loss falls on the client and does not add to the value of the plant.")
    if details.get("unpaid"):
        after.append(f"**Amounts still owed.** {m(details['unpaid'])} of the cost was unpaid at the valuation date. The value does not deduct it. Anyone "
                     "acquiring the plant should confirm that title has passed and that no creditor has a claim over it."
                     + (f" {details['unpaid_note']}" if details.get("unpaid_note") else ""))
    widths = (0.40, 0.16, 0.18, 0.14, 0.12) if ded else (0.60, 0.22, 0.18)
    out.append({"slot": "value", "title": "What the cost consists of", "paras": [], "after": after,
                "table": _table(head, rows, widths, range(1, len(head)), total=True)})

    ex = details.get("exclusions") or []
    if ex:
        amounts = any(e.get("amount") is not None for e in ex)
        rows = [[e["item"]] + ([_n(e.get("amount"))] if amounts else []) + [e.get("why") or ""] for e in ex]
        out.append({"slot": "value", "title": "Not included in the value", "paras": [], "after": [], "table": _table(
            ["Item"] + ([cur] if amounts else []) + ["Reason"], rows, (0.36, 0.18, 0.46) if amounts else (0.4, 0.6), (1,) if amounts else ())})

    me = details.get("methods") or []
    if me:
        mark = next((i for i, x in enumerate(me) if (x.get("conclusion") or "").strip().lower().startswith("adopted")), None)
        out.append({"slot": "approach", "title": "Why other methods are not applicable", "paras": [], "after": [], "table": _table(
            ["Method", "What it needs", "The position here", "Conclusion"],
            [[x["method"], x.get("needs") or "", x.get("position") or "", x.get("conclusion") or ""] for x in me], (0.2, 0.28, 0.34, 0.18), mark=mark)})

    ck = res["check"]
    if ck:
        u = ck["unit"]
        out.append({"slot": "approach", "title": "Cross-check against a published plant cost", "paras": [], "table": _table(
            ["", f"Cost ({cur})", f"Capacity ({u})", f"{cur} per {u}"],
            [[ck["component"][:1].upper() + ck["component"][1:], _n(ck["cost"]), _n(ck["capacity"]), _n(ck["own"])],
             [ck["ref_name"], _n(ck["ref_cost"]), _n(ck["ref_capacity"]), _n(ck["ref"])]], (0.4, 0.22, 0.18, 0.2), (1, 2, 3)),
            "after": [f"The recorded cost per {u} is {ck['ratio']:.0%} of the comparison. This is a test of whether the result is reasonable, not a "
                      "second valuation." + (f" {details['check_comment']}" if details.get("check_comment") else "")]})

    se = details.get("sensitivities") or []
    if se:
        rows = [[s["item"], _n(s.get("effect")) if s.get("effect") is not None else "Not measured",
                 _n(res["value"] + s["effect"]) if s.get("effect") is not None else "\u2014", s.get("why") or ""] for s in se]
        out.append({"slot": "approach", "title": "Key judgements and sensitivities", "paras": ["Each matter is shown on its own, not added to the others."],
                    "after": [], "table": _table(["Matter", f"Effect ({cur})", f"Value would be ({cur})", "Explanation"], rows, (0.27, 0.15, 0.18, 0.4), (1, 2))})

    if details.get("audit_use"):
        out.append({"slot": "use", "title": "Use in an audit", "paras": [details["audit_use"]], "after": [], "table": None})
    return out


# --------------------------------------------------------------------------------------------- from the trial balance

def components_from_tb(lines):
    """Component rows from a trial balance's property, plant and equipment accounts: cost accounts become components, accumulated depreciation is
    returned separately because book depreciation is not a measure of obsolescence and must not be deducted without thought."""
    comps, contra = [], 0.0
    for ln in lines:
        if ln.fs_category != "ppe":
            continue
        cur = (ln.current_debit or 0) - (ln.current_credit or 0)
        pri = (ln.prior_debit or 0) - (ln.prior_credit or 0)
        if "depreciation" in (ln.account_name or "").lower() or cur < 0:
            contra += cur
            continue
        if cur <= 0:
            continue
        comps.append({"name": ln.account_name, "cost": round(cur, 2), "deduction": None, "prior": round(max(pri, 0), 2), "vat": None})
    return comps[:MAX_ROWS], round(contra, 2)
