"""Working papers in the app, Word side: a .docx is shown as a page you can type into, and every edit is written back into the same .docx
(layout, letterhead, tables and styles stay exactly as the template made them - only the text changes).

Everything is addressed by a *path*: [b] is the b-th paragraph/table of the page body; after a table the path continues [row, cell, b] into
that cell, so "3.1.2.0" is the first block of cell 2 of row 1 of the table that is block 3. Paths are only valid for the file as it stands, so
the page reloads after any change that adds or removes paragraphs or rows.
"""
import base64
import copy
import html
import os
import re
import tempfile
from datetime import date

from docx import Document as DocxDocument
from docx.oxml.ns import qn

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_PX_PER_TWIP = 1 / 15.0                     # 1440 twips = 1 inch = 96 px
_HIGHLIGHT = {"yellow": "#ffff00", "green": "#00ff00", "cyan": "#00ffff", "magenta": "#ff00ff", "blue": "#0000ff", "red": "#ff0000",
              "darkBlue": "#00008b", "darkCyan": "#008b8b", "darkGreen": "#006400", "darkMagenta": "#8b008b", "darkRed": "#8b0000",
              "darkYellow": "#808000", "darkGray": "#a9a9a9", "lightGray": "#d3d3d3", "black": "#000000", "white": "#ffffff"}


# ------------------------------------------------------------------ structure helpers
def _blocks(el):
    return [c for c in el if c.tag in (qn("w:p"), qn("w:tbl"))]


def _rows(tbl):
    return [c for c in tbl if c.tag == qn("w:tr")]


def _cells(tr):
    return [c for c in tr if c.tag == qn("w:tc")]


def resolve(doc, path):
    """The paragraph / table element at `path` (a list of ints), or None."""
    el = doc.element.body
    segs = list(path)
    i = 0
    try:
        while True:
            blk = _blocks(el)[segs[i]]
            i += 1
            if i == len(segs):
                return blk
            if blk.tag != qn("w:tbl"):
                return None
            el = _cells(_rows(blk)[segs[i]])[segs[i + 1]]
            i += 2
    except (IndexError, TypeError):
        return None


def parse_path(text):
    try:
        return [int(x) for x in str(text).split(".")]
    except ValueError:
        return None


def _val(el, default=True):
    """A w:b / w:i style on-off element: present with no value = on."""
    if el is None:
        return None
    v = el.get(qn("w:val"))
    if v is None:
        return default
    return v.lower() not in ("0", "false", "off", "none")


def _run_text(r):
    out = []
    for c in r:
        if c.tag == qn("w:t"):
            out.append(c.text or "")
        elif c.tag == qn("w:tab"):
            out.append("\t")
        elif c.tag in (qn("w:br"), qn("w:cr")):
            if c.get(qn("w:type")) in (None, "textWrapping"):
                out.append("\n")
    return "".join(out)


def set_run_text(r, text):
    """Replaces a run's text, keeping its formatting (a run that holds a picture is left alone)."""
    if r.find(".//" + qn("w:drawing")) is not None or r.find(".//" + qn("w:pict")) is not None:
        return
    for c in list(r):
        if c.tag in (qn("w:t"), qn("w:tab"), qn("w:br"), qn("w:cr")):
            r.remove(c)
    from docx.oxml import OxmlElement
    parts = re.split(r"(\t|\n)", text or "")
    for part in parts:
        if part == "":
            continue
        if part == "\t":
            r.append(OxmlElement("w:tab"))
        elif part == "\n":
            r.append(OxmlElement("w:br"))
        else:
            t = OxmlElement("w:t")
            t.text = part
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            r.append(t)


def para_runs(p):
    """Every text run of a paragraph in reading order (including those inside hyperlinks)."""
    return [r for r in p.iter(qn("w:r")) if r.find(qn("w:instrText")) is None and r.find(qn("w:fldChar")) is None]


def para_text(p):
    return "".join(_run_text(r) for r in para_runs(p))


# ------------------------------------------------------------------ styles
class _Styles:
    def __init__(self, doc):
        self.doc = doc
        root = doc.styles.element
        self.by_id = {s.get(qn("w:styleId")): s for s in root.findall(qn("w:style"))}
        dd = root.find(qn("w:docDefaults"))
        self.default_rpr = {}
        self.default_ppr = {}
        if dd is not None:
            rpr = dd.find(".//" + qn("w:rPrDefault") + "/" + qn("w:rPr"))
            self.default_rpr = rpr_props(rpr)
            ppr = dd.find(".//" + qn("w:pPrDefault") + "/" + qn("w:pPr"))
            self.default_ppr = ppr_props(ppr)
        self.default_para_style = None
        for s in self.by_id.values():
            if s.get(qn("w:type")) == "paragraph" and s.get(qn("w:default")) in ("1", "true"):
                self.default_para_style = s.get(qn("w:styleId"))

    def chain(self, style_id):
        out, seen = [], set()
        while style_id and style_id in self.by_id and style_id not in seen:
            seen.add(style_id)
            s = self.by_id[style_id]
            out.append(s)
            b = s.find(qn("w:basedOn"))
            style_id = b.get(qn("w:val")) if b is not None else None
        return list(reversed(out))

    def rpr(self, style_id):
        d = {}
        for s in self.chain(style_id):
            d.update(rpr_props(s.find(qn("w:rPr"))))
        return d

    def ppr(self, style_id):
        d = {}
        for s in self.chain(style_id):
            d.update(ppr_props(s.find(qn("w:pPr"))))
        return d

    def name(self, style_id):
        st = self.by_id.get(style_id)
        n = st.find(qn("w:name")) if st is not None else None
        return (n.get(qn("w:val")) or "").lower() if n is not None else ""

    def outline(self, style_id):
        out = None
        for s_ in self.chain(style_id):
            o = s_.find(qn("w:pPr") + "/" + qn("w:outlineLvl"))
            if o is not None and (o.get(qn("w:val")) or "").isdigit():
                out = int(o.get(qn("w:val")))
        return out

    def numpr(self, style_id):
        """(numId, ilvl) a paragraph style carries, or None."""
        out = None
        for s in self.chain(style_id):
            n = _numpr(s.find(qn("w:pPr")))
            if n is not None:
                out = n
        return out

    def borders(self, style_id):
        d = {}
        for s in self.chain(style_id):
            tp = s.find(qn("w:tblPr"))
            if tp is not None:
                b = tp.find(qn("w:tblBorders"))
                if b is not None:
                    d.update(border_props(b))
        return d


def rpr_props(rpr):
    d = {}
    if rpr is None:
        return d
    for tag, key in (("w:b", "bold"), ("w:i", "italic"), ("w:strike", "strike"), ("w:caps", "caps"), ("w:smallCaps", "smallcaps")):
        v = _val(rpr.find(qn(tag)))
        if v is not None:
            d[key] = v
    u = rpr.find(qn("w:u"))
    if u is not None:
        d["underline"] = (u.get(qn("w:val")) or "single") != "none"
    c = rpr.find(qn("w:color"))
    if c is not None and c.get(qn("w:val")) not in (None, "auto"):
        d["color"] = "#" + c.get(qn("w:val"))
    sz = rpr.find(qn("w:sz"))
    if sz is not None and sz.get(qn("w:val")):
        try:
            d["size"] = int(sz.get(qn("w:val"))) / 2.0
        except ValueError:
            pass
    f = rpr.find(qn("w:rFonts"))
    if f is not None:
        name = f.get(qn("w:ascii")) or f.get(qn("w:hAnsi"))
        if name:
            d["font"] = name
    h = rpr.find(qn("w:highlight"))
    if h is not None and h.get(qn("w:val")) in _HIGHLIGHT:
        d["bg"] = _HIGHLIGHT[h.get(qn("w:val"))]
    sh = rpr.find(qn("w:shd"))
    if sh is not None and sh.get(qn("w:fill")) not in (None, "auto"):
        d["bg"] = "#" + sh.get(qn("w:fill"))
    va = rpr.find(qn("w:vertAlign"))
    if va is not None:
        d["vert"] = va.get(qn("w:val"))
    return d


def ppr_props(ppr):
    d = {}
    if ppr is None:
        return d
    jc = ppr.find(qn("w:jc"))
    if jc is not None:
        d["align"] = {"both": "justify", "center": "center", "right": "right", "end": "right", "left": "left", "start": "left"}.get(jc.get(qn("w:val")), "left")
    ind = ppr.find(qn("w:ind"))
    if ind is not None:
        for k, a in (("left", "w:left"), ("left", "w:start"), ("right", "w:right"), ("first", "w:firstLine"), ("hanging", "w:hanging")):
            v = ind.get(qn(a))
            if v:
                try:
                    d["ind_" + k] = int(v) * _PX_PER_TWIP
                except ValueError:
                    pass
    sp = ppr.find(qn("w:spacing"))
    if sp is not None:
        for k, a in (("before", "w:before"), ("after", "w:after")):
            v = sp.get(qn(a))
            if v:
                try:
                    d["sp_" + k] = int(v) * _PX_PER_TWIP
                except ValueError:
                    pass
        line, rule = sp.get(qn("w:line")), sp.get(qn("w:lineRule"))
        if line:
            try:
                if rule in (None, "auto"):
                    d["line"] = int(line) / 240.0
                else:
                    d["line_px"] = int(line) * _PX_PER_TWIP
            except ValueError:
                pass
    sh = ppr.find(qn("w:shd"))
    if sh is not None and sh.get(qn("w:fill")) not in (None, "auto"):
        d["bg"] = "#" + sh.get(qn("w:fill"))
    pb = ppr.find(qn("w:pBdr"))
    if pb is not None:
        d["borders"] = border_props(pb)
    npr = ppr.find(qn("w:numPr"))
    if npr is not None:
        nid = npr.find(qn("w:numId"))
        d["list"] = not (nid is not None and nid.get(qn("w:val")) == "0")
    if ppr.find(qn("w:pageBreakBefore")) is not None and _val(ppr.find(qn("w:pageBreakBefore"))):
        d["pb"] = True
    tb = ppr.find(qn("w:tabs"))
    if tb is not None:
        stops = []
        for t in tb.findall(qn("w:tab")):
            kind = t.get(qn("w:val")) or "left"
            try:
                pos = int(t.get(qn("w:pos"))) * _PX_PER_TWIP
            except (TypeError, ValueError):
                continue
            if kind != "clear":
                stops.append((pos, kind))
        d["tabs"] = sorted(stops)
    return d


