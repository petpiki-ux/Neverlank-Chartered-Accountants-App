"""The Going concern note, drafted from the statements.

`build_default(engagement, statements)` returns the note's text (plain paragraphs, with a [bracketed prompt] wherever the preparer has to say
something the app cannot know). It looks at the year's result, net current assets or liabilities, equity and cash from operating activities
in the built statements: with none of the usual warning signs it drafts the "prepared on a going concern basis" wording with the figures the
directors considered; with any of them it drafts the material uncertainty wording with the figures filled in. It is a draft for the preparer
and the directors to settle - whether a material uncertainty really exists is a judgement the app cannot make."""
import client_notes

CA_CODES = ["inventories", "trade_receivables", "other_current_assets", "cash"]
CL_CODES = ["trade_payables", "short_term_borrowings", "current_tax_payable", "short_term_provisions", "other_current_liabilities"]

BASIS = ("The financial statements have been prepared on a going concern basis, which assumes that the Company will continue in operation for "
         "the foreseeable future and be able to realise its assets and discharge its liabilities in the normal course of business.")
STANDARD = BASIS + (" [Describe the directors' assessment of the Company's ability to continue as a going concern for at least 12 months from the "
                    "reporting date, or delete this prompt.]")


def _cur(x):
    if isinstance(x, dict):
        x = x.get("current")
    return float(x or 0.0)


def _amount(code, n):
    n = abs(round(n))
    return f"{code} {n:,.0f}"


def _date_text(d):
    return f"{d.day} {d.strftime('%B %Y')}" if d else "[reporting date]"


def indicators(statements):
    """The warning signs found in the statements: {"loss", "ncl" (net current liabilities), "net_liabilities", "cash_outflow"} -> amount, for
    the ones present."""
    found = {}
    pl, sfp, cf = statements.get("pl") or {}, statements.get("sfp") or {}, statements.get("cf") or {}
    profit = _cur(pl.get("profit_for_year"))
    if profit < -0.5:
        found["loss"] = profit
    ca, cl = _cur(sfp.get("ca_total")), _cur(sfp.get("cl_total"))
    if cl - ca > 0.5:
        found["ncl"] = ca - cl
    eq = _cur(sfp.get("total_equity"))
    if eq < -0.5:
        found["net_liabilities"] = eq
    op = _cur(cf.get("net_operating"))
    if op < -0.5:
        found["cash_outflow"] = op
    return found


def build_default(engagement, statements):
    client = engagement.client
    ccy = client_notes.currency_of(client)
    when = _date_text(getattr(engagement, "period_end", None))
    found = indicators(statements)
    if not found:
        pl, sfp, cf = statements.get("pl") or {}, statements.get("sfp") or {}, statements.get("cf") or {}
        profit = _cur(pl.get("profit_for_year"))
        nca = _cur(sfp.get("ca_total")) - _cur(sfp.get("cl_total"))
        op = _cur(cf.get("net_operating"))
        facts = [f"{'a profit' if profit >= 0 else 'a loss'} for the year of {_amount(ccy, profit)}",
                 f"{'net current assets' if nca >= 0 else 'net current liabilities'} of {_amount(ccy, nca)}",
                 f"{'net cash generated from' if op >= 0 else 'net cash used in'} operating activities of {_amount(ccy, op)}"]
        return "\n".join([
            BASIS,
            f"In assessing this, the directors considered the Company's results, financial position and cash flows for the year ended {when}: "
            f"{facts[0]}, {facts[1]} and {facts[2]}. [Confirm that no events or conditions were identified that may cast significant doubt on the "
            "Company's ability to continue as a going concern, or describe them.]",
        ])
    parts = []
    if "loss" in found:
        parts.append(f"a net loss of {_amount(ccy, found['loss'])}")
    if "ncl" in found:
        parts.append(f"net current liabilities of {_amount(ccy, found['ncl'])}")
    if "net_liabilities" in found:
        parts.append(f"net liabilities of {_amount(ccy, found['net_liabilities'])}")
    if "cash_outflow" in found:
        parts.append(f"an operating cash outflow of {_amount(ccy, found['cash_outflow'])}")
    listed = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return "\n".join([
        BASIS,
        f"As at {when}, the Company recorded {listed}, and [list the specific pressures, e.g. overdue tax or supplier balances, covenant waivers or "
        "facility renewals]. These events or conditions indicate that a material uncertainty exists that may cast significant doubt on the Company's "
        "ability to continue as a going concern.",
        f"Management has assessed the Company's prospects for at least 12 months from [reporting / approval date] using cash flow forecasts and "
        "mitigating plans, including [e.g. shareholder or parent support letters, debt restructuring, cost controls or confirmed contracts]. While the "
        "directors believe these plans are achievable, their outcome depends on factors outside the Company's direct control; accordingly, no "
        "adjustments have been made to the carrying amounts or classification of assets and liabilities that might be necessary if the going concern "
        "basis were inappropriate.",
        "[If management's plans resolve the doubt, replace the material uncertainty paragraph above with a description of the conditions and the plans "
        "that address them. If the going concern basis is not appropriate, this note must be rewritten.]",
    ])
