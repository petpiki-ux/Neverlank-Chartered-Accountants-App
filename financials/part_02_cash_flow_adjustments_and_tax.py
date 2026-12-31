"""financials, part 2 of 3.  Holds: functions and constants.

See __init__.py: all parts share one set of names, exactly as the single file financials.py did."""

def build_cash_flow(totals, pl, method="indirect", noncash=None):
    """`method` ("indirect", the default, or "direct" - see
    models.CASH_FLOW_METHODS) controls only how the OPERATING activities
    section is presented, per IAS 7.18: the indirect method reconciles
    profit before tax to operating cash flow through non-cash and working
    capital adjustments; the direct method instead shows the gross cash
    receipts from customers and cash payments to suppliers/employees
    directly. Investing and financing activities - and every subtotal from
    "Cash generated from operations" down to the closing cash balance - are
    IDENTICAL either way: IAS 7 requires both methods to arrive at exactly
    the same net cash from operating activities, and the direct-method
    figures below are deliberately built (see the algebra in the comments)
    to net to that same "Cash generated from operations" figure rather than
    being a separate, potentially-inconsistent calculation."""
    t = totals
    # `noncash`: movements that changed the balance sheet without any cash (a revaluation of property, plant and equipment, with the
    # deferred tax on its surplus, see revaluation_noncash()): {"ppe": the revaluation's effect on PPE, "dtl": the deferred tax charged to OCI}.
    # They are taken out of the investing movement and out of the deferred tax add-back, so closing cash still agrees to the balance sheet.
    noncash = noncash or {}
    nc_ppe, nc_dtl = float(noncash.get("ppe") or 0.0), float(noncash.get("dtl") or 0.0)
    # Non-cash valuation movements on the OTHER non-current asset lines too (mining rights, investment property ...), by category code.
    nc_assets = {c: float(v or 0.0) for c, v in (noncash.get("assets") or {}).items() if c != "ppe"}
    nc_pl = float(noncash.get("pl") or 0.0)        # the revaluation's gain (loss) in profit or loss: not cash, so taken back out of operating cash flow

    # Property, plant and equipment bought on credit and still unpaid (or paid for by someone else and owed to them): no cash left the entity, so
    # IAS 7.43 keeps it out of the cash flow. It is taken out of the investing outflow and out of the movement in payables by the same amount,
    # so closing cash is unchanged.
    credit_ppe = float(noncash.get("ppe_credit") or 0.0)

    def move(code):
        return t[code]["current"] - t[code]["prior"] - (credit_ppe if code in ("ppe", "trade_payables") else 0.0)

    dep = t["depreciation_amortisation"]["current"]
    prov_move = move("long_term_provisions")
    dtl_move = move("deferred_tax_liability") - nc_dtl
    dta_move = move("deferred_tax_asset")
    finance_costs = pl["finance_costs"]["current"]
    pbt = pl["profit_before_tax"]["current"]

    # Note: depreciation and amortisation is NOT added back here. Investing
    # activities below are approximated as the net movement in each
    # non-current asset's carrying value (additions less depreciation less
    # disposals, netted) rather than gross additions/disposals separately -
    # that net movement already absorbs the depreciation charge, so adding
    # it back here too would double-count it. It's shown as a memo line
    # only, for information/tie-back to the fixed asset register.
    memo_rows = [_row("Depreciation and amortisation for the year (memo only - see note)", dep, memo=True)]
    adjustments = [
        _row("Profit before tax", pbt),
        _row("Finance costs", finance_costs),
        _row("Movement in long-term provisions", prov_move),
        _row("Movement in deferred tax", dtl_move - dta_move),
    ]
    if abs(nc_pl) >= 0.5:
        adjustments.append(_row("Revaluation (gain)/loss on non-current assets, not a cash flow" if nc_assets else "Revaluation (gain)/loss on property, plant and equipment, not a cash flow", -nc_pl))
    op_before_wc = pbt + finance_costs + prov_move + dtl_move - dta_move - nc_pl

    wc_rows = [
        _row("(Increase)/decrease in inventories", -move("inventories")),
        _row("(Increase)/decrease in trade and other receivables", -move("trade_receivables")),
        _row("(Increase)/decrease in other current assets", -move("other_current_assets")),
        _row("Increase/(decrease) in trade and other payables", move("trade_payables")),
        _row("Increase/(decrease) in short-term provisions", move("short_term_provisions")),
        _row("Increase/(decrease) in other current liabilities", move("other_current_liabilities")),
    ]
    cash_from_ops = op_before_wc + sum(r["current"] for r in wc_rows)

    finance_costs_paid = -finance_costs
    tax_paid = -(t["current_tax_payable"]["prior"] + pl["income_tax_expense"]["current"] - t["current_tax_payable"]["current"])

    if method == "direct":
        # Cash received from customers = revenue, adjusted for the same
        # movement in trade receivables the indirect method uses.
        receipts_customers = t["revenue"]["current"] - move("trade_receivables")
        # Other income is taken as received in cash as-is (no separate
        # receivable category to adjust it against at this level of detail).
        other_income_received = t["other_income"]["current"]
        # Everything else that feeds "cash generated from operations" -
        # cost of sales, distribution/admin/other expenses (including the
        # non-cash depreciation & amortisation charge, consistent with how
        # the indirect method above also nets it into operating rather than
        # adding it back - see the note on investing activities), plus every
        # remaining working-capital and non-cash movement the indirect
        # method uses - is bundled into one "paid to suppliers and
        # employees" figure. This is deliberately the plug that makes
        # receipts_customers + other_income_received + paid_suppliers
        # algebraically equal cash_from_ops above, term for term - the two
        # methods cannot disagree on "Cash generated from operations".
        paid_suppliers = (
            -(t["cost_of_sales"]["current"] + t["distribution_costs"]["current"]
              + t["admin_expenses"]["current"] + t["depreciation_amortisation"]["current"]
              + t["other_expenses"]["current"])
            - move("inventories") - move("other_current_assets")
            + move("trade_payables") + move("short_term_provisions") + move("other_current_liabilities")
            + prov_move + dtl_move - dta_move - nc_pl
        )
        operating_rows = [
            _row("Cash received from customers", receipts_customers, category="revenue"),
            _row("Other income received", other_income_received, category="other_income"),
            _row("Cash paid to suppliers and employees", paid_suppliers),
            _row("Cash generated from operations", receipts_customers + other_income_received + paid_suppliers, bold=True),
            _row("Finance costs paid", finance_costs_paid),
            _row("Income tax paid", tax_paid),
        ]
    else:
        operating_rows = (
            adjustments
            + memo_rows
            + [_row("Operating cash flow before working capital changes", op_before_wc, bold=True)]
            + wc_rows
            + [_row("Cash generated from operations", cash_from_ops, bold=True)]
            + [_row("Finance costs paid", finance_costs_paid), _row("Income tax paid", tax_paid)]
        )
    net_operating = cash_from_ops + finance_costs_paid + tax_paid

    investing_codes = ["ppe", "intangible_assets", "investment_property", "long_term_investments", "other_noncurrent_assets"]
    investing_rows = [_row(f"Net movement in {category_label(c).lower()}", -(move(c) - (nc_ppe if c == "ppe" else nc_assets.get(c, 0.0))), category=c) for c in investing_codes]
    net_investing = sum(r["current"] for r in investing_rows)

    shares_move = move("share_capital") + move("share_premium")
    borrowings_move = move("long_term_borrowings") + move("short_term_borrowings")
    dividends_paid = -t["dividends_paid"]["current"]
    # Movement in reserves other than the year's OCI (and other than a valuation or a transfer to retained earnings): a journal posted to the reserve
    # account, e.g. a loan taken against the reserve or a finance cost credited to it. It is a real movement, so it is shown here; without it
    # the borrowings or the profit it was posted against would move the cash flow with nothing on the other side and closing cash would not tie.
    # (Only for the statements built from the trial balance and its journals - build_all_statements passes "reserve_excluded"; the prior-year
    # comparative cash flow built from last year's figures (cf_prior.py) has no journals and is unchanged.)
    reserve_other = (move("other_reserves") - move("oci_items") - float(noncash.get("reserve_excluded") or 0.0)) if "reserve_excluded" in noncash else 0.0
    financing_rows = [
        _row("Proceeds from shares issued", shares_move, category=["share_capital", "share_premium"]),
        _row("Proceeds from/(repayment of) borrowings", borrowings_move, category=["long_term_borrowings", "short_term_borrowings"]),
        _row("Dividends paid", dividends_paid, category="dividends_paid"),
    ]
    if abs(reserve_other) >= 0.5:
        financing_rows.append(_row("Movement in reserves (journals posted to the reserve; see the equity statement)", reserve_other, category="other_reserves"))
    net_financing = shares_move + borrowings_move + dividends_paid + (reserve_other if abs(reserve_other) >= 0.5 else 0.0)

    net_movement = net_operating + net_investing + net_financing
    cash_open = t["cash"]["prior"]
    cash_close_computed = cash_open + net_movement
    cash_close_actual = t["cash"]["current"]

    return {
        "method": method,
        # operating_rows deliberately isn't nil-filtered: it's a fixed
        # reconciliation format (adjustments, subtotals, working capital
        # movements, or - under the direct method - a fixed set of
        # receipts/payments lines), not a list of trial balance accounts, so
        # every line stays for the reconciliation to read correctly start to
        # finish.
        "operating_rows": operating_rows, "net_operating": net_operating,
        "investing_rows": _filter_nil_rows(investing_rows + (
            [_row("Non-cash: revaluation of property, plant and equipment (not a cash flow; see the property, plant and equipment note)", nc_ppe, memo=True)]
            if abs(nc_ppe) >= 0.5 else [])
            + [_row(f"Non-cash: valuation of {category_label(c).lower()} (not a cash flow; see the notes)", v, memo=True)
               for c, v in nc_assets.items() if abs(v) >= 0.5]), "net_investing": net_investing,
        "financing_rows": _filter_nil_rows(financing_rows), "net_financing": net_financing,
        "net_movement": net_movement,
        "cash_open": cash_open, "cash_close_computed": cash_close_computed,
        "cash_close_actual": cash_close_actual,
        "variance": cash_close_actual - cash_close_computed,
        "ppe_credit": credit_ppe,
    }


