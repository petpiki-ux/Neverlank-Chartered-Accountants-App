"""The Related party transactions note, laid out as IAS 24 / IFRS for SMEs section 33 disclosures and filled from what the app already holds.

`build_default(engagement, statements)` returns the note as text in a small markup (below). It is only the starting point shown on the
Finalisation tab and printed in the Word pack until somebody saves their own wording; the figures in it are always live from the adjusted
trial balance. Anything the app cannot know is left as a [bracketed prompt] for the preparer.

Markup (one block per line group, blank lines between blocks):
    ## Heading                   a sub-heading
    - text                       a bullet
    | a | b | c |                consecutive lines make a table; the first line is the header
    plain text                   a paragraph
  **bold**, ~~italic~~ and ++underline++ work inside any of them.

`parse_blocks(text)` turns that into blocks for the Word pack and the Finalisation preview. Text with none of this markup (every older
saved note) comes out as plain paragraphs."""
import re

from financials import whole, _is_owner_loan, note_item_label

_NUM_RE = re.compile(r"^\(?-?[\d,]+(?:\.\d+)?\)?$|^—$|^-$")
_KMP_NAME_RE = re.compile(r"director|key management|\bkmp\b", re.I)
_KMP_KIND_RE = re.compile(r"remunerat|fee|emolument|salar|bonus|allowance|benefit|compensat|pension|wage", re.I)


def _money(n):
    if n is None:
        return "—"
    n = whole(n)
    if abs(n) < 0.5:
        return "—"
    return f"({abs(n):,.0f})" if n < 0 else f"{n:,.0f}"


def _pct(text):
    m = re.search(r"\d+(?:\.\d+)?", str(text or ""))
    return float(m.group()) if m else None


def _lender_name(account_name):
    """The lender's name from a shareholder loan account ("Shareholder loan - Sunny Yi Feng" -> "Sunny Yi Feng"); the whole label if there is nothing after the prefix."""
    label = note_item_label(account_name)
    short = re.sub(r"^(?:(?:shareholders?|directors?|owners?)['\u2019]?s?\s+loans?(?:\s+accounts?)?|loans?\s+(?:from|-)|advances?\s+from)\s*[-\u2013:]?\s*", "", label, flags=re.I).strip()
    return (short[:1].upper() + short[1:]) if short else label


def _date_text(d):
    return f"{d.day} {d.strftime('%B %Y')}"


def _joined(names):
    names = [n for n in names if n]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _standard(engagement):
    fw = (getattr(engagement, "reporting_framework", None) or "")
    if "sme" in fw.lower():
        return "Section 33 (Related Party Disclosures) of the IFRS for SMEs"
    return "IAS 24 (Related Party Disclosures)"


def _people(client):
    from models import ClientKeyPerson
    return ClientKeyPerson.query.filter_by(client_id=client.id, status="Confirmed").order_by(ClientKeyPerson.id).all()


def _all_accounts(statements):
    for note in (statements or {}).get("notes") or []:
        for a in note.get("accounts") or []:
            yield note, a


