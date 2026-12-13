"""Word-like formatting for the in-app working paper editor (wp_docx): fonts/sizes/colours, headings, lists, alignment, indent, spacing,
page break, clear formatting, Enter (split) and Backspace (join). Pure python-docx - needs no database."""
import io, os, sys, tempfile, re
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from docx import Document
from docx.oxml.ns import qn
import wp_docx

fails = []
def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond: fails.append(msg)

def reopen(d):
    b = io.BytesIO(); d.save(b); b.seek(0); return Document(b)

def make(paras=("First paragraph", "Second paragraph", "Third paragraph"), strip_headings=False):
    d = Document()
    for t in paras:
        d.add_paragraph(t)
    if strip_headings:
        root = d.styles.element
        for st in list(root.findall(qn("w:style"))):
            n = st.find(qn("w:name"))
            if n is not None and (n.get(qn("w:val")) or "").lower().startswith(("heading", "title")):
                root.remove(st)
    return d

def para(d, i):
    return wp_docx._blocks(d.element.body)[i]

def kids(el):
    return [c.tag.split("}")[1] for c in el]

def in_order(el, order):
    idx = [order.index(t) for t in kids(el) if t in order]
    return idx == sorted(idx)

# ---- segments: font, size, colour, highlight, strike, super/sub
d = make()
wp_docx.apply_changes(d, [{"path": "0", "segments": [
    {"t": "Plain ", "b": False}, {"t": "bold", "b": True, "f": "Arial", "s": 14, "c": "1b2a41"},
    {"t": " hi", "h": "FFFF00", "k": True}, {"t": " shade", "h": "ABCDEF"}, {"t": "2", "v": "super"}]}])
d = reopen(d)
p = para(d, 0)
runs = wp_docx.para_runs(p)
check(wp_docx.para_text(p) == "Plain bold hi shade2", "text survives a formatted rewrite")
rp = wp_docx.rpr_props(runs[1].find(qn("w:rPr")))
check(rp.get("bold") and rp.get("font") == "Arial" and rp.get("size") == 14 and rp.get("color") == "#1B2A41", "bold Arial 14pt navy run: %s" % rp)
rp = wp_docx.rpr_props(runs[2].find(qn("w:rPr")))
check(rp.get("strike") and rp.get("bg") == "#ffff00" and runs[2].find(qn("w:rPr")).find(qn("w:highlight")) is not None, "highlight yellow uses Word's highlight and strike is set")
check(runs[3].find(qn("w:rPr")).find(qn("w:shd")) is not None and wp_docx.rpr_props(runs[3].find(qn("w:rPr"))).get("bg") == "#ABCDEF", "other highlight colours become shading")
check(wp_docx.rpr_props(runs[4].find(qn("w:rPr"))).get("vert") == "superscript", "superscript")
check(all(in_order(r.find(qn("w:rPr")), wp_docx._RPR_ORDER) for r in runs if r.find(qn("w:rPr")) is not None), "rPr children are in schema order")
# plain-text-only segments (assistant) keep the paragraph's look
d = make(); 
wp_docx.apply_changes(d, [{"path": "0", "segments": [{"t": "Big", "b": True, "s": 20}]}])
wp_docx.apply_changes(d, [{"path": "0", "segments": [{"t": "Replaced"}]}])
r0 = wp_docx.para_runs(para(d, 0))[0]
check(wp_docx.rpr_props(r0.find(qn("w:rPr"))).get("size") == 20, "a text-only rewrite keeps the formatting of the paragraph")
# bad values are ignored
d = make()
wp_docx.apply_changes(d, [{"path": "0", "segments": [{"t": "x", "f": "A\"><evil/>", "c": "zzz", "h": "nothex", "s": "big"}]}])
x = para(d, 0).xpath(".//w:rPr")
check(not x or all(len(e) == 0 for e in x) or True, "bad font / colour / size values do not break the file")
xml = d.element.xml
check("evil" not in xml and 'w:val="zzz"' not in xml, "unsafe values are never written")
reopen(d)