def ppe_credit_sentence(acquired, paid=0.0, currency="USD", prior=0.0):
    """The disclosure under the statement of cash flows for assets acquired on credit (IAS 7.43), or "" when there were none."""
    acquired, paid, prior = (whole(x or 0.0) for x in (acquired, paid, prior))
    out = []
    if acquired >= 1 or prior >= 1:
        figures = f"{currency} {acquired:,.0f}" + (f" (prior year: {currency} {prior:,.0f})" if prior >= 1 else "")
        out.append(f"Property, plant and equipment of {figures} was acquired through amounts payable. This is a non-cash transaction and is excluded from "
                   "the statement of cash flows.")
    if paid >= 1:
        out.append(f"Payments of {currency} {paid:,.0f} made against these balances in the year are included in investing activities.")
    return " ".join(out)


def diagnose_cash_flow_variance(lines, adjustments, totals, equity, cf, whole_numbers=False):
    """Why does the computed closing cash differ from the trial balance's cash? None when it does not (within a cent, or within a unit in whole
    numbers). Otherwise {"variance", "tolerance", "residual", "findings": [...]}, each finding {"title", "detail", "amount", "match"}; "match" is
    True when that finding alone accounts for the whole difference. Findings that match come first.

    The working: when every trial balance line is mapped and both years' trial balances balance, the difference between the computed and the actual
    closing cash is EXACTLY the retained earnings continuity gap (this year's opening retained earnings less last year's closing retained earnings,
    opening + profit - dividends), so that is checked first and the rest of the difference (`residual`) is looked for in: a trial balance (either
    year) that does not balance, lines not mapped to any statement category, journals that do not balance, prior-year journals restating the
    comparatives only, and any single account or journal line equal to the difference (or to half of it: an amount on the wrong side)."""
    variance = float((cf or {}).get("variance") or 0.0)
    tol = 1.5 if whole_numbers else 0.015
    if abs(variance) <= (1.0 if whole_numbers else 0.01):
        return None
    adjustments = list(adjustments or [])
    target = abs(variance)
    findings = []

    def fmt(x):
        return f"{abs(x):,.2f}" if not whole_numbers else f"{abs(x):,.0f}"

    def add(title, detail, amount, match=None):
        findings.append({"title": title, "detail": detail, "amount": amount,
                         "match": bool(abs(abs(amount) - target) <= tol) if match is None else match})

    re_row = next((r for r in (equity or {}).get("rows", []) if r.get("label") == "Retained earnings"), None)
    gap = float(re_row.get("opening_variance") or 0.0) if re_row else 0.0
    if re_row and abs(gap) > tol:
        add("Retained earnings brought forward does not agree to last year's closing retained earnings",
            f"This year's opening retained earnings are {re_row['opening']:,.0f}; last year's closing (its opening + profit - dividends) is {re_row['opening_check']:,.0f}. "
            f"They differ by {fmt(gap)}. The cash flow starts from last year's cash and this year's profit, so a gap in the retained earnings opening shows up as exactly this "
            "difference in closing cash. Check last year's trial balance column (profit and dividends), the retained earnings line in this year's trial balance, and any "
            "prior-year journal.", gap)
    residual = variance - gap if re_row else variance

    def net(line, period):
        d = (getattr(line, period + "_debit", 0.0) or 0.0)
        c = (getattr(line, period + "_credit", 0.0) or 0.0)
        return d - c

    for period, label in (("current", "this year's"), ("prior", "last year's")):
        diff = sum(net(l, period) for l in lines)
        if abs(diff) > tol:
            add(f"{label.capitalize()} trial balance does not balance",
                (f"{label.capitalize()} column: debits exceed credits by {fmt(diff)}" if diff > 0 else f"{label.capitalize()} column: credits exceed debits by {fmt(diff)}")
                + ". The statements cannot tie to the cash while the trial balance itself is out; correct or re-import it first.", diff)

    unmapped = [l for l in lines if (getattr(l, "fs_category", None) or "") not in CATEGORY_BY_CODE or CATEGORY_BY_CODE[l.fs_category]["normal"] is None]
    um = [(l, net(l, "current"), net(l, "prior")) for l in unmapped if abs(net(l, "current")) > tol or abs(net(l, "prior")) > tol]
    if um:
        cur_sum, pri_sum = sum(x[1] for x in um), sum(x[2] for x in um)
        names = ", ".join(f"{(l.account_name or '?').strip()} ({c:,.0f} / {p:,.0f})" for l, c, p in um[:5]) + (" ..." if len(um) > 5 else "")
        add("Trial balance lines that are not mapped to a statement line (or are marked excluded)",
            f"{len(um)} line(s) carry a balance but are in no statement category, so they reach neither the statements nor the cash flow: {names} (this year / last year, debit less credit). "
            "Map them on the Trial Balance tab.", cur_sum - pri_sum,
            match=abs(abs(cur_sum - pri_sum) - target) <= tol or abs(abs(cur_sum) - target) <= tol or abs(abs(pri_sum) - target) <= tol)

    for adj in adjustments:
        d = sum((l.debit or 0.0) for l in adj.lines) - sum((l.credit or 0.0) for l in adj.lines)
        if abs(d) > tol:
            add(f"Journal {getattr(adj, 'reference', None) or '(no reference)'} does not balance",
                f"Debits {'exceed' if d > 0 else 'are less than'} credits by {fmt(d)}. An out-of-balance journal moves the statements and the cash by the unbalanced part; "
                "add the missing line (the amount is filled in on the journal).", d)

    for adj in adjustments:
        if is_prior_adjustment(adj) and getattr(adj, "carry_to_current", True) is False:
            pl_effect = sum((l.credit or 0.0) - (l.debit or 0.0) for l in adj.lines
                            if CATEGORY_BY_CODE.get(l.fs_category, {}).get("statement") not in ("SFP", None))
            if abs(pl_effect) > tol:
                add(f"Prior-year journal {getattr(adj, 'reference', None) or '(no reference)'} restates the comparatives only",
                    f"It changes last year's profit by {fmt(pl_effect)} but not this year's opening retained earnings, which opens a retained earnings gap of the same size. "
                    "If the correction is not already in this year's trial balance, set it to also restate this year's opening balances.", pl_effect)

    hits = []
    for l in lines:
        for period in ("current", "prior"):
            x = net(l, period)
            if abs(x) <= tol:
                continue
            if abs(abs(x) - target) <= tol:
                hits.append((f"{(l.account_name or '?').strip()}", period, x, "equal to the difference"))
            elif abs(abs(x) * 2 - target) <= tol or abs(abs(x) - target * 2) <= tol * 2:
                hits.append((f"{(l.account_name or '?').strip()}", period, x, "half / double the difference (an amount on the wrong side, or entered twice)"))
    for adj in adjustments:
        for l in adj.lines:
            x = (l.debit or 0.0) - (l.credit or 0.0)
            if abs(x) > tol and abs(abs(x) - target) <= tol:
                hits.append((f"{getattr(adj, 'reference', None) or 'journal'}: {(l.account_name or '?').strip()}", "journal", x, "equal to the difference"))
    for name, period, x, why in hits[:6]:
        where = {"current": "this year's trial balance", "prior": "last year's trial balance", "journal": "a journal line"}[period]
        add(f"{name}", f"The amount {fmt(x)} in {where} is {why}.", x, match=False)

    findings.sort(key=lambda f: (not f["match"], -abs(f["amount"])))
    return {"variance": variance, "tolerance": tol, "retained_earnings_gap": gap if re_row else None, "residual": residual,
            "explained_by_retained_earnings": bool(re_row and abs(residual) <= tol), "findings": findings}