def build_default(engagement, statements):
    import client_notes
    client = engagement.client
    cur_h, pri_h = client_notes.year_headers(engagement, client)
    try:
        people = _people(client)
    except Exception:
        people = []
    directors = [p for p in people if p.has_role("Director")]
    holders = [p for p in people if p.holds_shares]

    # ---- 1. who the related parties are
    out = ["## 1. Basis and identification of related parties",
           f"In accordance with {_standard(engagement)}, a party is related to the Company if it controls, is jointly controlled by, or has significant "
           "influence over the Company (or vice versa), is a member of the same group, is an associate or joint venture, or is a member of the key "
           "management personnel of the Company or its parent (or a close family member or entity controlled by them)."]
    rel_rows, has_parent = [], False
    for p in holders:
        pc = _pct(p.shareholding_percentage)
        corporate = "corporate" in (p.details or "").lower()
        text = f"Shareholder holding {pc:g}%" if pc is not None else "Shareholder"
        if pc is not None and pc > 50:
            text += ", immediate parent" if corporate else ", controlling party"
            has_parent = has_parent or corporate
        elif pc is not None and pc >= 20:
            text += ", with significant influence"
        rel_rows.append((p.full_name, text))
    if directors:
        rel_rows.append((", ".join(p.full_name for p in directors), "Directors (key management personnel)"))
    known = [p.full_name.casefold() for p in people]
    for a_ in (a for _, a in _all_accounts(statements) if _is_owner_loan(a["account_name"])):
        nm = _lender_name(a_["account_name"])
        if nm.casefold() not in [r[0].casefold() for r in rel_rows] and not any(nm.casefold() in k or k in nm.casefold() for k in known):
            rel_rows.append((nm, "[relationship to the Company, e.g. entity with common shareholders]"))
    if rel_rows:
        out.append("| Related party | Relationship |")
        out += [f"| {n} | {r} |" for n, r in rel_rows]
    else:
        out.append("[List the related parties and their relationship to the Company: shareholders, directors (key management personnel), parent and fellow subsidiaries.]")
    out.append("[Add any parent or ultimate controlling party" + (" (the ultimate controlling party of the immediate parent)" if has_parent else "")
               + ", entities under common control or with common shareholders, associates and joint ventures - or state that there are none.]")

    # ---- 2 and 3. transactions and balances with shareholders (the shareholder loan accounts)
    loans = [a for _, a in _all_accounts(statements) if _is_owner_loan(a["account_name"])]
    seen, uniq = set(), []
    for a in loans:
        k = (a["account_name"] or "").strip().casefold()
        if k not in seen:
            seen.add(k)
            uniq.append(a)
    loans = uniq
    terms = (getattr(client, "shareholder_loan_terms", None) or "").strip() or client_notes.DEFAULT_LOAN_TERMS
    ccy = client_notes.currency_of(client)

    out.append("## 2. Related party transactions")
    out.append("Transactions with related parties are transfers of resources, services or obligations, whether or not a price is charged.")
    if loans:
        names = [_lender_name(a["account_name"]) for a in loans]
        many = len(loans) > 1
        start = getattr(engagement, "period_start", None)
        opening_label = f"Balance at {_date_text(start)}" if start else "Opening balance"
        closing_label = f"Balance at {_date_text(engagement.period_end)}" if getattr(engagement, "period_end", None) else "Closing balance"
        net = sum(a["current"] - a["prior"] for a in loans)
        moved = "Received in the period" if net >= 0 else "Received / (repaid) in the period"
        out.append(f"| Advances received ({ccy}) | " + " | ".join(names) + (" | Total |" if many else " |"))
        def line(label, vals, bold=False):
            cells = [label] + [_money(v) for v in vals] + ([_money(sum(vals))] if many else [])
            if bold:
                cells = [f"**{c}**" if c else c for c in cells]
            return "| " + " | ".join(cells) + " |"
        out.append(line(opening_label, [a["prior"] for a in loans]))
        out.append(line(moved, [a["current"] - a["prior"] for a in loans]))
        out.append(line(closing_label, [a["current"] for a in loans], bold=True))
        out.append("[Add any other transactions with related parties - management or technical fees, purchases or sales of goods and services, "
                   "lease or equipment charges - or delete this line.]")
    else:
        out.append("[Describe each transaction with a related party - the party, the relationship, the nature of the transaction and the amounts for "
                   "both years - or state that there were none.]")

    out.append("## 3. Outstanding balances and commitments")
    if loans:
        out.append(f"| Counterparty | Terms and security | {cur_h} | {pri_h} |")
        tc = tp = 0.0
        for a in loans:
            tc += a["current"]; tp += a["prior"]
            out.append(f"| {_lender_name(a['account_name'])} | Loan due to shareholder. {terms} | {_money(a['current'])} | {_money(a['prior'])} |")
        if len(loans) > 1:
            out.append(f"| **Total** | | **{_money(tc)}** | **{_money(tp)}** |")
    else:
        out.append("[List amounts owed by or to related parties at the reporting date, with their terms and security, or state that there were none.]")
    out.append("- **Impairment and guarantees:** [state any expense recognised in the period for bad or doubtful debts owed by related parties, and any "
               "guarantees, collateral or other commitments given or received - or \"None\"].")

    # ---- 4. key management personnel compensation
    kmp = []
    for note, a in _all_accounts(statements):
        nm = a["account_name"] or ""
        if _KMP_NAME_RE.search(nm) and _KMP_KIND_RE.search(nm) and not _is_owner_loan(nm):
            if not any(k[0] == nm.strip().casefold() for k in kmp):
                kmp.append((nm.strip().casefold(), note_item_label(nm), a["current"], a["prior"]))
    out.append("## 4. Key management personnel compensation")
    if kmp:
        out.append(f"| Benefit category | {cur_h} | {pri_h} |")
        for _, label, c, p in kmp:
            out.append(f"| {label} | {_money(c)} | {_money(p)} |")
        if len(kmp) > 1:
            out.append(f"| **Total key management personnel compensation** | **{_money(sum(k[2] for k in kmp))}** | **{_money(sum(k[3] for k in kmp))}** |")
        out.append("[Confirm these are all of the benefits paid to key management personnel - short-term employee benefits, post-employment, other "
                   "long-term, termination and share-based payments.]")
    else:
        out.append("[State the compensation paid to key management personnel for both years, by category (short-term employee benefits, "
                   "post-employment, other long-term, termination, share-based payments), or that no compensation was paid to them.]")
    return "\n".join(out)