def border_props(el):
    out = {}
    for side in ("top", "left", "bottom", "right", "start", "end", "insideH", "insideV"):
        b = el.find(qn("w:" + side))
        if b is None:
            continue
        val = b.get(qn("w:val"))
        if val in (None, "nil", "none"):
            out[side] = None
            continue
        try:
            w = max(1, round(int(b.get(qn("w:sz")) or 4) / 8 * 1.333))
        except ValueError:
            w = 1
        color = b.get(qn("w:color"))
        out[side] = f"{w}px solid {'#' + color if color and color != 'auto' else '#000'}"
    return out


def _css_run(props):
    css = []
    if props.get("bold"):
        css.append("font-weight:700")
    if props.get("italic"):
        css.append("font-style:italic")
    deco = []
    if props.get("underline"):
        deco.append("underline")
    if props.get("strike"):
        deco.append("line-through")
    if deco:
        css.append("text-decoration:" + " ".join(deco))
    if props.get("color"):
        css.append("color:" + props["color"])
    if props.get("size"):
        css.append("font-size:%.1fpt" % props["size"])
    if props.get("font"):
        css.append("font-family:'%s',Calibri,Arial,sans-serif" % props["font"].replace("'", ""))
    if props.get("bg"):
        css.append("background:" + props["bg"])
    if props.get("caps"):
        css.append("text-transform:uppercase")
    if props.get("smallcaps"):
        css.append("font-variant:small-caps")
    if props.get("vert") == "superscript":
        css.append("vertical-align:super;font-size:smaller")
    elif props.get("vert") == "subscript":
        css.append("vertical-align:sub;font-size:smaller")
    return ";".join(css)


# ------------------------------------------------------------------ rendering
def _numpr(ppr):
    """(numId, ilvl or None) from a w:pPr, or None when it has no numbering."""
    if ppr is None:
        return None
    n = ppr.find(qn("w:numPr"))
    if n is None:
        return None
    i, d = n.find(qn("w:ilvl")), n.find(qn("w:numId"))
    lvl = None
    if i is not None and (i.get(qn("w:val")) or "").isdigit():
        lvl = int(i.get(qn("w:val")))
    return (d.get(qn("w:val")) if d is not None else None, lvl)


def _numbering_root(doc):
    try:
        from docx.opc.constants import RELATIONSHIP_TYPE as RT
        return doc.part.part_related_by(RT.NUMBERING).element
    except Exception:
        return None