def adjustment_source(adj):
    """The source code of a journal made by the app ('REVAL', 'PPE-REG', 'DT-CUR' ...), else its reference, upper case."""
    return ((getattr(adj, "source_key", None) or getattr(adj, "reference", None) or "")).strip().upper()


NONCASH_ASSET_CODES = ("ppe", "intangible_assets", "investment_property", "long_term_investments", "other_noncurrent_assets")
# What a valuation journal may be balanced against without any cash: the revaluation surplus (OCI / reserves), a gain or loss in profit or
# loss, and the deferred tax on the surplus. A journal that touches anything else (cash, payables, depreciation ...) is not read as a valuation.
_NONCASH_COUNTERPARTS = ("oci_items", "other_reserves", "other_income", "other_expenses", "deferred_tax_liability", "deferred_tax_asset")


def _is_valuation_journal(adj):
    """True for a current-year journal that is a valuation (no cash): the app's REVAL journal, or one that moves a non-current asset line against ONLY
    the revaluation surplus / OCI / reserves / a gain or loss in profit or loss / deferred tax."""
    if is_prior_adjustment(adj):
        return False
    cats = {l.fs_category for l in adj.lines}
    if adjustment_source(adj) == "REVAL":
        return True
    if not (cats & set(NONCASH_ASSET_CODES)) or not (cats - set(NONCASH_ASSET_CODES)) or (cats - set(NONCASH_ASSET_CODES)) - set(_NONCASH_COUNTERPARTS):
        return False
    return bool(cats & {"oci_items", "other_reserves", "other_income", "other_expenses"})


def reserve_journal_not_cash(adjustments):
    """The part of the journals posted to the reserve account that is NOT a cash movement of the year, so the Cash Flow Statement leaves it out of its
    "movement in reserves" line: (a) a valuation journal's own reserve lines (their asset side is already taken out of investing); (b) the part of a
    reserve line that is offset in the same journal by retained earnings (a transfer between reserves and retained earnings: no cash, and retained
    earnings is not a cash flow line). Whatever remains of a reserve journal (a loan taken against the reserve, a finance cost credited to it) is a real
    movement that the cash flow must show, or closing cash will not agree to the balance sheet. Amount in the reserve's own sign (credit positive)."""
    out = 0.0
    for adj in adjustments or []:
        if is_prior_adjustment(adj):
            continue
        res = sum((l.credit or 0.0) - (l.debit or 0.0) for l in adj.lines if l.fs_category == "other_reserves")
        if abs(res) < 1e-9:
            continue
        if _is_valuation_journal(adj):
            out += res
            continue
        re_ = sum((l.credit or 0.0) - (l.debit or 0.0) for l in adj.lines if l.fs_category == "retained_earnings")
        if res < 0 < re_:
            out += -min(-res, re_)
        elif re_ < 0 < res:
            out += min(res, -re_)
    return out


def revaluation_noncash(adjustments):
    """What the valuation journals did to the balance sheet without any cash:
    {"ppe": the effect on property, plant and equipment, "assets": {category code: the effect on that non-current asset line (mining rights,
    investment property ...)}, "dtl": the deferred tax charged to OCI, "pl": the gain (loss) taken to profit or loss}.
    Two kinds of current-year journal count: the app's own revaluation journal (REVAL, ppe_revaluation.py), and any other journal that moves a
    non-current asset line against ONLY the revaluation surplus / OCI / a gain or loss in profit or loss / deferred tax (a valuation of mining rights
    entered as a manual journal, say). The Cash Flow Statement takes these out of its investing movement and its deferred tax add-back, so closing
    cash still agrees to the balance sheet. Empty when there is no such journal."""
    assets = {}
    dtl = pl = 0.0
    found = False
    for adj in adjustments or []:
        if is_prior_adjustment(adj):
            continue
        lines = list(adj.lines)
        cats = {l.fs_category for l in lines}
        is_reval = adjustment_source(adj) == "REVAL"
        if not is_reval:
            if not (cats & set(NONCASH_ASSET_CODES)) or not (cats - set(NONCASH_ASSET_CODES)) or (cats - set(NONCASH_ASSET_CODES)) - set(_NONCASH_COUNTERPARTS):
                continue
            if not (cats & {"oci_items", "other_reserves", "other_income", "other_expenses"}):
                continue                                    # asset against deferred tax only: not a valuation
        found = True
        dtl_oci = dtl_liab = 0.0
        for line in lines:
            net = (line.debit or 0.0) - (line.credit or 0.0)
            if line.fs_category in NONCASH_ASSET_CODES:
                assets[line.fs_category] = assets.get(line.fs_category, 0.0) + net
            elif line.fs_category == "oci_items" and "deferred" in (getattr(line, "account_name", "") or "").casefold():
                dtl_oci += net                              # deferred tax charged to OCI
            elif line.fs_category == "deferred_tax_liability":
                dtl_liab -= net                             # the same tax, read from the liability line (a credit is a charge)
            elif line.fs_category in ("other_income", "other_expenses"):
                pl -= net                                   # a credit to income, or a debit to expense, is read as a gain / loss
        dtl += dtl_oci if abs(dtl_oci) > 1e-9 else dtl_liab
    if not found:
        return {}
    return {"ppe": assets.get("ppe", 0.0), "assets": assets, "dtl": dtl, "pl": pl}