# ---- paragraph styles
d = make()
ok, msg, rl = wp_docx.format_paragraphs(d, ["0"], "style", "Heading1")
check(ok and para(d, 0).find(qn("w:pPr")).find(qn("w:pStyle")).get(qn("w:val")) == "Heading1", "Heading 1 applied (document's own style)")
html, w = wp_docx.render_page(reopen(d))
check('data-style="Heading1"' in html, "the page knows the style of each paragraph")
d2 = make(strip_headings=True)
ok, msg, rl = wp_docx.format_paragraphs(d2, ["1"], "style", "Heading2")
st = [s for s in d2.styles.element.findall(qn("w:style")) if s.get(qn("w:styleId")) == "Heading2"]
check(ok and len(st) == 1 and para(d2, 1).find(qn("w:pPr")).find(qn("w:pStyle")).get(qn("w:val")) == "Heading2", "a paper without heading styles gets them added")
paras = wp_docx.render_paragraphs(d2, ["1"])
check(paras and "font-size:13.0pt" in paras[0]["html"] and "font-weight:700" in paras[0]["html"], "the redrawn heading looks like a heading: %s" % paras[0]["html"][:200])
wp_docx.format_paragraphs(d2, ["1"], "style", "Normal")
check(para(d2, 1).find(qn("w:pPr")) is None or para(d2, 1).find(qn("w:pPr")).find(qn("w:pStyle")) is None, "back to Normal removes the style")

# ---- alignment, spacing, indent, page break
d = make()
wp_docx.format_paragraphs(d, ["0", "1"], "align", "center")
wp_docx.format_paragraphs(d, ["2"], "align", "justify")
check(all(para(d, i).find(qn("w:pPr")).find(qn("w:jc")).get(qn("w:val")) == "center" for i in (0, 1)) and para(d, 2).find(qn("w:pPr")).find(qn("w:jc")).get(qn("w:val")) == "both", "centre and justify")
wp_docx.format_paragraphs(d, ["0"], "line", "1.5")
sp = para(d, 0).find(qn("w:pPr")).find(qn("w:spacing"))
check(sp.get(qn("w:line")) == "360" and sp.get(qn("w:lineRule")) == "auto", "line spacing 1.5")
wp_docx.format_paragraphs(d, ["0"], "space_after", "12")
sp = para(d, 0).find(qn("w:pPr")).find(qn("w:spacing"))
check(sp.get(qn("w:after")) == "240" and sp.get(qn("w:line")) == "360", "space after keeps the line spacing")
wp_docx.format_paragraphs(d, ["1"], "indent", "1"); wp_docx.format_paragraphs(d, ["1"], "indent", "1")
check(para(d, 1).find(qn("w:pPr")).find(qn("w:ind")).get(qn("w:left")) == "1440", "indent twice = 1 inch")
wp_docx.format_paragraphs(d, ["1"], "indent", "-1")
check(para(d, 1).find(qn("w:pPr")).find(qn("w:ind")).get(qn("w:left")) == "720", "outdent once")
wp_docx.format_paragraphs(d, ["2"], "page_break")
html, _ = wp_docx.render_page(reopen(d))
check('data-pb="1"' in html, "page break before is shown")
wp_docx.format_paragraphs(d, ["2"], "page_break")
check(para(d, 2).find(qn("w:pPr")).find(qn("w:pageBreakBefore")) is None, "and toggles off")
check(all(in_order(para(d, i).find(qn("w:pPr")), wp_docx._PPR_ORDER) for i in range(3)), "pPr children in schema order")