_ROMAN = [(1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")]


def _fmt_number(n, fmt):
    if fmt == "none":
        return ""
    if fmt == "decimalZero":
        return "%02d" % n
    if fmt in ("lowerLetter", "upperLetter"):
        out, m = "", max(n, 1)
        while m > 0:
            m, r = divmod(m - 1, 26)
            out = chr(97 + r) + out
        return out.upper() if fmt == "upperLetter" else out
    if fmt in ("lowerRoman", "upperRoman"):
        out, m = "", max(n, 1)
        for v, sym in _ROMAN:
            while m >= v:
                out += sym
                m -= v
        return out.upper() if fmt == "upperRoman" else out
    return str(n)


class _Numbering:
    """Bullets and numbers as Word defines them (numbering.xml): the text in front of each list paragraph, and its indent. Labels are
    counted in reading order, so every paragraph must be passed through label() exactly once and in document order."""

    def __init__(self, doc):
        self.abs, self.nums, self.counters, self.started = {}, {}, {}, set()
        root = _numbering_root(doc)
        if root is None:
            return
        for an in root.findall(qn("w:abstractNum")):
            levels = {}
            for lv in an.findall(qn("w:lvl")):
                try:
                    il = int(lv.get(qn("w:ilvl")) or 0)
                except ValueError:
                    continue
                fmt = lv.find(qn("w:numFmt"))
                txt = lv.find(qn("w:lvlText"))
                st = lv.find(qn("w:start"))
                ind = lv.find(qn("w:pPr") + "/" + qn("w:ind"))
                left = hang = 0.0
                if ind is not None:
                    try:
                        left = int(ind.get(qn("w:left")) or ind.get(qn("w:start")) or 0) * _PX_PER_TWIP
                        hang = int(ind.get(qn("w:hanging")) or 0) * _PX_PER_TWIP
                    except ValueError:
                        pass
                try:
                    start = int(st.get(qn("w:val"))) if st is not None else 1
                except (TypeError, ValueError):
                    start = 1
                levels[il] = {"fmt": fmt.get(qn("w:val")) if fmt is not None else "decimal", "text": txt.get(qn("w:val")) if txt is not None else "%1.",
                              "start": start, "left": left, "hanging": hang}
            self.abs[an.get(qn("w:abstractNumId"))] = levels
        for n in root.findall(qn("w:num")):
            a = n.find(qn("w:abstractNumId"))
            ov = {}
            for o in n.findall(qn("w:lvlOverride")):
                so = o.find(qn("w:startOverride"))
                if so is not None:
                    try:
                        ov[int(o.get(qn("w:ilvl")) or 0)] = int(so.get(qn("w:val")))
                    except (TypeError, ValueError):
                        pass
            self.nums[n.get(qn("w:numId"))] = (a.get(qn("w:val")) if a is not None else None, ov)

    def level(self, num_id, ilvl):
        ab = self.nums.get(num_id)
        if not ab or ab[0] not in self.abs:
            return None
        return self.abs[ab[0]].get(ilvl)

    def label(self, num_id, ilvl):
        lv = self.level(num_id, ilvl)
        if lv is None:
            return None
        abs_id, ov = self.nums[num_id]
        c = self.counters.setdefault(abs_id, [None] * 9)
        if num_id not in self.started:
            self.started.add(num_id)
            for k, v in ov.items():
                if 0 <= k < 9:
                    c[k] = v - 1
                    for j in range(k + 1, 9):
                        c[j] = None
        if lv["fmt"] == "bullet":
            txt = lv["text"] or "\u2022"
            return "".join("\u2022" if 0xF000 <= ord(ch) <= 0xF0FF else ch for ch in txt)
        c[ilvl] = (c[ilvl] if c[ilvl] is not None else lv["start"] - 1) + 1
        for j in range(ilvl + 1, 9):
            c[j] = None

        def one(m):
            k = int(m.group(1)) - 1
            if not 0 <= k < 9:
                return ""
            lk = self.abs[abs_id].get(k) or lv
            val = c[k] if c[k] is not None else lk["start"]
            return _fmt_number(val, lk["fmt"])
        return re.sub(r"%(\d)", one, lv["text"] or "%1.")


class _Ctx:
    def __init__(self, doc):
        self.doc = doc
        self.styles = _Styles(doc)
        self.num = _Numbering(doc)
        self.in_hf = False
        self.images = {}
        self.read_only_count = 0

    def para_style_id(self, p):
        ppr = p.find(qn("w:pPr"))
        sid = None
        if ppr is not None and ppr.find(qn("w:pStyle")) is not None:
            sid = ppr.find(qn("w:pStyle")).get(qn("w:val"))
        return sid or self.styles.default_para_style

    def heading_level(self, p):
        """1-9 for a heading (style 'heading N' or an outline level), else None."""
        sid = self.para_style_id(p)
        m = re.fullmatch(r"heading (\d)", self.styles.name(sid))
        if m:
            return int(m.group(1))
        ppr = p.find(qn("w:pPr"))
        o = ppr.find(qn("w:outlineLvl")) if ppr is not None else None
        if o is not None and (o.get(qn("w:val")) or "").isdigit():
            return int(o.get(qn("w:val"))) + 1 if int(o.get(qn("w:val"))) < 9 else None
        ol = self.styles.outline(sid)
        return ol + 1 if ol is not None and ol < 9 else None

    def toc_level(self, p):
        m = re.fullmatch(r"toc (\d)", self.styles.name(self.para_style_id(p)))
        return int(m.group(1)) if m else None

    def para_list(self, p):
        """(numId, ilvl) when the paragraph is a list item (numbering of its own or from its style), else None."""
        direct = _numpr(p.find(qn("w:pPr")))
        st = self.styles.numpr(self.para_style_id(p))
        num_id = direct[0] if direct and direct[0] is not None else (st[0] if st else None)
        if num_id in (None, "0"):
            return None
        ilvl = direct[1] if direct and direct[1] is not None else (st[1] if st and st[1] is not None else 0)
        return num_id, ilvl

    def image_uri(self, rid, part=None):
        part = part or self.doc.part
        key = (id(part), rid)
        if key not in self.images:
            try:
                ip = part.related_parts[rid]
                mime = getattr(ip, "content_type", "image/png")
                self.images[key] = f"data:{mime};base64,{base64.b64encode(ip.blob).decode()}"
            except Exception:
                self.images[key] = ""
        return self.images[key]


def _run_html(ctx, p, r, idx, base, part=None):
    """One run as a span. Pictures are shown but not editable."""
    props = dict(base)
    rs = r.find(qn("w:rPr"))
    if rs is not None:
        rst = rs.find(qn("w:rStyle"))
        if rst is not None:
            props.update(ctx.styles.rpr(rst.get(qn("w:val"))))
        props.update(rpr_props(rs))
    css = _css_run(props)
    pics = []
    for blip in r.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}blip"):
        rid = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
        if not rid:
            continue
        w = h = None
        ext = None
        for e in r.iter("{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}extent"):
            ext = e
            break
        size = ""
        if ext is not None:
            try:
                size = f' style="width:{int(ext.get("cx")) / 9525:.0f}px;height:auto;max-width:100%"'
            except (TypeError, ValueError):
                pass
        uri = ctx.image_uri(rid, part)
        if uri:
            pics.append(f'<img src="{uri}"{size} alt="">')
    if pics:
        return f'<span class="wr pic" contenteditable="false" data-r="{idx}">{"".join(pics)}</span>'
    text = _run_text(r)
    if text == "":
        return f'<span class="wr" data-r="{idx}"{(" style=" + chr(34) + html.escape(css, quote=True) + chr(34)) if css else ""}></span>'
    return f'<span class="wr" data-r="{idx}"{(" style=" + chr(34) + html.escape(css, quote=True) + chr(34)) if css else ""}>{html.escape(text)}</span>'


def _para_html(ctx, p, path, in_table=False, part=None):
    ppr_el = p.find(qn("w:pPr"))
    style_id = None
    if ppr_el is not None and ppr_el.find(qn("w:pStyle")) is not None:
        style_id = ppr_el.find(qn("w:pStyle")).get(qn("w:val"))
    style_id = style_id or ctx.styles.default_para_style
    pp = dict(ctx.styles.default_ppr)
    pp.update(ctx.styles.ppr(style_id))
    pp.update(ppr_props(ppr_el))
    label = None
    nl = None if ctx.in_hf else ctx.para_list(p)
    if nl:
        lv = ctx.num.level(*nl)
        if lv is not None:
            label = ctx.num.label(*nl)
            direct = ppr_props(ppr_el)
            pp["ind_left"] = direct.get("ind_left", lv["left"])
            pp["ind_hanging"] = direct.get("ind_hanging", lv["hanging"])
            pp.pop("ind_first", None)
            pp["list"] = True
    if pp.get("list") and label is None and not ctx.in_hf:
        label = "\u2022"
    base = dict(ctx.styles.default_rpr)
    base.update(ctx.styles.rpr(style_id))
    css = []
    if pp.get("align"):
        css.append("text-align:" + pp["align"])
    if pp.get("ind_left"):
        css.append("padding-left:%.0fpx" % pp["ind_left"])
    if pp.get("ind_hanging") and not pp.get("list"):
        css.append("text-indent:-%.0fpx" % pp["ind_hanging"])
    elif pp.get("ind_first"):
        css.append("text-indent:%.0fpx" % pp["ind_first"])
    css.append("margin:%.0fpx 0 %.0fpx" % (0 if in_table else pp.get("sp_before", 0), 2 if in_table else max(pp.get("sp_after", 0), 2)))
    if pp.get("line"):
        css.append("line-height:%.2f" % max(pp["line"], 1.0))
    stops = [x for x in (pp.get("tabs") or []) if x[1] in ("left", "start", "num", "decimal", "center", "right", "end")]
    if stops:
        # the page can only draw evenly spaced stops: the first stop, measured from where the text starts (after the indent)
        gap = stops[0][0] - (pp.get("ind_left") or 0)
        css.append("tab-size:%.0fpx" % (abs(gap) if abs(gap) >= 8 else max(pp.get("ind_left") or 0, 48)))
    if pp.get("bg"):
        css.append("background:" + pp["bg"])
    for side, v in (pp.get("borders") or {}).items():
        if v and side in ("top", "bottom", "left", "right"):
            css.append(f"border-{side}:{v}")
    if base.get("size"):
        css.append("font-size:%.1fpt" % base["size"])
    if base.get("font"):
        css.append("font-family:'%s',Calibri,Arial,sans-serif" % base["font"].replace("'", ""))
    if base.get("color"):
        css.append("color:" + base["color"])
    runs = para_runs(p)
    inner = "".join(_run_html(ctx, p, r, i, base, part) for i, r in enumerate(runs))
    tl = None if ctx.in_hf else ctx.toc_level(p)
    if tl and "\t" in para_text(p):
        full = para_text(p)
        left, right = full.rsplit("\t", 1)
        css2 = [c for c in css if not c.startswith(("tab-size", "text-indent"))]
        return (f'<div class="wp-p toc" contenteditable="false" data-path="{".".join(map(str, path))}" data-toc="{tl}" '
                f'data-style="{html.escape(style_id or "", quote=True)}" style="{html.escape(";".join(css2), quote=True)}">'
                f'<span class="tt">{html.escape(left.replace(chr(9), " "))}</span><span class="tl"></span><span class="tp">{html.escape(right)}</span></div>')
    marker = ""
    hl = None if ctx.in_hf else ctx.heading_level(p)
    if hl and hl <= 3:
        marker += f' data-heading="{hl}"'
    if label is not None:
        marker += f' data-list="1" data-label="{html.escape(label, quote=True)}"'
        css.append("--lab:%.0fpx" % max((pp.get("ind_left") or 0) - (pp.get("ind_hanging") or 0), 0))
    if pp.get("pb"):
        marker += ' data-pb="1"'
    marker += f' data-style="{html.escape(style_id or "", quote=True)}"'
    has_pic = any(r.find(".//{http://schemas.openxmlformats.org/drawingml/2006/main}blip") is not None for r in runs)
    editable = "false" if (has_pic and not para_text(p).strip()) else "true"
    placeholder = "" if inner.replace("<span", "").strip() and para_text(p) else " empty"
    return (f'<div class="wp-p{placeholder}" contenteditable="{editable}" data-path="{".".join(map(str, path))}"{marker} '
            f'style="{html.escape(";".join(css), quote=True)}" spellcheck="true">{inner}</div>')


def _cell_borders(tbl_borders, tc):
    out = dict(tbl_borders)
    tcp = tc.find(qn("w:tcPr"))
    if tcp is not None:
        b = tcp.find(qn("w:tcBorders"))
        if b is not None:
            out.update(border_props(b))
    return out


def _table_html(ctx, tbl, path, part=None):
    tp = tbl.find(qn("w:tblPr"))
    style_id = None
    if tp is not None and tp.find(qn("w:tblStyle")) is not None:
        style_id = tp.find(qn("w:tblStyle")).get(qn("w:val"))
    tb = dict(ctx.styles.borders(style_id)) if style_id else {}
    if tp is not None and tp.find(qn("w:tblBorders")) is not None:
        tb.update(border_props(tp.find(qn("w:tblBorders"))))
    grid = tbl.find(qn("w:tblGrid"))
    widths = []
    if grid is not None:
        for gc in grid.findall(qn("w:gridCol")):
            try:
                widths.append(int(gc.get(qn("w:w"))) * _PX_PER_TWIP)
            except (TypeError, ValueError):
                widths.append(0)
    total = sum(widths) or 0
    rows = _rows(tbl)
    # rowspan from vMerge
    spans = {}
    colpos = []
    for ri, tr in enumerate(rows):
        pos = 0
        cp = []
        for ci, tc in enumerate(_cells(tr)):
            tcp = tc.find(qn("w:tcPr"))
            gs = 1
            vm = None
            if tcp is not None:
                g = tcp.find(qn("w:gridSpan"))
                if g is not None:
                    try:
                        gs = int(g.get(qn("w:val")))
                    except (TypeError, ValueError):
                        gs = 1
                v = tcp.find(qn("w:vMerge"))
                if v is not None:
                    vm = v.get(qn("w:val")) or "continue"
            cp.append((pos, gs, vm))
            pos += gs
        colpos.append(cp)
    for ri, cp in enumerate(colpos):
        for ci, (pos, gs, vm) in enumerate(cp):
            if vm == "restart":
                n = 1
                for rj in range(ri + 1, len(colpos)):
                    nxt = [x for x in colpos[rj] if x[0] == pos]
                    if nxt and nxt[0][2] == "continue":
                        n += 1
                    else:
                        break
                spans[(ri, ci)] = n
    out = [f'<table class="wp-t" data-path="{".".join(map(str, path))}" style="width:{total:.0f}px;max-width:100%">']
    if widths:
        out.append("<colgroup>" + "".join(f'<col style="width:{w:.0f}px">' for w in widths) + "</colgroup>")
    for ri, tr in enumerate(rows):
        out.append(f'<tr data-row="{ri}">')
        for ci, tc in enumerate(_cells(tr)):
            pos, gs, vm = colpos[ri][ci]
            if vm == "continue":
                continue
            tcp = tc.find(qn("w:tcPr"))
            css = []
            attrs = ""
            if gs > 1:
                attrs += f' colspan="{gs}"'
            if (ri, ci) in spans:
                attrs += f' rowspan="{spans[(ri, ci)]}"'
            if tcp is not None:
                shd = tcp.find(qn("w:shd"))
                if shd is not None and shd.get(qn("w:fill")) not in (None, "auto"):
                    css.append("background:#" + shd.get(qn("w:fill")))
                va = tcp.find(qn("w:vAlign"))
                if va is not None:
                    css.append("vertical-align:" + {"center": "middle", "bottom": "bottom"}.get(va.get(qn("w:val")), "top"))
            bd = _cell_borders(tb, tc)
            for side, key in (("top", "top"), ("bottom", "bottom"), ("left", "left"), ("right", "right")):
                v = bd[key] if key in bd else bd.get({"top": "insideH", "bottom": "insideH", "left": "insideV", "right": "insideV"}[key])
                if v:
                    css.append(f"border-{side}:{v}")
            inner = []
            for bi, blk in enumerate(_blocks(tc)):
                bp = path + [ri, ci, bi]
                if blk.tag == qn("w:tbl"):
                    inner.append(_table_html(ctx, blk, bp, part))
                else:
                    inner.append(_para_html(ctx, blk, bp, True, part))
            out.append(f'<td{attrs} style="{html.escape(";".join(css), quote=True)}">{"".join(inner)}</td>')
        out.append("</tr>")
    out.append("</table>")
    return "".join(out)


def _header_footer_html(ctx, container):
    """Text/pictures of a header or footer, shown read-only (they repeat on every page of the downloaded file)."""
    parts = []
    ctx.in_hf = True
    try:
        for blk in _blocks(container._element):
            if blk.tag == qn("w:p"):
                txt = para_text(blk).strip()
                pics = [r for r in blk.iter(qn("w:r")) if r.find(".//{http://schemas.openxmlformats.org/drawingml/2006/main}blip") is not None]
                if txt or pics:
                    html_p = _para_html(ctx, blk, [0], True, container.part)
                    html_p = html_p.replace('contenteditable="true"', 'contenteditable="false"').replace('class="wp-p', 'class="wp-p ro')
                    parts.append(html_p)
    except Exception:
        return ""
    finally:
        ctx.in_hf = False
    return "".join(parts)


def render_page(doc):
    """(html, page_width_px) for the editor: header, body, footer."""
    ctx = _Ctx(doc)
    sec = doc.sections[0]
    try:
        width = (sec.page_width - sec.left_margin - sec.right_margin) / 914400.0 * 96
    except Exception:
        width = 700
    width = max(480, min(width, 900))
    body = doc.element.body
    parts = []
    head = _header_footer_html(ctx, sec.header) if not sec.header.is_linked_to_previous else ""
    if head:
        parts.append(f'<div class="wp-hf">{head}</div>')
    for bi, blk in enumerate(_blocks(body)):
        if blk.tag == qn("w:tbl"):
            parts.append(_table_html(ctx, blk, [bi]))
        else:
            parts.append(_para_html(ctx, blk, [bi]))
    foot = _header_footer_html(ctx, sec.footer) if not sec.footer.is_linked_to_previous else ""
    if foot:
        parts.append(f'<div class="wp-hf wp-foot">{foot}</div>')
    return "".join(parts), width


# ------------------------------------------------------------------ editing
_RPR_ORDER = ["rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike", "dstrike", "outline", "shadow", "emboss", "imprint", "noProof",
              "snapToGrid", "vanish", "webHidden", "color", "spacing", "w", "kern", "position", "sz", "szCs", "highlight", "u", "effect", "bdr", "shd",
              "fitText", "vertAlign", "rtl", "cs", "em", "lang", "eastAsianLayout", "specVanish", "oMath"]
_PPR_ORDER = ["pStyle", "keepNext", "keepLines", "pageBreakBefore", "framePr", "widowControl", "numPr", "suppressLineNumbers", "pBdr", "shd", "tabs",
              "suppressAutoHyphens", "kinsoku", "wordWrap", "overflowPunct", "topLinePunct", "autoSpaceDE", "autoSpaceDN", "bidi", "adjustRightInd",
              "snapToGrid", "spacing", "ind", "contextualSpacing", "mirrorIndents", "suppressOverlap", "jc", "textDirection", "textAlignment",
              "textboxTightWrap", "outlineLvl", "divId", "cnfStyle", "rPr", "sectPr", "pPrChange"]
_HIGHLIGHT_BY_HEX = {v.lstrip("#").upper(): k for k, v in _HIGHLIGHT.items()}
_HEX6 = re.compile(r"[0-9a-fA-F]{6}")


def _sort_children(el, order):
    """Word is strict about the order of the children of rPr / pPr, so they are always put back in schema order."""
    idx = {qn("w:" + t): i for i, t in enumerate(order)}
    kids = list(el)
    srt = sorted(kids, key=lambda c: idx.get(c.tag, len(order)))
    if kids != srt:
        for c in kids:
            el.remove(c)
        for c in srt:
            el.append(c)


def _seg_rpr(template, seg):
    """The w:rPr for one formatted piece {t, b, i, u, k, v, c, s, f, h} - the paragraph's first run is the starting point."""
    from docx.oxml import OxmlElement
    rpr = copy.deepcopy(template) if template is not None else OxmlElement("w:rPr")
    if set(seg) <= {"t"}:                       # plain text only (assistant inserts): keep the look of the paragraph as it is
        return rpr
    for tag in ("w:b", "w:bCs", "w:i", "w:iCs", "w:u", "w:color", "w:sz", "w:szCs", "w:strike", "w:highlight", "w:shd", "w:vertAlign"):
        for x in rpr.findall(qn(tag)):
            rpr.remove(x)
    font = seg.get("f")
    if font and re.fullmatch(r"[A-Za-z0-9 _.\-&()]{1,60}", str(font)):
        for x in rpr.findall(qn("w:rFonts")):
            rpr.remove(x)
        rf = OxmlElement("w:rFonts")
        for a in ("ascii", "hAnsi", "cs"):
            rf.set(qn("w:" + a), font)
        rpr.append(rf)
    if seg.get("b"):
        rpr.append(OxmlElement("w:b"))
    if seg.get("i"):
        rpr.append(OxmlElement("w:i"))
    if seg.get("k"):
        rpr.append(OxmlElement("w:strike"))
    if seg.get("u"):
        u = OxmlElement("w:u")
        u.set(qn("w:val"), "single")
        rpr.append(u)
    if seg.get("c") and _HEX6.fullmatch(str(seg["c"])):
        c = OxmlElement("w:color")
        c.set(qn("w:val"), seg["c"].upper())
        rpr.append(c)
    if seg.get("s"):
        try:
            half = str(int(round(float(seg["s"]) * 2)))
            for tag in ("w:sz", "w:szCs"):
                sz = OxmlElement(tag)
                sz.set(qn("w:val"), half)
                rpr.append(sz)
        except (TypeError, ValueError):
            pass
    if seg.get("h") and _HEX6.fullmatch(str(seg["h"])):
        hx = seg["h"].upper()
        if hx in _HIGHLIGHT_BY_HEX:
            h = OxmlElement("w:highlight")
            h.set(qn("w:val"), _HIGHLIGHT_BY_HEX[hx])
            rpr.append(h)
        else:
            sh = OxmlElement("w:shd")
            sh.set(qn("w:val"), "clear")
            sh.set(qn("w:color"), "auto")
            sh.set(qn("w:fill"), hx)
            rpr.append(sh)
    if seg.get("v") in ("super", "sub"):
        va = OxmlElement("w:vertAlign")
        va.set(qn("w:val"), "superscript" if seg["v"] == "super" else "subscript")
        rpr.append(va)
    _sort_children(rpr, _RPR_ORDER)
    return rpr


def _segments_to_runs(p, segments, keep_empty=False, template=None):
    """Rewrites an edited paragraph from formatted pieces [{t, b, i, u, k, v, c, s, f, h}] - used when the typed text no longer lines up with
    the original runs (bold applied, text pasted over several runs ...). keep_empty leaves an empty run carrying the formatting of the first
    piece when there is no text at all (a new, empty paragraph keeps the look of the one it came from)."""
    from docx.oxml import OxmlElement
    runs = para_runs(p)
    tpl = None
    if template is not None:
        tpl = template
    else:
        for r in runs:
            if r.find(".//" + qn("w:drawing")) is None:
                tpl = r.find(qn("w:rPr"))
                break
    keep_pics = [r for r in runs if r.find(".//" + qn("w:drawing")) is not None]
    for r in runs:
        if r not in keep_pics:
            parent = r.getparent()
            parent.remove(r)
    added = 0
    for seg in segments:
        text = seg.get("t", "")
        if text == "":
            continue
        r = OxmlElement("w:r")
        r.append(_seg_rpr(tpl, seg))
        set_run_text(r, text)
        p.append(r)
        added += 1
    if not added and keep_empty and segments:
        r = OxmlElement("w:r")
        r.append(_seg_rpr(tpl, segments[0]))
        p.append(r)


def apply_changes(doc, changes):
    """changes: [{"path": "3.1.0.0", "runs": {"0": "text", ...}}  or  {"path": ..., "segments": [...]}]. Returns how many paragraphs changed."""
    n = 0
    for ch in changes or []:
        path = parse_path(ch.get("path"))
        p = resolve(doc, path) if path else None
        if p is None or p.tag != qn("w:p"):
            continue
        if "runs" in ch:
            runs = para_runs(p)
            for k, text in (ch["runs"] or {}).items():
                try:
                    r = runs[int(k)]
                except (ValueError, IndexError):
                    continue
                if _run_text(r) != text:
                    set_run_text(r, text)
                    n += 1
        elif "segments" in ch:
            _segments_to_runs(p, ch["segments"] or [])
            n += 1
    return n


def _clear_texts(el):
    """A copy of a paragraph / row with its text emptied (formatting kept) - used for 'add row' and 'add paragraph'."""
    for p in el.iter(qn("w:p")):
        runs = para_runs(p)
        first = True
        for r in runs:
            if r.find(".//" + qn("w:drawing")) is not None:
                r.getparent().remove(r)
                continue
            if first:
                set_run_text(r, "")
                first = False
            else:
                r.getparent().remove(r)


def structural(doc, op, path_text):
    """add/delete a row or a paragraph. Returns (ok, message)."""
    path = parse_path(path_text)
    el = resolve(doc, path) if path else None
    if el is None:
        return False, "That place is no longer in the paper - reload the page."
    if op in ("row_add", "row_delete"):
        if len(path) < 4:
            return False, "Click inside a table cell first."
        tbl = resolve(doc, path[:-3])
        tr = _rows(tbl)[path[-3]]
        if op == "row_add":
            new = copy.deepcopy(tr)
            _clear_texts(new)
            tr.addnext(new)
            return True, "Row added."
        if len(_rows(tbl)) <= 1:
            return False, "A table needs at least one row."
        tr.getparent().remove(tr)
        return True, "Row deleted."
    if op == "para_add":
        if el.tag != qn("w:p"):
            return False, "Click in a paragraph first."
        new = copy.deepcopy(el)
        _clear_texts(new)
        el.addnext(new)
        return True, "Paragraph added."
    if op == "para_delete":
        if el.tag != qn("w:p"):
            return False, "Click in a paragraph first."
        parent = el.getparent()
        if len([c for c in parent if c.tag == qn("w:p")]) <= 1 and parent.tag == qn("w:tc"):
            _clear_texts(el)
            return True, "Paragraph cleared."
        parent.remove(el)
        return True, "Paragraph deleted."
    return False, "Unknown action."


# ------------------------------------------------------------------ paragraph formatting (styles, alignment, lists, indent, spacing)
NAVY = "1B2A41"
_STYLE_SPECS = {
    "Title": ("title", '<w:pPr><w:spacing w:before="0" w:after="160"/><w:contextualSpacing/></w:pPr>'
                       f'<w:rPr><w:b/><w:bCs/><w:color w:val="{NAVY}"/><w:sz w:val="52"/><w:szCs w:val="52"/></w:rPr>'),
    "Heading1": ("heading 1", '<w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="280" w:after="100"/><w:outlineLvl w:val="0"/></w:pPr>'
                              f'<w:rPr><w:b/><w:bCs/><w:color w:val="{NAVY}"/><w:sz w:val="32"/><w:szCs w:val="32"/></w:rPr>'),
    "Heading2": ("heading 2", '<w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="220" w:after="80"/><w:outlineLvl w:val="1"/></w:pPr>'
                              f'<w:rPr><w:b/><w:bCs/><w:color w:val="{NAVY}"/><w:sz w:val="26"/><w:szCs w:val="26"/></w:rPr>'),
    "Heading3": ("heading 3", '<w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="160" w:after="60"/><w:outlineLvl w:val="2"/></w:pPr>'
                              f'<w:rPr><w:b/><w:bCs/><w:color w:val="{NAVY}"/><w:sz w:val="23"/><w:szCs w:val="23"/></w:rPr>'),
}
PARA_STYLES = ["Normal", "Title", "Heading1", "Heading2", "Heading3"]


def style_id_for(doc, key):
    """The style id to use for 'Normal' (None - no pStyle needed), 'Title', 'Heading1'..'Heading3': the document's own style when it has one,
    otherwise a style is added to it first."""
    if key == "Normal":
        return None
    if key not in _STYLE_SPECS:
        return None
    name, body = _STYLE_SPECS[key]
    root = doc.styles.element
    for st in root.findall(qn("w:style")):
        n = st.find(qn("w:name"))
        if st.get(qn("w:type")) == "paragraph" and n is not None and (n.get(qn("w:val")) or "").lower() == name:
            return st.get(qn("w:styleId"))
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    xml = (f'<w:style {nsdecls("w")} w:type="paragraph" w:styleId="{key}"><w:name w:val="{name}"/><w:basedOn w:val="Normal"/>'
           f'<w:next w:val="Normal"/><w:uiPriority w:val="9"/><w:qFormat/>{body}</w:style>')
    root.append(parse_xml(xml))
    return key


def _ppr(p, create=True):
    from docx.oxml import OxmlElement
    ppr = p.find(qn("w:pPr"))
    if ppr is None and create:
        ppr = OxmlElement("w:pPr")
        p.insert(0, ppr)
    return ppr


def _ppr_set(p, tag, attrs=None, remove=False):
    """Sets (or removes) one direct paragraph property, keeping pPr in schema order."""
    from docx.oxml import OxmlElement
    ppr = _ppr(p, create=not remove)
    if ppr is None:
        return None
    for x in ppr.findall(qn(tag)):
        ppr.remove(x)
    el = None
    if not remove:
        el = OxmlElement(tag)
        for k, v in (attrs or {}).items():
            el.set(qn(k), str(v))
        ppr.append(el)
    _sort_children(ppr, _PPR_ORDER)
    return el


_BULLETS = ["•", "–", "▪"]
_NUMBERS = [("decimal", "%1."), ("lowerLetter", "%2."), ("lowerRoman", "%3.")]


def _numbering_root_create(doc):
    return doc.part.numbering_part.element        # python-docx adds an empty numbering part when the file has none


def _abstract_for(doc, kind):
    """The abstractNum id of the app's bullet / numbered list definition, created on first use."""
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    root = _numbering_root_create(doc)
    marker = "NL-" + kind
    for an in root.findall(qn("w:abstractNum")):
        nm = an.find(qn("w:name"))
        if nm is not None and nm.get(qn("w:val")) == marker:
            return an.get(qn("w:abstractNumId"))
    ids = [int(x.get(qn("w:abstractNumId"))) for x in root.findall(qn("w:abstractNum")) if (x.get(qn("w:abstractNumId")) or "").isdigit()]
    new_id = str(max(ids) + 1 if ids else 0)
    lvls = []
    for i in range(9):
        left, hang = 720 + 360 * i, 360
        if kind == "bullet":
            fmt, text = "bullet", _BULLETS[i % 3]
        else:
            fmt, text0 = _NUMBERS[i % 3]
            text = text0.replace("%1", "%%%d" % (i + 1)).replace("%2", "%%%d" % (i + 1)).replace("%3", "%%%d" % (i + 1))
        lvls.append(f'<w:lvl w:ilvl="{i}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/><w:lvlText w:val="{text}"/><w:lvlJc w:val="left"/>'
                    f'<w:pPr><w:ind w:left="{left}" w:hanging="{hang}"/></w:pPr></w:lvl>')
    xml = (f'<w:abstractNum {nsdecls("w")} w:abstractNumId="{new_id}"><w:multiLevelType w:val="hybridMultilevel"/>'
           f'<w:name w:val="{marker}"/>{"".join(lvls)}</w:abstractNum>')
    el = parse_xml(xml)
    first_num = root.find(qn("w:num"))
    if first_num is not None:
        first_num.addprevious(el)
    else:
        root.append(el)
    return new_id


def _new_num(doc, abs_id, restart):
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    root = _numbering_root_create(doc)
    ids = [int(x.get(qn("w:numId"))) for x in root.findall(qn("w:num")) if (x.get(qn("w:numId")) or "").isdigit()]
    nid = str(max(ids) + 1 if ids else 1)
    ov = '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride>' if restart else ""
    root.append(parse_xml(f'<w:num {nsdecls("w")} w:numId="{nid}"><w:abstractNumId w:val="{abs_id}"/>{ov}</w:num>'))
    return nid


def _list_kind(ctx, p):
    nl = ctx.para_list(p)
    if not nl:
        return None, None, None
    lv = ctx.num.level(*nl)
    return nl[0], nl[1], ("bullet" if lv and lv["fmt"] == "bullet" else "number")


def _prev_block(p):
    parent = p.getparent()
    blocks = _blocks(parent)
    i = blocks.index(p)
    return blocks[i - 1] if i > 0 else None


def _strip_runs_fmt(p, tags):
    for r in para_runs(p):
        rpr = r.find(qn("w:rPr"))
        if rpr is None:
            continue
        for t in tags:
            for x in rpr.findall(qn(t)):
                rpr.remove(x)


def _tab_after_label(p):
    """'Registered name: Penanel' -> 'Registered name:<tab>Penanel' (only when the paragraph has no tab yet and a label with a colon)."""
    runs = para_runs(p)
    texts = [_run_text(r) for r in runs]
    full = "".join(texts)
    if "\t" in full:
        return False
    m = re.search(r":( +)", full[:120])
    if not m or m.end() >= len(full):
        return False
    start, end = m.start(1), m.end(1)
    pos = 0
    for r, t in zip(runs, texts):
        a, b = pos, pos + len(t)
        pos = b
        lo, hi = max(start, a), min(end, b)
        if lo >= hi:
            continue
        new = t[:lo - a] + ("\t" if a <= start < b else "") + t[hi - a:]
        if r.find(".//" + qn("w:drawing")) is None:
            set_run_text(r, new)
    return True


def _apply_one(doc, ctx, p, action, value):
    from docx.oxml import OxmlElement
    reload = False
    if action == "style":
        key = value if value in PARA_STYLES else "Normal"
        sid = style_id_for(doc, key)
        if sid:
            _ppr_set(p, "w:pStyle", {"w:val": sid})
            _strip_runs_fmt(p, ["w:sz", "w:szCs", "w:rFonts", "w:color", "w:b", "w:bCs"])
        else:
            _ppr_set(p, "w:pStyle", remove=True)
        # keep list indents out of the way of headings
    elif action == "align":
        val = {"left": "left", "center": "center", "right": "right", "justify": "both"}.get(value)
        if not val:
            return False
        _ppr_set(p, "w:jc", {"w:val": val})
    elif action == "list":
        cur_id, cur_lvl, cur_kind = _list_kind(ctx, p)
        if value in ("bullet", "number"):
            if cur_kind == value:
                st = ctx.styles.numpr(ctx.para_style_id(p))
                if st and st[0] not in (None, "0"):
                    _ppr_set(p, "w:numPr")                      # list comes from the style: switch it off with numId 0
                    ppr = _ppr(p)
                    npr = ppr.find(qn("w:numPr"))
                    for k, v in (("w:ilvl", "0"), ("w:numId", "0")):
                        e = OxmlElement(k)
                        e.set(qn("w:val"), v)
                        npr.append(e)
                else:
                    _ppr_set(p, "w:numPr", remove=True)
            else:
                abs_id = _abstract_for(doc, value)
                prev = _prev_block(p)
                join = None
                if prev is not None and prev.tag == qn("w:p"):
                    pid, plvl, pkind = _list_kind(ctx, prev)
                    if pkind == value:
                        join = pid
                if join is None:
                    join = _new_num(doc, abs_id, restart=(value == "number"))
                _ppr_set(p, "w:numPr")
                npr = _ppr(p).find(qn("w:numPr"))
                for k, v in (("w:ilvl", cur_lvl or 0), ("w:numId", join)):
                    e = OxmlElement(k)
                    e.set(qn("w:val"), str(v))
                    npr.append(e)
                _ppr_set(p, "w:ind", remove=True)
            reload = True
        else:
            _ppr_set(p, "w:numPr", remove=True)
            reload = True
    elif action == "indent":
        step = 1 if value in (1, "1", "+1", "in") else -1
        cur_id, cur_lvl, cur_kind = _list_kind(ctx, p)
        if cur_id is not None:
            lvl = min(8, max(0, (cur_lvl or 0) + step))
            direct = _numpr(p.find(qn("w:pPr")))
            if direct is None or direct[0] is None:
                return False                                   # a list that comes from the style: leave it
            _ppr_set(p, "w:numPr")
            npr = _ppr(p).find(qn("w:numPr"))
            for k, v in (("w:ilvl", lvl), ("w:numId", direct[0])):
                e = OxmlElement(k)
                e.set(qn("w:val"), str(v))
                npr.append(e)
            _ppr_set(p, "w:ind", remove=True)
            reload = True
        else:
            ppr = _ppr(p)
            ind = ppr.find(qn("w:ind"))
            left = 0
            if ind is not None:
                try:
                    left = int(ind.get(qn("w:left")) or ind.get(qn("w:start")) or 0)
                except ValueError:
                    left = 0
            left = max(0, left + 720 * step)
            attrs = {"w:left": left}
            if ind is not None:
                for k in ("w:right", "w:firstLine", "w:hanging"):
                    if ind.get(qn(k)) is not None:
                        attrs[k] = ind.get(qn(k))
            _ppr_set(p, "w:ind", attrs)
    elif action == "line":
        try:
            mult = float(value)
        except (TypeError, ValueError):
            return False
        if not 0.5 <= mult <= 4:
            return False
        ppr = _ppr(p)
        sp = ppr.find(qn("w:spacing"))
        attrs = {k: sp.get(qn(k)) for k in ("w:before", "w:after") if sp is not None and sp.get(qn(k)) is not None}
        attrs["w:line"] = int(round(240 * mult))
        attrs["w:lineRule"] = "auto"
        _ppr_set(p, "w:spacing", attrs)
    elif action in ("space_before", "space_after"):
        try:
            pt = float(value)
        except (TypeError, ValueError):
            return False
        ppr = _ppr(p)
        sp = ppr.find(qn("w:spacing"))
        attrs = {k: sp.get(qn(k)) for k in ("w:before", "w:after", "w:line", "w:lineRule") if sp is not None and sp.get(qn(k)) is not None}
        attrs["w:before" if action == "space_before" else "w:after"] = int(round(pt * 20))
        _ppr_set(p, "w:spacing", attrs)
    elif action == "tabstop":
        stops = []
        for part in str(value or "").split(","):
            try:
                inch, kind = part.strip().split(":")
                inch = float(inch)
            except ValueError:
                continue
            if kind in ("left", "right", "center", "decimal") and 0.1 <= inch <= 12:
                stops.append((int(round(inch * 1440)), kind))
        if not stops:
            return False
        _ppr_set(p, "w:tabs")
        tabs = _ppr(p).find(qn("w:tabs"))
        for pos, kind in sorted(stops)[:6]:
            t = OxmlElement("w:tab")
            t.set(qn("w:val"), kind)
            t.set(qn("w:pos"), str(pos))
            tabs.append(t)
    elif action == "tabs_clear":
        _ppr_set(p, "w:tabs", remove=True)
    elif action == "column":
        try:
            inch = float(value)
        except (TypeError, ValueError):
            return False
        if not 0.3 <= inch <= 8:
            return False
        twips = int(round(inch * 1440))
        _ppr_set(p, "w:tabs")
        t = OxmlElement("w:tab")
        t.set(qn("w:val"), "left")
        t.set(qn("w:pos"), str(twips))
        _ppr(p).find(qn("w:tabs")).append(t)
        _ppr_set(p, "w:ind", {"w:left": twips, "w:hanging": twips})      # wrapped lines line up with the values
        _tab_after_label(p)
    elif action == "page_break":
        ppr = p.find(qn("w:pPr"))
        on = ppr is not None and ppr.find(qn("w:pageBreakBefore")) is not None
        _ppr_set(p, "w:pageBreakBefore", remove=on)
    elif action == "clear":
        for r in para_runs(p):
            rpr = r.find(qn("w:rPr"))
            if rpr is not None:
                r.remove(rpr)
        ppr = p.find(qn("w:pPr"))
        if ppr is not None:
            for t in ("w:pStyle", "w:jc", "w:ind", "w:spacing", "w:shd", "w:pBdr", "w:tabs", "w:keepNext", "w:keepLines", "w:pageBreakBefore"):
                for x in ppr.findall(qn(t)):
                    ppr.remove(x)
    else:
        return False
    return reload


def format_paragraphs(doc, paths, action, value=None):
    """Applies a paragraph format to the paragraphs at `paths`. Returns (ok, message, reload) - `reload` when other paragraphs' numbers or
    positions may have changed (lists), otherwise only the touched paragraphs need redrawing."""
    ctx = _Ctx(doc)
    done, reload = 0, False
    seen = set()
    for pt in paths or []:
        path = parse_path(pt)
        if not path or tuple(path) in seen:
            continue
        seen.add(tuple(path))
        p = resolve(doc, path)
        if p is None or p.tag != qn("w:p"):
            continue
        r = _apply_one(doc, ctx, p, action, value)
        if r is False and action not in ("style", "align", "list", "indent", "line", "space_before", "space_after", "page_break", "clear", "tabstop", "tabs_clear", "column"):
            return False, "Unknown action.", False
        done += 1
        reload = reload or bool(r)
        if action == "list":                  # later paragraphs of a multi-paragraph selection must see the list just made
            ctx = _Ctx(doc)
    if not done:
        return False, "Click in a paragraph first.", False
    return True, "Done.", reload


def render_paragraphs(doc, paths):
    """[{path, html}] - the paragraphs at `paths` as the page shows them, with list numbers counted from the start of the document."""
    out = []
    want = {}
    for pt in paths or []:
        path = parse_path(pt)
        el = resolve(doc, path) if path else None
        if el is not None and el.tag == qn("w:p"):
            want[id(el)] = (pt, path, el)
    if not want:
        return out
    ctx = _Ctx(doc)
    for p in doc.element.body.iter(qn("w:p")):
        if id(p) in want:
            pt, path, el = want[id(p)]
            out.append({"path": ".".join(str(x) for x in path), "html": _para_html(ctx, el, list(path), in_table=len(path) > 1)})
            if len(out) == len(want):
                break
        else:
            nl = ctx.para_list(p)
            if nl and ctx.num.level(*nl) is not None:
                ctx.num.label(*nl)
    return out


# ------------------------------------------------------------------ pages, page numbers, table of contents
def page_metrics(doc):
    """Page size and margins of the first section in screen pixels (96 per inch); A4 with 1 inch margins when the file does not say."""
    def px(v, default):
        try:
            return float(v) / 914400.0 * 96
        except (TypeError, ValueError):
            return default
    try:
        sec = doc.sections[0]
        m = {"w": px(sec.page_width, 794), "h": px(sec.page_height, 1123), "t": px(sec.top_margin, 96), "b": px(sec.bottom_margin, 96),
             "l": px(sec.left_margin, 96), "r": px(sec.right_margin, 96)}
    except Exception:
        m = {"w": 794, "h": 1123, "t": 96, "b": 96, "l": 96, "r": 96}
    return {k: round(v, 1) for k, v in m.items()}


def _path_of(el):
    path = []
    while True:
        parent = el.getparent()
        if parent is None:
            return None
        if parent.tag == qn("w:body"):
            return [_blocks(parent).index(el)] + path
        if parent.tag == qn("w:tc"):
            tr = parent.getparent()
            tbl = tr.getparent()
            path = [_rows(tbl).index(tr), _cells(tr).index(parent), _blocks(parent).index(el)] + path
            el = tbl
            continue
        return None


def _style_ensure(doc, style_id, name, ppr_xml, rpr_xml="", based="Normal"):
    """The id of the paragraph style called `name` (the document's own when it has one, otherwise added)."""
    root = doc.styles.element
    for st in root.findall(qn("w:style")):
        n = st.find(qn("w:name"))
        if st.get(qn("w:type")) == "paragraph" and n is not None and (n.get(qn("w:val")) or "").lower() == name:
            return st.get(qn("w:styleId"))
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    root.append(parse_xml(f'<w:style {nsdecls("w")} w:type="paragraph" w:styleId="{style_id}"><w:name w:val="{name}"/><w:basedOn w:val="{based}"/>'
                          f'<w:next w:val="Normal"/><w:uiPriority w:val="39"/><w:unhideWhenUsed/>'
                          f'{("<w:pPr>" + ppr_xml + "</w:pPr>") if ppr_xml else ""}{("<w:rPr>" + rpr_xml + "</w:rPr>") if rpr_xml else ""}</w:style>'))
    return style_id


def _text_width_twips(doc):
    try:
        sec = doc.sections[0]
        return max(2000, int((sec.page_width - sec.left_margin - sec.right_margin) / 635))
    except Exception:
        return 9026


def _toc_paragraphs(doc):
    """Top-level paragraphs that make up a table of contents already in the paper: [heading paragraph?] + TOC 1-9 entries."""
    ctx = _Ctx(doc)
    blocks = [b for b in _blocks(doc.element.body)]
    first = None
    for i, b in enumerate(blocks):
        if b.tag == qn("w:p") and ctx.toc_level(b):
            first = i
            break
    if first is None:
        return []
    last = first
    while last + 1 < len(blocks) and blocks[last + 1].tag == qn("w:p") and ctx.toc_level(blocks[last + 1]):
        last += 1
    out = blocks[first:last + 1]
    if first > 0 and blocks[first - 1].tag == qn("w:p"):
        prev = blocks[first - 1]
        sid = ctx.para_style_id(prev)
        if "toc" in ctx.styles.name(sid) or para_text(prev).strip().lower() in ("table of contents", "contents"):
            out.insert(0, prev)
    return out


def _run_xml(text, tab=False):
    from docx.oxml import OxmlElement
    r = OxmlElement("w:r")
    if tab:
        r.append(OxmlElement("w:tab"))
    else:
        set_run_text(r, text)
    return r


def _fld(kind):
    from docx.oxml import OxmlElement
    r = OxmlElement("w:r")
    f = OxmlElement("w:fldChar")
    f.set(qn("w:fldCharType"), kind)
    r.append(f)
    return r


def build_toc(doc, pages, levels=3, at_path=None):
    """Inserts (or rebuilds) a table of contents: one line per Heading 1-`levels` with its page number from `pages` ({path: page}, worked out by
    the page view). It is a real Word TOC field, so Word can refresh it itself (right-click > Update Field). Returns (ok, message)."""
    from docx.oxml import OxmlElement
    levels = max(1, min(3, int(levels or 3)))
    ctx = _Ctx(doc)
    old_els = _toc_paragraphs(doc)                 # kept in a variable: element proxies must stay alive for id() to mean anything
    old = set(id(x) for x in old_els)
    heads = []
    for p in doc.element.body.iter(qn("w:p")):
        if id(p) in old:
            continue
        lv = ctx.heading_level(p)
        txt = para_text(p).strip()
        if lv and lv <= levels and txt:
            path = _path_of(p)
            if path is not None:
                heads.append((p, lv, txt, ".".join(str(x) for x in path)))
    if not heads:
        return False, "No headings found. Give the section titles the Heading 1, 2 or 3 style first."
    # bookmarks on the headings so each line can jump to its heading
    ids = [int(b.get(qn("w:id"))) for b in doc.element.body.iter(qn("w:bookmarkStart")) if (b.get(qn("w:id")) or "").isdigit()]
    nxt = max(ids) + 1 if ids else 1
    names = []
    for k, (p, lv, txt, ps) in enumerate(heads):
        name = None
        for b in p.findall(qn("w:bookmarkStart")):
            if (b.get(qn("w:name")) or "").startswith("_Toc"):
                name = b.get(qn("w:name"))
        if name is None:
            name = "_Toc%09d" % (100000000 + nxt)
            bs, be = OxmlElement("w:bookmarkStart"), OxmlElement("w:bookmarkEnd")
            for e in (bs, be):
                e.set(qn("w:id"), str(nxt))
            bs.set(qn("w:name"), name)
            nxt += 1
            ppr = p.find(qn("w:pPr"))
            if ppr is not None:
                ppr.addnext(bs)
            else:
                p.insert(0, bs)
            p.append(be)
        names.append(name)
    width = _text_width_twips(doc)
    navy = NAVY
    head_id = _style_ensure(doc, "TOCHeading", "toc heading", '<w:keepNext/><w:spacing w:before="240" w:after="120"/>',
                            f'<w:b/><w:bCs/><w:color w:val="{navy}"/><w:sz w:val="32"/><w:szCs w:val="32"/>')
    tab_xml = f'<w:tabs><w:tab w:val="right" w:leader="dot" w:pos="{width}"/></w:tabs>'
    ids_ = {1: _style_ensure(doc, "TOC1", "toc 1", tab_xml + '<w:spacing w:before="60" w:after="60"/>', "<w:b/>"),
            2: _style_ensure(doc, "TOC2", "toc 2", tab_xml + '<w:spacing w:after="40"/><w:ind w:left="220"/>'),
            3: _style_ensure(doc, "TOC3", "toc 3", tab_xml + '<w:spacing w:after="40"/><w:ind w:left="440"/>')}
    # where it goes
    anchor, where = None, "after"
    olds = old_els
    if olds:
        anchor = olds[0].getprevious()
        where = "after" if anchor is not None else "first"
        for o in olds:
            o.getparent().remove(o)
    elif at_path:
        path = parse_path(at_path)
        el = resolve(doc, path[:1]) if path else None
        if el is not None:
            anchor = el
    body = doc.element.body
    new = []
    hp = OxmlElement("w:p")
    hppr = OxmlElement("w:pPr")
    st = OxmlElement("w:pStyle")
    st.set(qn("w:val"), head_id)
    hppr.append(st)
    hp.append(hppr)
    hp.append(_run_xml("Table of Contents"))
    new.append(hp)
    for k, ((p, lv, txt, ps), name) in enumerate(zip(heads, names)):
        e = OxmlElement("w:p")
        ppr = OxmlElement("w:pPr")
        stl = OxmlElement("w:pStyle")
        stl.set(qn("w:val"), ids_[min(lv, 3)])
        ppr.append(stl)
        e.append(ppr)
        if k == 0:
            e.append(_fld("begin"))
            ins = OxmlElement("w:r")
            it = OxmlElement("w:instrText")
            it.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            it.text = f' TOC \\o "1-{levels}" \\h \\z \\u '
            ins.append(it)
            e.append(ins)
            e.append(_fld("separate"))
        hl = OxmlElement("w:hyperlink")
        hl.set(qn("w:anchor"), name)
        hl.set(qn("w:history"), "1")
        hl.append(_run_xml(txt))
        hl.append(_run_xml("", tab=True))
        try:
            pg = int((pages or {}).get(ps) or 1)
        except (TypeError, ValueError):
            pg = 1
        hl.append(_run_xml(str(max(pg, 1))))
        e.append(hl)
        if k == len(heads) - 1:
            e.append(_fld("end"))
        new.append(e)
    if anchor is None:
        first = next((c for c in body if c.tag in (qn("w:p"), qn("w:tbl"))), None)
        for e in new:
            if first is not None:
                first.addprevious(e)
            else:
                body.insert(0, e)
    else:
        cur = anchor
        for e in new:
            cur.addnext(e)
            cur = e
    return True, "Table of contents updated with %d heading(s)." % len(heads)


def remove_toc(doc):
    olds = _toc_paragraphs(doc)
    if not olds:
        return False, "There is no table of contents in this paper."
    for o in olds:
        o.getparent().remove(o)
    return True, "Table of contents removed."


def _has_page_field(p):
    for it in p.iter(qn("w:instrText")):
        if (it.text or "").strip().upper().startswith(("PAGE", "NUMPAGES")):
            return True
    for fs in p.iter(qn("w:fldSimple")):
        if (fs.get(qn("w:instr")) or "").strip().upper().startswith(("PAGE", "NUMPAGES")):
            return True
    return False


def _field_runs(instr, shown="1"):
    from docx.oxml import OxmlElement
    runs = [_fld("begin")]
    r = OxmlElement("w:r")
    it = OxmlElement("w:instrText")
    it.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    it.text = f" {instr} "
    r.append(it)
    runs += [r, _fld("separate"), _run_xml(shown), _fld("end")]
    return runs


def set_page_numbers(doc, pos="footer_center", fmt="page"):
    """Page numbers in the header or footer of every section: 'Page 3' or 'Page 3 of 12', as real Word fields. Any page-number paragraph
    already there is replaced; other header/footer text stays."""
    from docx.oxml import OxmlElement
    where, _, align = pos.partition("_")
    if where not in ("header", "footer") or align not in ("left", "center", "right"):
        return False, "Unknown position."
    done = 0
    for sec in doc.sections:
        part = sec.header if where == "header" else sec.footer
        other = sec.footer if where == "header" else sec.header
        part.is_linked_to_previous = False
        el = part._element
        for p in list(el.iter(qn("w:p"))):
            if _has_page_field(p):
                if len(list(el.iter(qn("w:p")))) > 1:
                    p.getparent().remove(p)
                else:
                    for c in list(p):
                        if c.tag != qn("w:pPr"):
                            p.remove(c)
        # page numbers in the other place (header vs footer) are removed too so a paper has them once
        if not other.is_linked_to_previous:
            for p in list(other._element.iter(qn("w:p"))):
                if _has_page_field(p):
                    if len(list(other._element.iter(qn("w:p")))) > 1:
                        p.getparent().remove(p)
                    else:
                        for c in list(p):
                            if c.tag != qn("w:pPr"):
                                p.remove(c)
        target = None
        for p in el.findall(qn("w:p")):
            if not para_text(p).strip() and not _has_page_field(p) and p.find(".//" + qn("w:drawing")) is None:
                target = p
        if target is None:
            target = OxmlElement("w:p")
            el.append(target)
        for c in list(target):
            if c.tag != qn("w:pPr"):
                target.remove(c)
        ppr = target.find(qn("w:pPr"))
        if ppr is None:
            ppr = OxmlElement("w:pPr")
            target.insert(0, ppr)
        for x in ppr.findall(qn("w:jc")):
            ppr.remove(x)
        jc = OxmlElement("w:jc")
        jc.set(qn("w:val"), align)
        ppr.append(jc)
        _sort_children(ppr, _PPR_ORDER)
        target.append(_run_xml("Page "))
        for r in _field_runs("PAGE"):
            target.append(r)
        if fmt == "page_of":
            target.append(_run_xml(" of "))
            for r in _field_runs("NUMPAGES"):
                target.append(r)
        done += 1
    return True, "Page numbers added."


def remove_page_numbers(doc):
    n = 0
    for sec in doc.sections:
        for part in (sec.header, sec.footer):
            if part.is_linked_to_previous:
                continue
            el = part._element
            for p in list(el.iter(qn("w:p"))):
                if _has_page_field(p):
                    if len(list(el.iter(qn("w:p")))) > 1:
                        p.getparent().remove(p)
                    else:
                        for c in list(p):
                            if c.tag != qn("w:pPr"):
                                p.remove(c)
                    n += 1
    return (True, "Page numbers removed.") if n else (False, "There are no page numbers in this paper.")


def has_page_numbers(doc):
    for sec in doc.sections:
        for part in (sec.header, sec.footer):
            if not part.is_linked_to_previous and any(_has_page_field(p) for p in part._element.iter(qn("w:p"))):
                return True
    return False


# ------------------------------------------------------------------ Enter / Backspace: split and join paragraphs
def split_paragraph(doc, path_text, before, after):
    """Enter in the middle of a paragraph: the text before the caret stays, the text after it becomes a new paragraph below (same formatting;
    a heading is followed by a normal paragraph). Returns (ok, message, info)."""
    path = parse_path(path_text)
    p = resolve(doc, path) if path else None
    if p is None or p.tag != qn("w:p"):
        return False, "That place is no longer in the paper - reload the page.", None
    tpl = None
    for r in para_runs(p):
        if r.find(".//" + qn("w:drawing")) is None:
            tpl = copy.deepcopy(r.find(qn("w:rPr"))) if r.find(qn("w:rPr")) is not None else None
            break
    ctx = _Ctx(doc)
    kind = _list_kind(ctx, p)[2]
    new = copy.deepcopy(p)
    for ch in list(new):
        if ch.tag != qn("w:pPr"):
            new.remove(ch)
    nppr = new.find(qn("w:pPr"))
    if nppr is not None:
        for t in ("w:sectPr", "w:pageBreakBefore"):
            for x in nppr.findall(qn(t)):
                nppr.remove(x)
    _segments_to_runs(p, before or [], keep_empty=True, template=tpl)
    after = after or []
    _segments_to_runs(new, after, keep_empty=True, template=tpl)
    at_end = not "".join(a.get("t", "") for a in after)
    if at_end and nppr is not None:
        st = nppr.find(qn("w:pStyle"))
        if st is not None and (st.get(qn("w:val")) or "").lower().startswith(("heading", "title")):
            nppr.remove(st)
    p.addnext(new)
    new_path = list(path[:-1]) + [path[-1] + 1]
    return True, "Paragraph split.", {"path": ".".join(str(x) for x in new_path), "numbered": kind == "number"}


def merge_paragraph(doc, path_text):
    """Backspace at the very start of a paragraph: its text joins the paragraph above. Returns (ok, message, info{path, offset})."""
    path = parse_path(path_text)
    p = resolve(doc, path) if path else None
    if p is None or p.tag != qn("w:p") or path[-1] == 0:
        return False, "Nothing above to join with.", None
    prev = _prev_block(p)
    if prev is None or prev.tag != qn("w:p"):
        return False, "Nothing above to join with.", None
    prev_text = para_text(prev)
    if any(r.find(".//" + qn("w:drawing")) is not None for r in para_runs(prev)):
        return False, "The paragraph above holds a picture.", None
    if not prev_text.strip():                              # an empty paragraph above: the lower one keeps its own formatting
        old = prev.find(qn("w:pPr"))
        if old is not None:
            prev.remove(old)
        new_ppr = p.find(qn("w:pPr"))
        if new_ppr is not None:
            prev.insert(0, copy.deepcopy(new_ppr))
        for r in para_runs(prev):
            r.getparent().remove(r)
    for ch in list(p):
        if ch.tag != qn("w:pPr"):
            prev.append(ch)
    p.getparent().remove(p)
    return True, "Joined.", {"path": ".".join(str(x) for x in list(path[:-1]) + [path[-1] - 1]), "offset": 0 if not prev_text.strip() else len(prev_text)}


def save_atomic(doc, filename):
    d = os.path.dirname(filename)
    fd, tmp = tempfile.mkstemp(suffix=".docx", dir=d)
    os.close(fd)
    try:
        doc.save(tmp)
        os.replace(tmp, filename)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


# ------------------------------------------------------------------ generate: fill in what the engagement already knows
def _blank(tc):
    return not "".join(para_text(p) for p in tc.iter(qn("w:p"))).strip()


def _set_cell_text(tc, text, like_tc=None):
    """Types `text` into an empty cell (its first paragraph), in the formatting of the label cell next to it, but not bold."""
    from docx.oxml import OxmlElement
    ps = [c for c in tc if c.tag == qn("w:p")]
    if not ps:
        return
    p = ps[0]
    runs = para_runs(p)
    if runs:
        set_run_text(runs[0], text)
        return
    r = OxmlElement("w:r")
    src = None
    if like_tc is not None:
        for rr in like_tc.iter(qn("w:r")):
            if rr.find(qn("w:rPr")) is not None:
                src = rr.find(qn("w:rPr"))
                break
    if src is not None:
        rpr = copy.deepcopy(src)
        for x in rpr.findall(qn("w:b")) + rpr.findall(qn("w:bCs")):
            rpr.remove(x)
        r.append(rpr)
    set_run_text(r, text)
    p.append(r)


def _replace_in_para(p, mapping):
    """Replaces [Placeholders] in a paragraph even when Word has split them over runs; the replacement takes the formatting of the run
    the placeholder starts in."""
    runs = para_runs(p)
    texts = [_run_text(r) for r in runs]
    full = "".join(texts)
    changed = False
    for ph, value in mapping.items():
        start = 0
        while True:
            i = full.lower().find(ph.lower(), start)
            if i < 0:
                break
            j = i + len(ph)
            pos = 0
            first = True
            for k, t in enumerate(texts):
                a, b = pos, pos + len(t)
                pos = b
                if b <= i or a >= j:
                    continue
                lo, hi = max(i, a) - a, min(j, b) - a
                texts[k] = t[:lo] + (value if first else "") + t[hi:]
                first = False
            full = "".join(texts)
            start = i + len(value)
            changed = True
    if changed:
        for r, t in zip(runs, texts):
            set_run_text(r, t)
    return changed


def _num(v):
    if v is None:
        return ""
    try:
        return f"{round(float(v)):,}"
    except (TypeError, ValueError):
        return str(v)


def _pct(v):
    return "" if v is None else f"{v:.1f}%"


def prefill(doc, facts):
    """facts: {"client", "period_end", "today", "user", "address", "tin", "industry", "file_ref", "fin": {...}}. Fills the placeholder
    text and the empty value cell next to the 'Client name:' style labels; leaves signature blocks and everything else for people."""
    fin = facts.get("fin") or {}
    mapping = {"[Client Name]": facts.get("client", ""), "[Period End]": facts.get("period_end", "")}
    mapping = {k: v for k, v in mapping.items() if v}
    singles = {
        "file reference": facts.get("file_ref"), "investigation reference": facts.get("file_ref"),
        "client name": facts.get("client"), "client / engaging party": facts.get("client"), "client / engaging party:": facts.get("client"),
        "financial year end": facts.get("period_end"), "date": facts.get("today"), "date of letter": facts.get("today"),
        "prepared by": facts.get("user"),
        "registered address": facts.get("address"), "tax registration / tin number": facts.get("tin"), "addressed to": facts.get("client"),
        "industry / sector": facts.get("industry"), "period / date": facts.get("period_end"),
    }
    bench = {"revenue": fin.get("revenue"), "total assets": fin.get("total_assets"), "profit before tax": fin.get("pbt")}
    ratios_cur = {"revenue": _num(fin.get("revenue")), "gross profit margin": _pct(fin.get("gross_margin")), "net profit margin": _pct(fin.get("net_margin")),
                  "current ratio": ("" if fin.get("current_ratio") is None else f"{fin['current_ratio']:.2f}")}
    no_prior = not fin.get("revenue_prior")
    ratios_pri = {"revenue": "" if no_prior else _num(fin.get("revenue_prior")), "gross profit margin": "" if no_prior else _pct(fin.get("gross_margin_prior")), "net profit margin": "" if no_prior else _pct(fin.get("net_margin_prior")),
                  "current ratio": ("" if fin.get("current_ratio_prior") is None or no_prior else f"{fin['current_ratio_prior']:.2f}")}
    filled = 0
    body = doc.element.body
    for p in body.iter(qn("w:p")):
        if _replace_in_para(p, mapping):
            filled += 1
    for tbl in body.iter(qn("w:tbl")):
        rows = _rows(tbl)
        if not rows:
            continue
        header = ["".join(para_text(p) for p in c.iter(qn("w:p"))).strip().lower() for c in _cells(rows[0])]
        is_sign = "signature" in header
        has_prior_cur = any("prior year" in h for h in header) and any("current year" in h for h in header)
        has_amount = any(h.startswith("amount") for h in header)
        for ri, tr in enumerate(rows):
            tcs = _cells(tr)
            if len(tcs) < 2:
                continue
            label = "".join(para_text(p) for p in tcs[0].iter(qn("w:p"))).strip()
            low = label.lower().rstrip(":").strip()
            nxt = tcs[1]
            if has_prior_cur and ri > 0 and low in ratios_cur:
                cur_i = next(i for i, h in enumerate(header) if "current year" in h)
                pri_i = next(i for i, h in enumerate(header) if "prior year" in h)
                if cur_i < len(tcs) and _blank(tcs[cur_i]) and ratios_cur[low]:
                    _set_cell_text(tcs[cur_i], ratios_cur[low], tcs[0]); filled += 1
                if pri_i < len(tcs) and _blank(tcs[pri_i]) and ratios_pri[low]:
                    _set_cell_text(tcs[pri_i], ratios_pri[low], tcs[0]); filled += 1
                continue
            if has_amount and ri > 0 and low in bench and bench[low] is not None and _blank(nxt):
                _set_cell_text(nxt, _num(bench[low]), tcs[0]); filled += 1
                continue
            if is_sign:
                if low == "prepared by" and facts.get("user") and len(tcs) >= 3 and _blank(tcs[2]) and facts.get("today"):
                    _set_cell_text(tcs[2], facts["today"], tcs[0]); filled += 1
                continue
            value = singles.get(low) if low in singles else singles.get(label.lower())
            if value and _blank(nxt) and len(tcs) == 2:
                _set_cell_text(nxt, value, tcs[0]); filled += 1
    return filled


def format_date(d):
    return d.strftime("%d %B %Y").lstrip("0") if d else ""