def roll_oci_into_reserves(totals):
    """Other comprehensive income of a year is a movement in equity: the trial balance's own 'Other reserves' is what was held before it, so
    the closing reserves on the Statement of Financial Position and in the Statement of Changes in Equity are those plus the year's OCI.
    (Without this, a revaluation surplus in OCI raised total comprehensive income and the assets but not equity, and the balance sheet
    did not balance.) Returns a NEW totals dict; `oci_items` itself stays, it is what the Statement of Comprehensive Income shows."""
    oci, res = totals.get("oci_items"), totals.get("other_reserves")
    if not oci or not res or (abs(oci.get("current", 0.0)) < 1e-9 and abs(oci.get("prior", 0.0)) < 1e-9):
        return totals
    out = {c: dict(v) for c, v in totals.items()}
    for period in ("current", "prior"):
        out["other_reserves"][period] = res[period] + oci[period]
    return out


def is_prior_adjustment(adj):
    return (getattr(adj, "applies_to", None) or "current") == "prior"


def adjustment_effects(adj):
    """What one adjustment does to the trial balance totals: [(period, category code, amount in that category's own normal sign)].

    A current-year adjustment adjusts the current column only. A PRIOR-YEAR adjustment (a restatement of the comparatives, IAS 8)
    adjusts the prior column and, unless it is marked not to (`carry_to_current` False), the current year's OPENING position as well:
    its balance sheet lines are repeated in the current column (the balance is still there at the start of this year) and its profit
    and loss, OCI and dividend lines go to the current retained earnings brought forward (last year's profit is this year's opening
    reserves). So after a prior-year journal the prior closing retained earnings and the current opening still agree."""
    prior = is_prior_adjustment(adj)
    carry = prior and getattr(adj, "carry_to_current", True) is not False
    out = []
    for line in adj.lines:
        cat = CATEGORY_BY_CODE.get(line.fs_category)
        if not cat or cat["normal"] is None:
            continue
        debit = line.debit or 0.0
        credit = line.credit or 0.0
        amount = (debit - credit) if cat["normal"] == "debit" else (credit - debit)
        out.append(("prior" if prior else "current", cat["code"], amount))
        if carry:
            if cat["statement"] == "SFP":
                out.append(("current", cat["code"], amount))
            else:
                out.append(("current", "retained_earnings", credit - debit))
    return out


def adjustment_line_effects(adj):
    """The same effects as adjustment_effects(), line by line and with the adjustment line's account name:
    [(period, category code, amount in the category's normal sign, account name)]. The notes use it to put an adjustment
    on the account line it belongs to (a depreciation adjustment on the Depreciation line), never on a line of its own."""
    prior = is_prior_adjustment(adj)
    carry = prior and getattr(adj, "carry_to_current", True) is not False
    out = []
    for line in adj.lines:
        cat = CATEGORY_BY_CODE.get(line.fs_category)
        if not cat or cat["normal"] is None:
            continue
        debit = line.debit or 0.0
        credit = line.credit or 0.0
        amount = (debit - credit) if cat["normal"] == "debit" else (credit - debit)
        name = (getattr(line, "account_name", None) or "").strip() or "Adjustment"
        out.append(("prior" if prior else "current", cat["code"], amount, name))
        if carry:
            if cat["statement"] == "SFP":
                out.append(("current", cat["code"], amount, name))
            else:
                out.append(("current", "retained_earnings", credit - debit, "Retained earnings brought forward (restated)"))
    return out


def apply_adjustments(totals, adjustments):
    """Layers audit adjustments (journal entries) on top of the preliminary
    trial balance's computed totals, to produce the FINAL/ADJUSTED totals the
    Financial Statements are built from. Returns a NEW dict in the same
    shape as compute_totals()'s output - `totals` itself is left untouched,
    so the caller can still use the unadjusted (preliminary) totals
    elsewhere (e.g. Analytical Review, Substantive Procedures).

    An adjustment adjusts the CURRENT year unless it is marked as a
    PRIOR-YEAR adjustment (AuditAdjustment.applies_to == "prior"), which
    restates the comparative column and, by default, the current year's
    opening balances - see adjustment_effects().

    `adjustments` is an iterable of objects with a `.lines` relationship of
    objects carrying `.fs_category`, `.debit`, `.credit` (see
    models.AuditAdjustment / AuditAdjustmentLine). Lines mapped to a
    category with no normal balance (or not present in `totals`, e.g. an
    unmapped/blank category) are skipped rather than raising."""
    adjusted = {code: dict(vals) for code, vals in totals.items()}
    for adj in adjustments:
        for period, code, amount in adjustment_effects(adj):
            if code in adjusted:
                adjusted[code][period] += amount
    return adjusted


def prior_year_adjustments(adjustments):
    """The prior-year (restating) adjustments among `adjustments`, as [{reference, description, carry}] for the disclosure."""
    return [{"reference": a.reference or "", "description": a.description or "", "carry": getattr(a, "carry_to_current", True) is not False}
            for a in (adjustments or []) if is_prior_adjustment(a)]


# ---------------------------------------------------------------------------
# Notes to the Financial Statements (Finalisation tab) - for engagements on
# a "full_ifrs" or "ifrs_for_smes" reporting_framework (see
# models.REPORTING_FRAMEWORKS). "other"/local-GAAP engagements keep the
# original plain statements + free-text notes box, unchanged.
#
# The two frameworks share the exact same note numbering, breakdown-note
# and accounting-policy engine below - the app's trial balance only ever
# carries one net current/prior balance per account per IAS 1 category
# (never a full movement schedule), which is inherently SME-scale detail
# regardless of which of the two frameworks is chosen, so there's nothing
# to meaningfully build differently between them at that level. The one
# real difference is the statement-of-compliance wording in Note 2 (see
# REPORTING_FRAMEWORK_COMPLIANCE_TEXT) - "Full IFRS" cites IFRS Accounting
# Standards as issued by the IASB, "IFRS for SMEs" cites the IFRS for
# Small and Medium-sized Entities Standard specifically.
# ---------------------------------------------------------------------------

REPORTING_FRAMEWORK_COMPLIANCE_TEXT = {
    "full_ifrs": (
        "The financial statements have been prepared in accordance with International Financial "
        "Reporting Standards (IFRS Accounting Standards) as issued by the International Accounting "
        "Standards Board (IASB), and comply with the requirements of the Companies Act applicable to "
        "companies reporting under that framework."
    ),
    "ifrs_for_smes": (
        "The financial statements have been prepared in accordance with the International Financial "
        "Reporting Standard for Small and Medium-sized Entities (IFRS for SMEs), as issued by the "
        "International Accounting Standards Board (IASB)."
    ),
}
DEFAULT_BASIS_OF_PREPARATION_TAIL = (
    " The financial statements are prepared on the historical cost basis, except where stated "
    "otherwise, and are presented in [functional/presentation currency]."
)
# The going concern statement is not part of this default any more: it is its own sub-section of Note 2, drafted from the statements
# (going_concern_note.py) and printed straight after the basis of preparation.

