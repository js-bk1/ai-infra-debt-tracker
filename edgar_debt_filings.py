#!/usr/bin/env python3
"""
Find current and annual reports (8-K/10-K, or 6-K/20-F for foreign private
issuers) that mention credit agreements, loans or notes, for a list of AI
infrastructure companies, and save them to one CSV.

What is scanned:
  - 8-K, 10-K, 20-F: the primary document.
  - 6-K: the primary document plus its EX-99 exhibits, because a 6-K's
    primary document is usually just a cover page.

  export SEC_CONTACT_EMAIL="you@example.com"
  .venv/bin/python edgar_debt_filings.py                    # all default companies
  .venv/bin/python edgar_debt_filings.py --tickers CRWV IREN --since 2024-01-01
"""

import argparse
import csv
import sys

import requests

import edgar

FIELDS = ["company", "ticker", "filing_date", "form_type", "description",
          "document_url", "filing_index_url", "accession_number"]

ITEM_NAMES = {
    "1.01": "Entry into a Material Definitive Agreement",
    "1.02": "Termination of a Material Definitive Agreement",
    "2.01": "Completion of Acquisition or Disposition of Assets",
    "2.02": "Results of Operations and Financial Condition",
    "2.03": "Creation of a Direct Financial Obligation",
    "2.04": "Triggering Events That Accelerate a Financial Obligation",
    "3.02": "Unregistered Sales of Equity Securities",
    "3.03": "Material Modification to Rights of Security Holders",
    "5.02": "Departure/Election of Directors or Officers",
    "5.07": "Submission of Matters to a Vote of Security Holders",
    "7.01": "Regulation FD Disclosure",
    "8.01": "Other Events",
    "9.01": "Financial Statements and Exhibits",
}


def find_snippet(text, regex, width=200):
    m = regex.search(text)
    if not m:
        return ""
    start = max(0, m.start() - width // 2)
    end = min(len(text), m.end() + width // 2)
    return ("..." if start else "") + text[start:end].strip() + ("..." if end < len(text) else "")


def describe(filing, matched, text, exhibit_desc):
    parts = []
    if filing.get("primaryDocDescription"):
        parts.append(filing["primaryDocDescription"])
    items = [i.strip() for i in filing.get("items", "").split(",") if i.strip()]
    if items:
        parts.append("Items: " + "; ".join(f"{i} {ITEM_NAMES.get(i, '')}".strip() for i in items))
    if exhibit_desc:
        parts.append("Exhibit: " + exhibit_desc)
    parts.append("Mentions: " + ", ".join(matched))
    snippet = find_snippet(text, edgar.DEBT_RE[matched[0]])  # most specific term first
    if snippet:
        parts.append(f'Context: "{snippet}"')
    return " | ".join(parts)


def scan_documents(cik, filing):
    """Yield (url, exhibit_description, text) for each document to scan in a filing."""
    doc_url, index_url = edgar.filing_urls(cik, filing)
    yield doc_url, "", edgar.html_to_text(edgar.get_text(doc_url))
    if filing["form"].startswith("6-K"):
        for d in edgar.index_documents(index_url, edgar.get_text(index_url)):
            if d["type"].upper().startswith("EX-99") and d["url"].lower().endswith((".htm", ".html", ".txt")):
                yield d["url"], f"{d['type']} {d['description']}".strip(), edgar.html_to_text(edgar.get_text(d["url"]))


def scan_company(ticker, name, since):
    cik, title = edgar.lookup_cik(ticker)
    forms = edgar.CURRENT_FORMS | edgar.ANNUAL_FORMS
    candidates = [f for f in edgar.iter_filings(cik) if f["form"] in forms and f["filingDate"] >= since]
    print(f"\n{name} ({ticker}, {title}, CIK {cik}): {len(candidates)} filings since {since}")

    rows = []
    for f in sorted(candidates, key=lambda x: x["filingDate"], reverse=True):
        doc_url, index_url = edgar.filing_urls(cik, f)
        hit = None
        try:
            for url, exhibit_desc, text in scan_documents(cik, f):
                matched = edgar.debt_matches(text)
                if matched:
                    hit = (url, exhibit_desc, text, matched)
                    break
        except requests.RequestException as e:
            print(f"  ! {f['filingDate']} {f['form']}: fetch failed ({e})", file=sys.stderr)
            continue

        print(f"  {'match' if hit else 'skip '} {f['filingDate']} {f['form']:<6} {f['accessionNumber']}")
        if not hit:
            continue
        url, exhibit_desc, text, matched = hit
        rows.append({
            "company": name,
            "ticker": ticker,
            "filing_date": f["filingDate"],
            "form_type": f["form"],
            "description": describe(f, matched, text, exhibit_desc),
            "document_url": url,
            "filing_index_url": index_url,
            "accession_number": f["accessionNumber"],
        })
    print(f"  -> {len(rows)} matching filings")
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tickers", nargs="+", default=list(edgar.COMPANIES),
                    help="tickers to scan (default: %(default)s)")
    ap.add_argument("--since", default="2021-01-01", help="earliest filing date, YYYY-MM-DD (default: %(default)s)")
    ap.add_argument("--out", default="debt_filings.csv")
    args = ap.parse_args()
    edgar.configure()

    rows = []
    for t in args.tickers:
        t = t.upper()
        rows += scan_company(t, edgar.COMPANIES.get(t, t), args.since)

    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    print(f"\nSaved {len(rows)} matching filings for {len(args.tickers)} companies to {args.out}")


if __name__ == "__main__":
    main()