# ------------------------------------------------------------------ reading the markup

def _segments(text):
    """The text split into (text, bold, italic, underline, gap) runs by the **, ~~ and ++ markers. `gap` is True for anything inside [square
    brackets] - an item still to be completed - so it can be highlighted wherever the note is shown or printed."""
    segs, state, buf, in_gap = [], {"**": False, "~~": False, "++": False}, "", False

    def push():
        nonlocal buf
        if buf:
            segs.append((buf, state["**"], state["~~"], state["++"], in_gap))
            buf = ""

    for part in re.split(r"(\*\*|~~|\+\+)", text):
        if part in state:
            push()
            state[part] = not state[part]
            continue
        for ch in part:
            if ch == "[" and not in_gap:
                push()
                in_gap = True
                buf = ch
            elif ch == "]" and in_gap:
                buf += ch
                push()
                in_gap = False
            else:
                buf += ch
    push()
    return segs


_DIRECTIVE_RE = re.compile(r"^((?:\^[crjl]\^|\^s[0-9.]+\^)*)")
_ALIGN_NAMES = {"c": "center", "r": "right", "j": "justify", "l": "left"}


def _peel(text):
    """A line's layout codes taken off its front: ^c^ centred, ^r^ right, ^j^ justified, ^l^ left, ^s1.5^ line spacing. Returns
    (text without them, alignment name or None, line spacing as a number or None)."""
    m = _DIRECTIVE_RE.match(text)
    align = spacing = None
    for code in re.findall(r"\^([^^]+)\^", m.group(1)):
        if code in _ALIGN_NAMES:
            align = _ALIGN_NAMES[code]
        elif code.startswith("s"):
            try:
                spacing = float(code[1:])
            except ValueError:
                pass
    return text[m.end():], align, spacing


def parse_blocks(text):
    """Blocks of a note's text: {"type": "heading"|"para"|"bullet"|"table", ...}. "segments" is a list of (text, bold, italic, underline, gap) for heading, para and
    bullet; a table has "rows" (list of rows, each a list of {"segments", "num"}) with the first row the header, and "numcols" (the figures columns). Every block but a table also has "align" (left / center / right / justify or None) and "spacing" (line spacing or None); a table cell has "align"."""
    blocks, table = [], None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if line.startswith("|") and line.endswith("|") and len(line) > 1:
            cells = [c.strip() for c in line[1:-1].split("|")]
            if table is None:
                table = {"type": "table", "rows": []}
                blocks.append(table)
            row = []
            for c in cells:
                c, align, _ = _peel(c)
                row.append({"segments": _segments(c), "align": align, "num": bool(_NUM_RE.match(re.sub(r"\*\*|~~|\+\+", "", c).strip())) and bool(c.strip())})
            table["rows"].append(row)
            continue
        table = None
        if not line:
            continue
        line, align, spacing = _peel(line)
        if line.startswith("## "):
            blocks.append({"type": "heading", "segments": _segments(line[3:].strip())})
        elif line.startswith("- "):
            blocks.append({"type": "bullet", "segments": _segments(line[2:].strip())})
        else:
            blocks.append({"type": "para", "segments": _segments(line)})
        blocks[-1]["align"], blocks[-1]["spacing"] = align, spacing
    for b in blocks:
        if b["type"] == "table":
            # A column is a figures column when a cell below the header holds a figure: the whole column (header included) is right-aligned.
            b["numcols"] = sorted({ci for row in b["rows"][1:] for ci, cell in enumerate(row) if cell["num"]})
    return blocks