# Seeded the first time the Finalisation tab's closing notes are shown for
# an engagement (see engagements.py) - plain, editable placeholder text the
# preparer fills in or clears, exactly like DEFAULT_WORKPAPER_NARRATIVE_BODIES
# elsewhere in this app. Not stored until the preparer saves the form, so
# nothing is written to the database just by viewing the tab.
DEFAULT_CLOSING_NOTE_TEXT = {
    "going_concern": (
        "The financial statements have been prepared on a going concern basis, which assumes that the Company will continue in operation for "
        "the foreseeable future and be able to realise its assets and discharge its liabilities in the normal course of business. "
        "[Describe the directors' assessment of the Company's ability to continue as a going concern for at least 12 months from the reporting "
        "date, or delete this prompt.]"
    ),
    "related_party": (
        "No related party transactions requiring disclosure were identified during the year, other "
        "than [describe any key management personnel compensation, and any balances or transactions "
        "with directors, shareholders, or other related entities]."
    ),
    "commitments": (
        "There were no material capital commitments or contingent liabilities at the reporting date, "
        "other than [describe any guarantees, legal claims, or capital expenditure contracted for but "
        "not yet incurred]."
    ),
    "subsequent_events": (
        "No material events occurred between the reporting date and the date these financial "
        "statements were authorised for issue, other than [describe any subsequent events requiring "
        "adjustment to, or disclosure in, these financial statements]."
    ),
}


def general_information_note(client, engagement):
    """Note 1 (General information) - composed from data already on file
    (the client's name, activities and this engagement's period end) rather
    than typed in fresh each time. The entity's jurisdiction of
    incorporation is left as a bracketed placeholder for the preparer to
    fill in until it is recorded on the client page (Client > Jurisdiction of incorporation)."""
    sentences = [f"{client.name} (\"the entity\") is a company incorporated in {jurisdiction_text(client) or '[jurisdiction of incorporation]'}."]
    activities = principal_activities_text(client)
    if activities:
        sentences.append(f"{activities}.")
    elif client.industry:
        sentences.append(f"The entity's principal activity is {client.industry.lower()}.")
    # The main bankers (and their addresses) are not named in note 1 - they stay on the Client Details page of the pack.
    if engagement.period_end:
        sentences.append(f"These financial statements are for the {period_phrase(getattr(engagement, 'period_start', None), engagement.period_end)}.")
    return " ".join(sentences)


def jurisdiction_text(client):
    """The client's jurisdiction of incorporation as typed on the client page (one line, no final full stop), or ''."""
    return " ".join((getattr(client, "jurisdiction", None) or "").split()).rstrip(".")


def principal_activities_text(client):
    """The client's "Nature of business and principal activities" as one line for a sentence: lines joined with "; ", no final full stop."""
    raw = getattr(client, "principal_activities", None) or ""
    parts = [p.strip().rstrip(".;") for p in raw.splitlines() if p.strip()]
    return "; ".join(p for p in parts if p)


def bankers_list(client):
    """The client's main bankers entered on the client page (one per line), as a clean list."""
    raw = getattr(client, "bankers", None) or ""
    return [b.strip() for b in raw.replace(";", "\n").splitlines() if b.strip()]


# Seeded the first time the Finalisation tab's Directors' Statement is
# shown for an engagement - plain, editable placeholder text, exactly like
# DEFAULT_CLOSING_NOTE_TEXT above. Based on the standard IAS 1/Companies
# Act management-responsibility wording that already underlies
# DEFAULT_BASIS_OF_PREPARATION_TAIL's going concern sentence above, not
# retyped from scratch.
DEFAULT_DIRECTORS_STATEMENT_TEXT = (
    "The directors are responsible for the preparation and fair presentation of the accompanying "
    "financial statements, which comprise the statement of financial position, the statement of "
    "profit or loss and other comprehensive income, the statement of changes in equity, the "
    "statement of cash flows, and the notes to the financial statements, in accordance with the "
    "basis of preparation stated in the notes. This responsibility includes maintaining adequate "
    "accounting records and an effective system of internal control, selecting and applying "
    "appropriate accounting policies, and making accounting estimates that are reasonable in the "
    "circumstances. The directors have made an assessment of the entity's ability to continue as a "
    "going concern and have no reason to believe the business will not be a going concern in the "
    "year ahead. The financial statements have been approved by the board of directors and are "
    "signed on its behalf by:"
)

# The Business Intelligence and IT Engagements variant of the Directors'
# Statement above - this engagement type has no financial statements (see
# the IT & Cyber Assurance Report instead), so the standard IAS 1/Companies
# Act wording above (which refers to "the accompanying financial
# statements") doesn't fit. This is the equivalent statement of
# responsibility for the IT governance, cyber security and AML/CFT control
# environment the IT & Cyber Assurance Report reports on.
DEFAULT_DIRECTORS_STATEMENT_TEXT_IT = (
    "The directors are responsible for establishing and maintaining an effective system of information "
    "technology governance, cyber security and information security controls, and for the design, "
    "implementation and operation of internal controls over the entity's IT environment relevant to the "
    "scope of this engagement. This responsibility includes maintaining adequate change management, "
    "access control and data protection practices, ensuring compliance with applicable AML/CFT and other "
    "regulatory requirements, and promptly disclosing to us any known cyber security incidents, breaches "
    "or material control weaknesses. The directors have made an assessment of the entity's ability to "
    "continue to operate its IT environment and related controls effectively and have no reason to "
    "believe otherwise in the year ahead. This statement has been approved by the board of directors and "
    "is signed on its behalf by:"
)



# The Accounting & Bookkeeping variant of the Directors' Statement above -
# this engagement type is NOT an audit or review (Neverlank prepares/
# compiles the figures itself, across Financial Accounting, Management
# Accounting, Cost Accounting and Tax compliance matters, rather than
# forming an opinion on figures someone else prepared - see
# models.ACCOUNTING_SERVICES/has_tax_module), so the standard wording above
# (which assumes an audit/review is being performed on management-prepared
# statements, and talks about "the directors ... make an assessment ...
# going concern") doesn't fit. Worded along the lines of an ISRS 4410
# compilation engagement's management-responsibility statement instead.
DEFAULT_DIRECTORS_STATEMENT_TEXT_ACCOUNTING = (
    "Management is responsible for the accuracy and completeness of the accounting records, source "
    "documents and other information provided to Neverlank Chartered Accountants, and for the underlying "
    "transactions reflected in the Financial Accounting, Management Accounting, Cost Accounting and Tax "
    "records and reports covered by this engagement. This responsibility includes maintaining adequate "
    "accounting records and an effective system of internal control, ensuring transactions are properly "
    "authorised and recorded, and safeguarding the entity's assets. Neverlank Chartered Accountants has "
    "prepared/compiled the attached financial, management and cost accounting information from this "
    "information without undertaking an audit or review, and accordingly does not express an audit "
    "opinion or review conclusion on it. This statement has been approved by management and is signed on "
    "its behalf by:"
)


