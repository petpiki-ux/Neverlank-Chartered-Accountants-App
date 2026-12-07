"""Saves every circular, policy and bulletin PDF from the Ministry of Finance website (zimtreasury.co.zw) into a folder on THIS computer.

Use it when the app's own "Check Treasury now" is refused by the website (HTTP 403). Then choose all the saved PDFs in the app:
Tax > Legislative Update Control > "Treasury circulars & bulletins" > "The site refuses the server?" > Upload and file.

Run (needs only Python 3; nothing to install):
    python download_treasury_pdfs.py
It makes a folder "Treasury PDFs" next to this file. Run it again any time: files already saved are skipped, only new ones are downloaded.
Optional: python download_treasury_pdfs.py "D:\\some\\folder"
"""
import html
import json
import os
import re
import sys
import time
import urllib.request
from urllib.parse import urlparse

BASE = "https://zimtreasury.co.zw"
PAGES = [BASE + "/policies-publications/", BASE + "/treasury-bulletins/"]
API = BASE + "/wp-json/filebird/v1/get-attachments"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
PAGE_SIZE = 100


def fetch(url, data=None, headers=None):
    h = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8", "Accept-Language": "en-US,en;q=0.9"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def folders_on_page(page_html):
    """The list requests on a page: each njt-fbdl element carries its folder in a data-json attribute."""
    out = []
    for raw in re.findall(r'<div[^>]*class="[^"]*njt-fbdl[^"]*"[^>]*data-json="([^"]*)"', page_html) + re.findall(r'data-json="([^"]*selectedFolder[^"]*)"', page_html):
        try:
            req = (json.loads(html.unescape(raw)) or {}).get("request") or {}
        except ValueError:
            continue
        folder = [f for f in (req.get("selectedFolder") or []) if f]
        if folder and folder not in [o["selectedFolder"] for o in out]:
            out.append({"search": "", "orderBy": req.get("orderBy") or "post_modified", "orderType": req.get("orderType") or "DESC", "selectedFolder": folder})
    return out


def list_files(page_url):
    page_html = fetch(page_url).decode("utf-8", "ignore")
    found, seen = [], set()
    for req in folders_on_page(page_html):
        page = 1
        while page <= 10:
            body = dict(req, pagination={"current": page, "limit": PAGE_SIZE})
            data = json.loads(fetch(API, json.dumps(body).encode(), {"Content-Type": "application/json", "Accept": "application/json", "Origin": BASE, "Referer": page_url}))
            for f in data.get("files") or []:
                url = f.get("url") or f.get("link") or ""
                if url and url not in seen and url.lower().endswith(".pdf") and urlparse(url).hostname and urlparse(url).hostname.endswith("zimtreasury.co.zw"):
                    seen.add(url)
                    found.append(url)
            if page >= int(data.get("maxNumPages") or 1):
                break
            page += 1
    return found


def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "Treasury PDFs")
    os.makedirs(folder, exist_ok=True)
    urls = []
    for page in PAGES:
        try:
            got = list_files(page)
            print(f"{page}: {len(got)} PDF(s) listed")
            urls += [u for u in got if u not in urls]
        except Exception as exc:
            print(f"{page}: could not be read ({exc})")
    if not urls:
        print("Nothing was listed. Check your internet connection, or open the pages in your browser to see whether they load.")
        return 1
    new = skipped = failed = 0
    for url in urls:
        name = os.path.basename(urlparse(url).path)
        path = os.path.join(folder, name)
        if os.path.exists(path) and os.path.getsize(path) > 1000:
            skipped += 1
            continue
        try:
            content = fetch(url, headers={"Accept": "application/pdf,*/*;q=0.8", "Referer": PAGES[0]})
            if not content.startswith(b"%PDF"):
                raise ValueError("not a PDF")
            with open(path, "wb") as fh:
                fh.write(content)
            new += 1
            print("saved", name)
        except Exception as exc:
            failed += 1
            print("FAILED", name, exc)
        time.sleep(0.5)
    print(f"\nDone: {new} saved, {skipped} already there, {failed} failed.\nFolder: {folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
