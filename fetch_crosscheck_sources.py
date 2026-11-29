#!/usr/bin/env python3
"""
Download the periodic reports used to cross-check debt_filings.csv, for each
company in the CSV:
  - the latest annual report (10-K, or 20-F/40-F for foreign private issuers)
  - the latest 10-Q filed after that annual report; for 20-F filers, which
    file no 10-Qs, the latest 6-K whose exhibit has interim financial statements

Documents go into the shared cache/ folder; cache/crosscheck_manifest.json
records which filings were used.

  SEC_CONTACT_EMAIL="you@example.com" .venv/bin/python fetch_crosscheck_sources.py
"""

import argparse
import csv
import json
import re

import edgar


def latest(filings, forms, after=""):
    found = [f for f in filings if f["form"] in forms and f["filingDate"] > after]
    return max(found, key=lambda f: f["filingDate"]) if found else None


INTERIM_FS = re.compile(r"notes\s+to\s+(?:the\s+)?(?:unaudited\s+)?(?:interim\s+)?(?:condensed\s+)?"
                        r"(?:consolidated\s+)?(?:interim\s+)?financial\s+statements", re.I)


def interim_6k(cik, filings, after, limit=20):
    """Latest 6-K (after the annual report) whose EX-99 exhibit contains interim financial statements."""
    six_ks = sorted((f for f in filings if f["form"] == "6-K" and f["filingDate"] > after),
                    key=lambda f: f["filingDate"], reverse=True)[:limit]
    for f in six_ks:
        _, index_url = edgar.filing_urls(cik, f)
        for d in edgar.index_documents(index_url, edgar.get_text(index_url)):
            if d["type"].upper().startswith("EX-99") and d["url"].lower().endswith((".htm", ".html")):
                if INTERIM_FS.search(edgar.html_to_text(edgar.get_text(d["url"]))):
                    return {"form": "6-K", "label": f"6-K {f['filingDate']} (interim financial statements)",
                            "filingDate": f["filingDate"], "reportDate": f.get("reportDate"),
                            "accession": f["accessionNumber"], "primary_url": d["url"], "index_url": index_url}
    return None


def entry(cik, f):
    doc_url, index_url = edgar.filing_urls(cik, f)
    edgar.get_text(doc_url)
    edgar.get_text(index_url)
    return {"form": f["form"], "filingDate": f["filingDate"], "reportDate": f.get("reportDate"),
            "accession": f["accessionNumber"], "primary_url": doc_url, "index_url": index_url}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", default="debt_filings.csv")
    args = ap.parse_args()
    edgar.configure()

    with open(args.csv, newline="", encoding="utf-8") as fh:
        tickers = list(dict.fromkeys(r["ticker"] for r in csv.DictReader(fh)))

    manifest = {}
    for t in tickers:
        cik, _ = edgar.lookup_cik(t)
        filings = list(edgar.iter_filings(cik))
        annual = latest(filings, {"10-K", "20-F", "40-F"})
        quarterly = latest(filings, {"10-Q"}, after=annual["filingDate"]) if annual else None
        q_entry = entry(cik, quarterly) if quarterly else None
        if not q_entry and annual and annual["form"] in ("20-F", "40-F"):
            q_entry = interim_6k(cik, filings, annual["filingDate"])  # foreign issuers file interim results on 6-K
        manifest[t] = {"cik": cik, "annual": entry(cik, annual) if annual else None, "quarterly": q_entry}
        a, q = manifest[t]["annual"], q_entry
        print(f"{t}: annual {a['form']} {a['filingDate']}" if a else f"{t}: no annual report",
              f"| quarterly {q.get('label') or q['form'] + ' ' + q['filingDate']}" if q else "| no quarterly report after annual")

    edgar.CACHE.mkdir(exist_ok=True)
    (edgar.CACHE / "crosscheck_manifest.json").write_text(json.dumps(manifest, indent=2))
    print(f"\nSaved manifest to {edgar.CACHE / 'crosscheck_manifest.json'}")


if __name__ == "__main__":
    main()