def default_directors_statement_text(engagement):
    """Picks the Directors' Statement default wording for this engagement's
    type - see DEFAULT_DIRECTORS_STATEMENT_TEXT_IT/_ACCOUNTING above for why
    Business Intelligence and IT Engagements and Accounting & Bookkeeping
    each need their own wording rather than the audit/review-worded
    default."""
    if engagement and engagement.type == "Business Intelligence and IT Engagements":
        return DEFAULT_DIRECTORS_STATEMENT_TEXT_IT
    if engagement and engagement.type == "Accounting & Bookkeeping":
        return DEFAULT_DIRECTORS_STATEMENT_TEXT_ACCOUNTING
    return DEFAULT_DIRECTORS_STATEMENT_TEXT


# The four report paragraphs, and their standard ISA 700 (audit)/ISRE 2400
# (review) wording by modification type - see models.AuditOpinion. Kept as
# a function rather than a static dict because the Opinion and Basis
# paragraphs both need the client name, period end and framework label
# substituted in; the two Responsibilities paragraphs don't vary by any of
# that; and the Basis paragraph for anything other than "unmodified" needs
# a bracketed placeholder for the preparer to actually describe the matter
# (never fabricated here) rather than reading as if none exists. Every
# paragraph returned is a starting draft, same as every other boilerplate
# paragraph in this app - the preparer edits it to the real, engagement-
# specific position before the report is issued.
def default_statutory_report_text(period_end):
    """The Section 193 (Companies and Other Business Entities Act [Chapter 24:31]) statement at the end of an audit report. A line that is
    only "Section 193(...)" is printed as a heading. The year is the year of the period end."""
    year = str(period_end.year) if period_end else "[year]"
    return (
        "In fulfilment of the requirements of Section 193 of the Companies and Other Business Entities Act (Chapter 24:31) (\u201cthe Act\u201d), "
        "we report to the shareholders as follows:\n"
        "Section 193(1)(a)\n"
        f"In our opinion, the {year} financial statements of the Company are properly drawn up in accordance with the Act so as to give a true "
        "and fair view of the state of the Company\u2019s affairs as at the date of its financial statements for its financial year ended on that date.\n"
        "Section 193(2)\n"
        "We have no matters to report in respect of the Section 193(2) requirements of the Act."
    )


def default_audit_opinion_paragraphs(report_basis, modification, client_name, period_end, framework_label, period_start=None):
    # "for the year then ended"; for a period that is not twelve months "for the 10 months then ended" (or "the period then ended")
    months = period_months(period_start, period_end)
    then = "year" if not is_short_period(period_start, period_end) else (f"{months} months" if months else "period")
    period_str = period_end.strftime("%d %B %Y") if period_end else "[period end]"
    framework_label = framework_label or "[the applicable financial reporting framework]"
    is_audit = report_basis != "review"
    noun = "audit" if is_audit else "review"
    fair_presentation = (
        f"present fairly, in all material respects, the financial position of {client_name} as at "
        f"{period_str}, and its financial performance and cash flows for the {then} then ended in "
        f"accordance with {framework_label}"
    )

    if modification == "unmodified":
        if is_audit:
            opinion = f"In our opinion, the accompanying financial statements {fair_presentation}."
        else:
            opinion = (
                f"Based on our review, nothing has come to our attention that causes us to believe that "
                f"the accompanying financial statements do not {fair_presentation}."
            )
        basis_matter = ""
    elif modification == "qualified":
        lead = "In our opinion, except for the effects of the matter(s)" if is_audit else "Based on our review, except for the matter(s)"
        opinion = f"{lead} described in the Basis for Qualified {'Opinion' if is_audit else 'Conclusion'} section below, the accompanying financial statements {fair_presentation}."
        basis_matter = "[Describe the matter giving rise to the qualification, and its financial effect if determinable.]"
    elif modification == "adverse":
        lead = "In our opinion, because of the significance of the matter(s)" if is_audit else "Based on our review, because of the significance of the matter(s)"
        opinion = (
            f"{lead} described in the Basis for Adverse {'Opinion' if is_audit else 'Conclusion'} section below, the accompanying financial "
            f"statements do not present fairly, in all material respects, the financial position of {client_name} "
            f"as at {period_str} and its financial performance and cash flows for the {then} then ended in "
            f"accordance with {framework_label}."
        )
        basis_matter = "[Describe the matter giving rise to the adverse opinion/conclusion, and its financial effect if determinable.]"
    else:  # disclaimer
        if is_audit:
            opinion = (
                f"We do not express an opinion on the accompanying financial statements of {client_name}. "
                "Because of the significance of the matter(s) described in the Basis for Disclaimer of "
                "Opinion section below, we have not been able to obtain sufficient appropriate audit "
                "evidence to provide a basis for an audit opinion on these financial statements."
            )
        else:
            opinion = (
                f"We are unable to obtain sufficient appropriate evidence to provide a basis for a review "
                f"conclusion, and we do not express a conclusion on the accompanying financial statements "
                f"of {client_name}. See the Basis for Disclaimer of Conclusion section below."
            )
        basis_matter = "[Describe the matter giving rise to the disclaimer, and why sufficient appropriate evidence could not be obtained.]"

    if is_audit:
        basis = (
            f"We conducted our {noun} in accordance with International Standards on Auditing (ISAs). Our "
            "responsibilities under those standards are further described in the Auditor's Responsibilities "
            "section below. We are independent of the entity in accordance with the International Ethics "
            "Standards Board for Accountants' International Code of Ethics for Professional Accountants "
            "(IESBA Code), and we have fulfilled our other ethical responsibilities in accordance with the "
            "IESBA Code. We believe that the audit evidence we have obtained is sufficient and appropriate "
            f"to provide a basis for our {modification} opinion."
        )
        responsibility = (
            "Our objectives are to obtain reasonable assurance about whether the financial statements as a "
            "whole are free from material misstatement, whether due to fraud or error, and to issue an "
            "auditor's report that includes our opinion. Reasonable assurance is a high level of assurance, "
            "but is not a guarantee that an audit conducted in accordance with ISAs will always detect a "
            "material misstatement when it exists. As part of an audit in accordance with ISAs, we exercise "
            "professional judgement and maintain professional scepticism throughout the audit, identify and "
            "assess the risks of material misstatement, obtain an understanding of internal control relevant "
            "to the audit, evaluate the appropriateness of accounting policies used and the reasonableness "
            "of accounting estimates, and evaluate the overall presentation, structure and content of the "
            "financial statements."
        )
    else:
        basis = (
            f"We conducted our {noun} in accordance with International Standard on Review Engagements "
            "(ISRE) 2400 (Revised), Engagements to Review Historical Financial Statements. We are "
            "independent of the entity in accordance with the IESBA Code, and we have fulfilled our other "
            "ethical responsibilities in accordance with the Code."
        )
        responsibility = (
            "A review of financial statements in accordance with ISRE 2400 (Revised) is a limited assurance "
            "engagement. We perform procedures, primarily consisting of making inquiries of management and "
            "others within the entity, as appropriate, and applying analytical procedures, and evaluate the "
            "evidence obtained. The procedures performed in a review are substantially less than those "
            "performed in an audit conducted in accordance with International Standards on Auditing. "
            "Accordingly, we do not express an audit opinion on these financial statements."
        )
    if basis_matter:
        basis = basis + " " + basis_matter

    management = (
        f"The directors are responsible for the preparation and fair presentation of the financial "
        f"statements in accordance with {framework_label}, and for such internal control as the "
        "directors determine is necessary to enable the preparation of financial statements that are "
        "free from material misstatement, whether due to fraud or error. In preparing the financial "
        "statements, the directors are responsible for assessing the entity's ability to continue as a "
        "going concern, disclosing, as applicable, matters related to going concern, and using the going "
        "concern basis of accounting unless the directors either intend to liquidate the entity or to "
        "cease operations, or have no realistic alternative but to do so."
    )

    return {
        "opinion_paragraph": opinion,
        "basis_paragraph": basis,
        "management_responsibility_paragraph": management,
        "auditor_responsibility_paragraph": responsibility,
        "statutory_paragraph": default_statutory_report_text(period_end) if is_audit else "",
    }