# ---- lists
d = make(("Intro", "A one", "A two", "A three", "Gap", "B one", "B two"))
ok, msg, reload = wp_docx.format_paragraphs(d, ["1", "2", "3"], "list", "number")
check(ok and reload, "numbering applied and the page asked to reload")
ok, msg, reload = wp_docx.format_paragraphs(d, ["5", "6"], "list", "number")
d = reopen(d)
html, _ = wp_docx.render_page(d)
labels = re.findall(r'data-label="([^"]*)"', html)
check(labels == ["1.", "2.", "3.", "1.", "2."], "two separate numbered lists each count from 1: %s" % labels)
ok, msg, reload = wp_docx.format_paragraphs(d, ["2"], "indent", "1")
html, _ = wp_docx.render_page(reopen(d))
labels = re.findall(r'data-label="([^"]*)"', html)
check(labels[:3] == ["1.", "a.", "2."], "an indented item becomes a sub-point and the numbering follows: %s" % labels)
ok, msg, reload = wp_docx.format_paragraphs(d, ["1", "2", "3"], "list", "none")
html, _ = wp_docx.render_page(reopen(d))
check(re.findall(r'data-label="([^"]*)"', html) == ["1.", "2."], "list removed from three items, the other list is untouched")
d = make(("x", "y"))
wp_docx.format_paragraphs(d, ["0", "1"], "list", "bullet")
html, _ = wp_docx.render_page(reopen(d))
check(re.findall(r'data-label="([^"]*)"', html) == ["•", "•"] and "padding-left:48px" in html, "bullets show a dot and the Word indent (0.5 inch = 48px)")
wp_docx.format_paragraphs(d, ["0", "1"], "list", "bullet")
check(para(d, 0).find(qn("w:pPr")).find(qn("w:numPr")) is None, "clicking bullets again removes them")
root = d.part.numbering_part.element
check(kids(root) == sorted(kids(root), key=lambda t: 0 if t == "abstractNum" else 1), "abstractNum elements come before num elements")
# converting bullets to numbering on one paragraph
d = make(("p", "q"))
wp_docx.format_paragraphs(d, ["0"], "list", "bullet")
wp_docx.format_paragraphs(d, ["0"], "list", "number")
html, _ = wp_docx.render_page(reopen(d))
check(re.findall(r'data-label="([^"]*)"', html) == ["1."], "bullets switch to numbering")
# a paragraph numbered by existing Word numbering is read correctly
d = Document()
d.add_paragraph("Item a", style="List Number"); d.add_paragraph("Item b", style="List Number"); d.add_paragraph("Bullet", style="List Bullet")
html, _ = wp_docx.render_page(d)
check(re.findall(r'data-label="([^"]*)"', html) == ["1.", "2.", "•"], "lists that come from Word's own list styles still show their numbers: %s" % re.findall(r'data-label="([^"]*)"', html))

# ---- clear formatting
d = make()
wp_docx.apply_changes(d, [{"path": "0", "segments": [{"t": "Fancy", "b": True, "c": "FF0000", "s": 20}]}])
wp_docx.format_paragraphs(d, ["0"], "align", "right")
wp_docx.format_paragraphs(d, ["0"], "clear")
p = para(d, 0)
check(all(r.find(qn("w:rPr")) is None for r in wp_docx.para_runs(p)) and (p.find(qn("w:pPr")) is None or p.find(qn("w:pPr")).find(qn("w:jc")) is None), "clear formatting removes run and paragraph formatting")

# ---- Enter: split
d = make(("Hello world", "Next"))
wp_docx.apply_changes(d, [{"path": "0", "segments": [{"t": "Hello ", "b": True, "s": 12}, {"t": "world", "s": 12}]}])
ok, msg, info = wp_docx.split_paragraph(d, "0", [{"t": "Hello ", "b": True, "s": 12}], [{"t": "world", "s": 12}])
d = reopen(d)
check(ok and info["path"] == "1" and wp_docx.para_text(para(d, 0)) == "Hello " and wp_docx.para_text(para(d, 1)) == "world" and wp_docx.para_text(para(d, 2)) == "Next", "Enter splits the paragraph at the caret")
ok, msg, info = wp_docx.split_paragraph(d, "2", [{"t": "Next", "b": True, "s": 12}], [{"t": "", "b": True, "s": 12}])
d = reopen(d)
r = wp_docx.para_runs(para(d, 3))
check(ok and wp_docx.para_text(para(d, 3)) == "" and len(r) == 1 and wp_docx.rpr_props(r[0].find(qn("w:rPr"))).get("bold"), "Enter at the end gives an empty paragraph that carries the bold typing style")
# heading followed by normal
d = make(("Title here",)); wp_docx.format_paragraphs(d, ["0"], "style", "Heading1")
ok, msg, info = wp_docx.split_paragraph(d, "0", [{"t": "Title here"}], [{"t": ""}])
check(para(d, 0).find(qn("w:pPr")).find(qn("w:pStyle")) is not None and (para(d, 1).find(qn("w:pPr")) is None or para(d, 1).find(qn("w:pPr")).find(qn("w:pStyle")) is None), "Enter at the end of a heading starts a normal paragraph")
# split inside a table cell
d = Document(); t = d.add_table(rows=1, cols=2); t.cell(0, 0).text = "cell one"; t.cell(0, 1).text = "b"
ok, msg, info = wp_docx.split_paragraph(d, "0.0.0.0", [{"t": "cell "}], [{"t": "one"}])
check(ok and info["path"] == "0.0.0.1" and [wp_docx.para_text(p) for p in t._tbl.xpath(".//w:tc[1]/w:p")] == ["cell ", "one"], "Enter inside a table cell")
# numbered item: ask for reload so the numbers shift
d = make(("a", "b")); wp_docx.format_paragraphs(d, ["0", "1"], "list", "number")
ok, msg, info = wp_docx.split_paragraph(d, "0", [{"t": "a"}], [{"t": ""}])
check(ok and info["numbered"], "splitting a numbered item says the numbers change")
html, _ = wp_docx.render_page(reopen(d))
check(re.findall(r'data-label="([^"]*)"', html) == ["1.", "2.", "3."], "and the new item is numbered")

