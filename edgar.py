"""
Shared helpers for the free SEC EDGAR API.

SEC requires a descriptive User-Agent with a contact email and limits clients
to 10 requests/second. The contact email is read from SEC_CONTACT_EMAIL.

Filing documents under /Archives/ never change once filed, so they are cached
in cache/ (mirroring the EDGAR path) and reused by every script.
"""

import html
import os
import pathlib
import re
import time
from urllib.parse import urljoin, urlparse

import requests

APP_NAME = "ai-infra-debt-tracker"
REQUEST_INTERVAL = 0.15  # seconds between requests (~6-7 req/s, under SEC's 10/s cap)
CACHE = pathlib.Path(__file__).resolve().parent / "cache"
ARCHIVES = "https://www.sec.gov/Archives/edgar/data/"

# Default companies: ticker -> display name.
COMPANIES = {
    "CRWV": "CoreWeave",
    "NBIS": "Nebius",
    "APLD": "Applied Digital",
    "WULF": "TeraWulf",
    "CIFR": "Cipher Mining",
    "IREN": "IREN",
}

# Current reports and annual reports, for domestic (8-K/10-K) and
# foreign private issuers (6-K/20-F/40-F).
CURRENT_FORMS = {"8-K", "8-K/A", "6-K", "6-K/A"}
ANNUAL_FORMS = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}

# Patterns that indicate debt financing. Each maps a label -> regex, most specific first.
DEBT_PATTERNS = {
    "credit agreement": r"credit\s+agreements?",
    "credit facility": r"(?:revolving\s+)?credit\s+facilit(?:y|ies)",
    "loan agreement": r"loan\s+(?:and\s+security\s+)?agreements?",
    "term loan": r"term\s+loans?",
    "delayed draw": r"delayed[\s-]+draw",
    "loan": r"\bloans?\b",
    "senior notes": r"senior\s+(?:secured\s+|unsecured\s+)?notes",
    "convertible notes": r"convertible\s+(?:senior\s+)?(?:secured\s+)?notes",
    "notes due": r"notes\s+due\s+\d{4}",
    "promissory note": r"promissory\s+notes?",
    "indenture": r"\bindentures?\b",
}
DEBT_RE = {k: re.compile(v, re.I) for k, v in DEBT_PATTERNS.items()}

session = requests.Session()
_last_request = 0.0


def configure():
    """Set the SEC User-Agent from SEC_CONTACT_EMAIL; exit with a message if unset."""
    email = os.environ.get("SEC_CONTACT_EMAIL", "").strip()
    if "@" not in email:
        raise SystemExit("Set SEC_CONTACT_EMAIL to your contact email (SEC requires it in the User-Agent).")
    session.headers.update({"User-Agent": f"{APP_NAME} {email}", "Accept-Encoding": "gzip, deflate"})


def get(url):
    """Rate-limited GET with simple retry on 429/5xx."""
    global _last_request
    resp = None
    for attempt in range(4):
        wait = REQUEST_INTERVAL - (time.time() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.time()
        resp = session.get(url, timeout=60)
        if resp.status_code in (429, 500, 502, 503, 504):
            time.sleep(2 ** attempt)
            continue
        break
    resp.raise_for_status()
    return resp


def cache_path(url):
    """Local cache path for an /Archives/ URL (None for anything else)."""
    if not url.startswith(ARCHIVES):
        return None
    return CACHE / urlparse(url).path.lstrip("/").replace("Archives/edgar/data/", "", 1)


def get_text(url):
    """Fetch a filing document as text, using the on-disk cache for /Archives/ URLs."""
    path = cache_path(url)
    if path and path.exists():
        return path.read_text(encoding="utf-8", errors="ignore")
    text = get(url).content.decode("utf-8", errors="ignore")
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return text


_tickers = None


def lookup_cik(ticker):
    global _tickers
    if _tickers is None:
        _tickers = get("https://www.sec.gov/files/company_tickers.json").json()
    for row in _tickers.values():
        if row["ticker"].upper() == ticker.upper():
            return int(row["cik_str"]), row["title"]
    raise SystemExit(f"Ticker {ticker} not found in SEC company_tickers.json")


def iter_filings(cik):
    """Yield dicts for every filing in the company's submission history."""
    sub = get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json").json()
    blocks = [sub["filings"]["recent"]]
    for extra in sub["filings"].get("files", []):
        blocks.append(get(f"https://data.sec.gov/submissions/{extra['name']}").json())
    for block in blocks:
        keys = list(block.keys())
        for i in range(len(block["accessionNumber"])):
            yield {k: block[k][i] for k in keys}


def filing_urls(cik, filing):
    acc = filing["accessionNumber"]
    base = f"{ARCHIVES}{cik}/{acc.replace('-', '')}"
    return f"{base}/{filing['primaryDocument']}", f"{base}/{acc}-index.htm"


def html_to_text(raw, keep_lines=False):
    raw = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
    if keep_lines:
        raw = re.sub(r"(?i)</(tr|p|div|h\d|li)>|<br\s*/?>", "\n", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    text = html.unescape(raw)
    if keep_lines:
        lines = (re.sub(r"[ \t\xa0]+", " ", l).strip() for l in text.splitlines())
        return "\n".join(l for l in lines if l)
    return re.sub(r"\s+", " ", text)


def _cell_text(fragment):
    text = html.unescape(re.sub(r"(?s)<[^>]+>", " ", fragment)).replace("\u200b", "").replace("\ufeff", "")
    return re.sub(r"\s+", " ", text).strip()


def index_documents(index_url, index_html):
    """Parse an EDGAR -index.htm page into [{type, description, url}] (exhibits and primary doc)."""
    docs = []
    for tr in re.findall(r"(?is)<tr.*?</tr>", index_html):
        cells = re.findall(r"(?is)<td.*?</td>", tr)
        if len(cells) < 4:
            continue
        href = re.search(r'(?i)href="([^"]+)"', cells[2])
        docs.append({
            "type": _cell_text(cells[3]),
            "description": _cell_text(cells[1]),
            "url": urljoin(index_url, href.group(1)).replace("/ix?doc=", "") if href else "",
        })
    return docs


def debt_matches(text):
    return [label for label, rx in DEBT_RE.items() if rx.search(text)]