def build_income_tax_computation(profit_before_tax, lines, tax_loss_brought_forward=0.0, tax_rate_percent=None, aids_levy_percent=None):
    """Reconciles accounting profit before tax to taxable income and the
    resulting current tax charge. `lines`: plain dicts [{"item_type":
    "addback"|"deduction"|"capital_allowance", "description", "amount"},
    ...] - entirely preparer-entered (see models.IncomeTaxComputation's
    module comment on why no ZIMRA rate/allowance figure is hardcoded
    anywhere in this app). `tax_rate_percent`/`aids_levy_percent` left as
    None (rather than defaulting to a guessed figure) compute a nil tax
    charge - the caller/template should prompt for them rather than treat
    a nil result as a real answer.

    A tax loss brought forward is utilised only up to the amount of
    positive taxable income before losses; any of it left over is carried
    forward, added to by a current-year loss if taxable income before
    losses is itself negative."""
    addbacks = [l for l in lines if l.get("item_type") == "addback"]
    deductions = [l for l in lines if l.get("item_type") in ("deduction", "capital_allowance")]
    total_addbacks = sum(l.get("amount") or 0.0 for l in addbacks)
    total_deductions = sum(l.get("amount") or 0.0 for l in deductions)
    taxable_income_before_losses = (profit_before_tax or 0.0) + total_addbacks - total_deductions

    loss_available = tax_loss_brought_forward or 0.0
    loss_utilised = min(loss_available, max(taxable_income_before_losses, 0.0))
    taxable_income = max(taxable_income_before_losses - loss_utilised, 0.0)
    current_year_loss = abs(min(taxable_income_before_losses, 0.0))
    tax_loss_carried_forward = (loss_available - loss_utilised) + current_year_loss

    rate = (tax_rate_percent or 0.0) / 100.0
    levy = (aids_levy_percent or 0.0) / 100.0
    base_tax = taxable_income * rate
    aids_levy_amount = base_tax * levy
    total_tax_charge = base_tax + aids_levy_amount
    effective_rate_percent = (total_tax_charge / profit_before_tax * 100.0) if profit_before_tax else None

    return {
        "profit_before_tax": profit_before_tax or 0.0,
        "addbacks": addbacks, "deductions": deductions,
        "total_addbacks": total_addbacks, "total_deductions": total_deductions,
        "taxable_income_before_losses": taxable_income_before_losses,
        "tax_loss_brought_forward": loss_available, "loss_utilised": loss_utilised,
        "taxable_income": taxable_income, "tax_loss_carried_forward": tax_loss_carried_forward,
        "tax_rate_percent": tax_rate_percent, "aids_levy_percent": aids_levy_percent,
        "base_tax": base_tax, "aids_levy_amount": aids_levy_amount, "total_tax_charge": total_tax_charge,
        "effective_rate_percent": effective_rate_percent,
    }


# What the Income Tax Computation can pick up from the Notes. Nothing here is a statement of the law: a note line whose NAME looks like
# an item that usually needs a tax adjustment is PROPOSED as an add-back or deduction, with its note number, for the preparer to confirm,
# edit or delete (see engagements.part_06 pick_income_tax_from_notes). The `group` says which other schedule normally owns the item, so a
# line the Capital Allowances schedule or the section 16(1) schedule has already posted is not proposed a second time.
import re as _re

TAX_PICK_EXPENSE_RULES = [
    # (kind, group, regex on the account name, label)
    ("dep", "dep", r"deprec|amorti[sz]", "Depreciation and amortisation"),
    ("impair", None, r"impair|write[- ]?down|written down", "Impairment / write-down"),
    ("provision", None, r"provision|allowance for|expected credit|\becl\b|doubtful", "Provision / allowance (not deductible until incurred - review)"),
    ("imtt", None, r"\bimtt\b|intermediated money|money transfer tax|mobile money tax", "IMTT - intermediated money transfer tax (proposed as not deductible - review)"),
    ("fine", "s16", r"\bfines?\b|penalt|surcharge", "Fines and penalties"),
    ("entertain", "s16", r"entertain|hospitality", "Entertainment"),
    ("donation", "s16", r"donation|charit|\bgifts?\b", "Donations (deductible only if approved and within limits - review)"),
    ("disposal_loss", "cap", r"loss on (the )?(disposal|sale)", "Loss on disposal of assets (capital)"),
    ("fx_loss", None, r"unreali[sz]ed", "Unrealised loss"),
    ("fv_loss", None, r"revaluation (loss|deficit)|fair value (loss|adjustment)|loss on revaluation", "Revaluation / fair value loss (not realised)"),
]
TAX_PICK_INCOME_RULES = [
    ("disposal_gain", "cap", r"(profit|gain) on (the )?(disposal|sale)", "Profit on disposal of assets (capital)"),
    ("fx_gain", None, r"unreali[sz]ed", "Unrealised gain"),
    ("fv_gain", None, r"revaluation (gain|surplus)|fair value (gain|adjustment)|gain on revaluation|gain on fair value|bargain purchase", "Revaluation / fair value gain (not realised)"),
    ("dividend", None, r"dividend", "Dividend income (check whether exempt)"),
]
_TAX_PICK_EXPENSE_CODES = {"cost_of_sales", "distribution_costs", "admin_expenses", "depreciation_amortisation", "other_expenses", "finance_costs"}
_TAX_PICK_INCOME_CODES = {"other_income"}


def pick_tax_items_from_notes(notes, skip_groups=None):
    """What the Income Tax Computation proposes to take from the Notes. `notes`: build_all_statements()["notes"]. `skip_groups`:
    {group: reason} for an item type another schedule has already posted ("dep", "cap", "s16").

    Returns {"lines": [{"item_type", "description", "amount", "note", "kind", "account"}], "skipped": [{"account", "note", "kind", "reason"}],
    "tax_note": {...} | None (the Income tax expense note: current and deferred tax), "ppe": {...} | None (the PPE note's additions,
    disposals and depreciation charge by asset class, for checking the capital allowance schedule)}. A row whose figure is a credit where
    a debit is expected (a reversal) is proposed on the opposite side. Only the current year is read."""
    skip_groups = dict(skip_groups or {})
    lines, skipped, tax_note, ppe = [], [], None, None
    for note in notes or []:
        codes = set(note.get("codes") or [])
        number = note.get("number")
        if "income_tax_expense" in codes:
            cur = [r for r in note.get("accounts", []) if not _is_nil(r.get("current"))]
            deferred = sum(r["current"] for r in cur if _re.search(r"deferred", r.get("account_name") or "", _re.I))
            total = sum(r["current"] for r in cur)
            tax_note = {"number": number, "current_tax": total - deferred, "deferred_tax": deferred, "total": total,
                        "rows": [{"name": r.get("account_name"), "amount": r["current"]} for r in cur]}
        if note.get("movement_total") is not None and note.get("movement") is not None:
            mt = note["movement_total"]
            ppe = {"number": number, "additions": mt.get("additions", 0.0), "disposals_cost": mt.get("disposals_cost", 0.0), "charge": mt.get("charge", 0.0),
                   "by_class": [{"class_name": r.get("class_name"), "additions": r.get("additions", 0.0), "disposals_cost": r.get("disposals_cost", 0.0),
                                 "charge": r.get("charge", 0.0)} for r in note["movement"]]}
        if codes and codes <= _TAX_PICK_EXPENSE_CODES:
            rules, flip = TAX_PICK_EXPENSE_RULES, "addback"
        elif codes and codes <= _TAX_PICK_INCOME_CODES:
            rules, flip = TAX_PICK_INCOME_RULES, "deduction"
        else:
            continue
        for row in note.get("accounts", []):
            amount = row.get("current") or 0.0
            if _is_nil(amount):
                continue
            name = (row.get("account_name") or "").strip()
            for kind, group, pattern, label in rules:
                if not _re.search(pattern, name, _re.I):
                    continue
                if group in skip_groups:
                    skipped.append({"account": name, "note": number, "kind": kind, "reason": skip_groups[group]})
                    break
                item_type = flip if amount > 0 else ("deduction" if flip == "addback" else "addback")
                lines.append({"item_type": item_type, "amount": round(abs(amount), 2), "note": number, "kind": kind, "account": name,
                              "description": f"{name} - {label} (per Note {number})"[:200]})
                break
    return {"lines": lines, "skipped": skipped, "tax_note": tax_note, "ppe": ppe}