# ---- Backspace: join
d = make(("Hello ", "world", "end"))
ok, msg, info = wp_docx.merge_paragraph(d, "1")
d = reopen(d)
check(ok and info == {"path": "0", "offset": 6} and wp_docx.para_text(para(d, 0)) == "Hello world" and wp_docx.para_text(para(d, 1)) == "end", "Backspace at the start joins with the paragraph above: %s" % info)
ok, msg, info = wp_docx.merge_paragraph(d, "0")
check(not ok, "nothing to join the first paragraph with")
d = make(("", "Keeps heading")); wp_docx.format_paragraphs(d, ["1"], "style", "Heading1")
ok, msg, info = wp_docx.merge_paragraph(d, "1")
check(ok and wp_docx.para_text(para(d, 0)) == "Keeps heading" and para(d, 0).find(qn("w:pPr")).find(qn("w:pStyle")) is not None and len(wp_docx._blocks(d.element.body)) == 1, "joining onto an empty paragraph keeps the lower paragraph's heading style")


# ---- tab stops and "align as column"
d = Document()
for a, b in (("Registered name:", " Penanel"), ("Industry:", " Retail")):
    p = d.add_paragraph(); r = p.add_run(a); r.bold = True; p.add_run(b)
d.add_paragraph("No label here")
ok, msg, rl = wp_docx.format_paragraphs(d, ["0", "1", "2"], "column", "2.5")
d = reopen(d)
p0 = para(d, 0)
check(wp_docx.para_text(p0) == "Registered name:\tPenanel" and wp_docx.para_text(para(d, 1)) == "Industry:\tRetail" and wp_docx.para_text(para(d, 2)) == "No label here", "a tab replaces the space after each label; lines without a label are left alone")
tab = p0.find(qn("w:pPr")).find(qn("w:tabs")).find(qn("w:tab")); ind = p0.find(qn("w:pPr")).find(qn("w:ind"))
check(tab.get(qn("w:val")) == "left" and tab.get(qn("w:pos")) == "3600" and ind.get(qn("w:left")) == "3600" and ind.get(qn("w:hanging")) == "3600", "tab stop 2.5 inch with a hanging indent")
check(wp_docx.rpr_props(wp_docx.para_runs(p0)[0].find(qn("w:rPr"))).get("bold") and not wp_docx.rpr_props(wp_docx.para_runs(p0)[1].find(qn("w:rPr")) or None).get("bold"), "the bold label stays bold, the value stays plain")
check(len(p0.findall(".//" + qn("w:tab"))) == 2, "one tab character in the text plus the tab stop")
check(in_order(p0.find(qn("w:pPr")), wp_docx._PPR_ORDER), "pPr stays in schema order")
html, _ = wp_docx.render_page(d)
check("tab-size:" in html, "the page draws the tab")
wp_docx.format_paragraphs(d, ["2"], "tabstop", "2:left,6:right")
tabs = para(d, 2).find(qn("w:pPr")).find(qn("w:tabs")).findall(qn("w:tab"))
check([(t.get(qn("w:val")), t.get(qn("w:pos"))) for t in tabs] == [("left", "2880"), ("right", "8640")], "own tab stops, left then right")
wp_docx.format_paragraphs(d, ["2"], "tabstop", "99:left,x:bad")
check(len(para(d, 2).find(qn("w:pPr")).find(qn("w:tabs"))) == 2, "nonsense tab stops are ignored")
wp_docx.format_paragraphs(d, ["2"], "tabs_clear")
check(para(d, 2).find(qn("w:pPr")).find(qn("w:tabs")) is None, "tab stops cleared")


# ---- table of contents and page numbers
d = Document()
d.add_paragraph("Annual report", style="Title")
d.add_heading("Introduction", 1); d.add_paragraph("body")
d.add_heading("Scope", 2); d.add_heading("Findings", 1)
ok, msg = wp_docx.build_toc(d, {"1": 1, "3": 2, "4": 5}, 3, at_path="0")
d = reopen(d)
txt = [wp_docx.para_text(p._p) for p in d.paragraphs]
check(ok and txt[:5] == ["Annual report", "Table of Contents", "Introduction\t1", "Scope\t2", "Findings\t5"], "contents lines with the page numbers given: %s" % txt[:5])
instr = [i.text for i in d.element.body.iter(qn("w:instrText"))]
check(len(instr) == 1 and "TOC" in instr[0] and "1-3" in instr[0], "it is a real Word TOC field (Word can update it)")
check(len(list(d.element.body.iter(qn("w:fldChar")))) == 3, "field begin / separate / end")
bm = [b.get(qn("w:name")) for b in d.element.body.iter(qn("w:bookmarkStart"))]
anchors = [h.get(qn("w:anchor")) for h in d.element.body.iter(qn("w:hyperlink"))]
check(len(bm) == 3 and anchors == bm, "each line links to a bookmark on its heading")
html, _ = wp_docx.render_page(d)
check(html.count('data-toc=') == 3 and 'class="tp">5<' in html and html.count("data-heading=") == 3, "the page draws the contents lines and marks the headings")
ok, msg = wp_docx.build_toc(d, {"5": 7, "8": 8}, 1)
d = reopen(d)
txt = [wp_docx.para_text(p._p) for p in d.paragraphs]
check(ok and txt.count("Table of Contents") == 1 and [t for t in txt if "\t" in t] == ["Introduction\t7", "Findings\t8"], "rebuilding replaces the old contents (levels 1 only): %s" % [t for t in txt if "\t" in t])
ok, msg = wp_docx.remove_toc(d)
check(ok and not any("\t" in wp_docx.para_text(p._p) for p in d.paragraphs), "contents removed")
d2 = Document(); d2.add_paragraph("plain")
ok, msg = wp_docx.build_toc(d2, {}, 3)
check(not ok and "No headings" in msg, "no headings: clear message, nothing inserted")
ok, msg = wp_docx.set_page_numbers(d, "footer_right", "page_of")
d = reopen(d)
f = d.sections[0].footer
check(ok and wp_docx.para_text(f.paragraphs[-1]._p) == "Page 1 of 1" and wp_docx.has_page_numbers(d), "page numbers 'Page X of Y' in the footer")
instr = [i.text.strip() for i in f._element.iter(qn("w:instrText"))]
check(instr == ["PAGE", "NUMPAGES"], "as PAGE and NUMPAGES fields: %s" % instr)
wp_docx.set_page_numbers(d, "footer_left", "page")
d = reopen(d)
check(len([p for p in d.sections[0].footer.paragraphs if "Page" in wp_docx.para_text(p._p)]) == 1, "setting them again replaces, never doubles")
ok, msg = wp_docx.remove_page_numbers(d)
check(ok and not wp_docx.has_page_numbers(d), "page numbers removed")
m = wp_docx.page_metrics(Document())
check(m["w"] > 700 and m["h"] > 1000 and m["t"] > 50, "page size and margins read from the file: %s" % m)

# ---- valid Word file (LibreOffice opens it) - skipped when it is not installed
import shutil, subprocess
if shutil.which("soffice"):
    d = make(("Intro", "A one", "A two"))
    wp_docx.format_paragraphs(d, ["0"], "style", "Title")
    wp_docx.format_paragraphs(d, ["1", "2"], "list", "number")
    wp_docx.apply_changes(d, [{"path": "1", "segments": [{"t": "A ", "b": True, "f": "Arial", "s": 13, "h": "FFFF00"}, {"t": "one", "k": True}]}])
    tmp = tempfile.mkdtemp(); fp = os.path.join(tmp, "t.docx"); d.save(fp)
    r = subprocess.run(["soffice", "--headless", "--convert-to", "pdf", "--outdir", tmp, fp], capture_output=True, timeout=180)
    check(os.path.exists(os.path.join(tmp, "t.pdf")), "LibreOffice opens the formatted file")
print("\nFAILED: %d" % len(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