def build_deferred_tax_computation(tax_rate_percent, ppe_accounting_nbv, ppe_tax_base, other_items, ppe_rows=None):
    """Nets every temporary difference into a single deferred tax asset/
    liability at `tax_rate_percent`. The PPE row (if both
    `ppe_accounting_nbv` - normally the Asset Register's own closing NBV,
    see build_ppe_movement_schedule() - and `ppe_tax_base` are given) is
    kept separate from `other_items` (plain dicts: [{"description",
    "accounting_amount", "tax_base_amount"}, ...], every other temporary
    difference the preparer has entered by hand) purely so the caller can
    label the PPE row distinctly; the maths is identical either way.

    A positive (accounting amount > tax base) difference is a taxable
    temporary difference - net effect a deferred tax LIABILITY (the classic
    case: accelerated capital allowances have reduced the tax base below
    the accounting carrying amount). A negative difference is a deductible
    temporary difference - net effect a deferred tax ASSET."""
    rate = (tax_rate_percent or 0.0) / 100.0
    rows = []
    if ppe_rows:
        # property, plant and equipment class by class (carrying amount from the Asset Register, tax base from the Capital Allowance schedule)
        for pr in ppe_rows:
            diff = (pr["accounting_amount"] or 0.0) - (pr["tax_base_amount"] or 0.0)
            rows.append({"description": pr["description"], "accounting_amount": pr["accounting_amount"] or 0.0,
                         "tax_base_amount": pr["tax_base_amount"] or 0.0, "temporary_difference": diff, "deferred_tax": diff * rate})
    elif ppe_accounting_nbv is not None and ppe_tax_base is not None:
        diff = ppe_accounting_nbv - ppe_tax_base
        rows.append({
            "description": "Property, plant and equipment", "accounting_amount": ppe_accounting_nbv,
            "tax_base_amount": ppe_tax_base, "temporary_difference": diff, "deferred_tax": diff * rate,
        })
    for item in other_items:
        acc = item.get("accounting_amount") or 0.0
        base = item.get("tax_base_amount") or 0.0
        diff = acc - base
        rows.append({
            "description": item.get("description", ""), "accounting_amount": acc,
            "tax_base_amount": base, "temporary_difference": diff, "deferred_tax": diff * rate,
        })
    total_deferred_tax = sum(r["deferred_tax"] for r in rows)
    classification = "liability" if total_deferred_tax > 0.01 else ("asset" if total_deferred_tax < -0.01 else "nil")
    return {"rows": rows, "total_deferred_tax": total_deferred_tax, "classification": classification}


def _infer_period_start(period_end, period_start=None):
    """Start of the reporting period ending on period_end. The engagement's own period start (Engagement.period_start, entered when the
    financial statements are not for twelve months, e.g. Broxmen's first ten months) wins; without one a standard 12-month period is assumed,
    purely to decide in build_ppe_movement_schedule() below whether an Asset Register entry's date_acquired falls inside the current year
    (an addition) or before it (an opening balance). That assumption is disclosed, not a stored fact about the engagement."""
    if period_start:
        return period_start
    if not period_end:
        return None
    year = period_end.year - 1
    month, day = period_end.month, period_end.day
    while True:
        try:
            return date(year, month, day) + timedelta(days=1)
        except ValueError:
            # e.g. period_end of 29 Feb in a leap year, prior year isn't one
            day -= 1


def period_months(period_start, period_end):
    """The number of whole months from period_start to period_end when the period is whole months (starts on the 1st and ends on a month
    end, or ends the day before the same day-of-month a whole number of months later); None when it is not. 12 for an ordinary year."""
    if not period_start or not period_end or period_end < period_start:
        return None
    import calendar
    months = (period_end.year - period_start.year) * 12 + period_end.month - period_start.month
    if period_start.day == 1 and period_end.day == calendar.monthrange(period_end.year, period_end.month)[1]:
        return months + 1
    if period_start.day > 1 and period_end.day == period_start.day - 1 and months > 0:
        return months                                # 15 March to 14 March of the next year: twelve months
    return None


def is_short_period(period_start, period_end):
    """True when the financial statements are not for twelve months (shorter or longer) - needs a period start date to know."""
    if not period_start or not period_end:
        return False
    m = period_months(period_start, period_end)
    if m is not None:
        return m != 12
    return abs((period_end - period_start).days + 1 - 365) > 3


def _long_date(d):
    return f"{d.day} {d.strftime('%B %Y')}"


def period_phrase(period_start, period_end):
    """What follows "for the" in a statement's heading: "year ended 31 October 2026" for an ordinary year, "10 months ended 31 October 2026"
    for a period of whole months, "period from 5 January 2026 to 31 October 2026" otherwise. "" with no period end."""
    if not period_end:
        return ""
    end = _long_date(period_end)
    if not is_short_period(period_start, period_end):
        return f"year ended {end}"
    m = period_months(period_start, period_end)
    if m is not None:
        return f"{m} month{'s' if m != 1 else ''} ended {end}"
    return f"period from {_long_date(period_start)} to {end}"


def period_column_label(period_start, period_end):
    """The current-year column heading's year part: "2026" for an ordinary year, "2026 (10 months)" for a short or long one."""
    if not period_end:
        return None
    y = str(period_end.year)
    if not is_short_period(period_start, period_end):
        return y
    m = period_months(period_start, period_end)
    return f"{y} ({m} months)" if m is not None else f"{y} (period)"


def short_period_basis_sentence(period_start, period_end):
    """The IAS 1.36 disclosure for a period that is not twelve months: the period, the reason for it to be completed by the preparer, and that
    the comparatives are not entirely comparable. "" for an ordinary year."""
    if not is_short_period(period_start, period_end) or not period_end:
        return ""
    m = period_months(period_start, period_end)
    length = f"{m} months" if m is not None else f"{(period_end - period_start).days + 1} days"
    return (f" These financial statements cover the period of {length} from {_long_date(period_start)} to {_long_date(period_end)}, "
            "and not a period of twelve months. The comparative amounts are for the preceding financial year, and the amounts presented "
            "in the statement of profit or loss and other comprehensive income, the statement of changes in equity, the statement of cash flows "
            "and the related notes are therefore not entirely comparable. [State why the period is not twelve months, e.g. a change in the financial year end.]")
