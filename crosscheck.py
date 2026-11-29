#!/usr/bin/env python3
"""
Cross-check debt_filings.csv against each company's latest annual report
(10-K or 20-F) and latest 10-Q, using their exhibit indexes and debt footnotes.
Runs offline from cache/ (run fetch_crosscheck_sources.py first).

Debt notes and subsequent-events notes are both searched.

Each row gets a "verified" value: "yes - <reason>" or "no - <reason>".
  1. Periodic reports (10-K, 20-F): yes, since they contain the debt note.
  2. Current reports (8-K, 6-K) are first classified. If debt appears only in
     passing (earnings, operating updates, unrelated deals): no.
  3. Debt transactions are verified, strongest evidence first:
       a. a debt exhibit in the 10-K/10-Q links to this filing's accession number
       b. a debt exhibit cites this form and filing date
       c. the debt note names the same instrument (coupon and maturity, defined
          term such as "DDTL 3.0 Facility", or administrative agent)
     If none of these match: no (often debt that was repaid or replaced before
     the latest reports).
  4. REVIEWED holds manual decisions, which take precedence over the rules.

Also writes debt_gaps.csv: debt exhibits in the 10-K/10-Q with no CSV row, plus
debt disclosed only in the footnotes (FOOTNOTE_ONLY).
"""

import csv
import json
import re
from datetime import date, timedelta

import edgar

CSV, GAPS = "debt_filings.csv", "debt_gaps.csv"
MANIFEST = edgar.CACHE / "crosscheck_manifest.json"

STRONG = re.compile(
    r"credit\s+agreement|loan\s+(?:and\s+security\s+)?agreement|credit\s+facilit|term\s+loan|delayed[\s-]+draw"
    r"|(?:senior|convertible|secured|exchangeable)\s+(?:senior\s+|secured\s+|unsecured\s+)?notes|notes\s+due\s+20\d\d"
    r"|promissory\s+note|indenture|note\s+purchase\s+agreement|loan\s+facilit|debt\s+financing|financing\s+facilit"
    r"|bridge\s+(?:loan|facilit)|notes\s+offering|offering\s+of\s+[^.]{0,80}notes|facility\s+agreement", re.I)
DEBT_EXHIBIT = re.compile(STRONG.pattern + r"|\bloan\b|\bguarant(?:y|ee)\b|pledge\s+agreement"
                          r"|security\s+agreement|form\s+of\s+[^|]{0,60}note|\bnotes?\s+due\b|debenture", re.I)
NOT_DEBT_EXHIBIT = re.compile(r"capped\s+call|warrant|equity\s+incentive|stock\s+option|employment|severance"
                              r"|indemnification|lease\b(?!.*loan)", re.I)
TXN_ITEMS = ("1.01", "1.02", "2.03", "2.04", "7.01", "8.01")

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
DATE_RE = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})\s*[,.]?\s*(\d{4})"
                     r"|\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b", re.I)
FORM_RE = re.compile(r"\b(8-K|6-K|10-Q|10-K|20-F|S-1|S-3|S-4|F-1|F-3|F-4|S-8)(?:/A)?\b")
EXNUM = re.compile(r"^\(?(\d{1,3}\.\d{1,3}(?:\.\d+)?[A-Za-z]?)\)?\s*[*†‡#^+]*\s*$")
SECTION_END = re.compile(r"^(?:ITEM|Item)\s+\d{1,2}[A-C]?\.|^PART\s+(?:II|III|IV)\b|^Report of Independent Registered|^SIGNATURES?$")
NOTE_HEAD = re.compile(r"^(?:NOTE\s+)?(\d{1,2})\s*(?:[.:–—]|\s-)\s*([A-Za-z].{2,80})$", re.I)
DEBT_HEAD = re.compile(r"debt|borrowing|notes payable|loans?\b|indebtedness|convertible (?:notes|debt|promissory)|credit facilit"
                       r"|subsequent events?", re.I)
ACRONYM_STOP = {"SEC", "LLC", "USD", "EUR", "SOFR", "GAAP", "IPO", "ESA", "ATM", "NYSE", "FASB", "IFRS", "USA", "CEO", "CFO", "LIBOR"}
GENERIC_TERMS = {"facility agreement", "credit agreements", "notes", "note", "credit agreement", "loan agreement", "indenture", "facility", "agreement",
                 "senior notes", "convertible notes", "loan", "loans", "credit facility", "term loan", "the notes",
                 "base indenture", "supplemental indenture", "purchase agreement", "security agreement",
                 "guarantee", "guaranty", "amendment", "lenders", "agent", "borrower", "company"}

# Manual decisions, keyed by accession number: (status, reason). These win over the rules.
REVIEWED = {
    "0000950103-25-008526": ("no", "Core Scientific merger agreement; matched only on Core Scientific's own convertible notes; not CoreWeave debt"),
    # Applied Digital
    "0001493152-26-014498": ("no", "Lease transaction (ELN-02 parent lease); mentions the 9.250% notes only as a covenant note; not a debt deal"),
    "0001493152-25-017609": ("no", "Joint-venture LLC agreement; mentions credit agreements only as restrictions; not a debt deal"),
    "0001144879-24-000207": ("yes", "Additional loans under the CIM APLD Lender Holdings promissory note of 2024-06-07 = 10-K Ex 10.49"),
    "0001144879-24-000133": ("yes", "Status update on the AI Bridge Funding unsecured promissory note of 2024-01-30 = 10-K Ex 10.32"),
    # TeraWulf
    "0001104659-22-034249": ("no", "Equity subscription agreement; mentions lenders' information rights only; not a debt deal"),
    "0001104659-26-043279": ("yes", "Lender commitments for the revolving credit facility signed 2026-05-07 (10-Q Note 10, Revolving Credit Agreement with Morgan Stanley Senior Funding)"),
    "0001628280-26-064757": ("yes", "Plan to upsize the revolving credit facility; done by Amendment No. 1 in the 8-K of 2026-10-23 (10-Q Note 10)"),
}

# Debt disclosed in the footnotes with no exhibit and no CSV row: ticker -> [(instrument, detail, where)].
FOOTNOTE_ONLY = {
    "CRWV": [
        ("OEM and Software License Financing Arrangements", "~$7.7B outstanding at 2026-09-30, incl. $1.5B OEM financing Jan 2026", "10-K Note 10/16; 10-Q Note 10"),
        ("Magnetar Loan (MagAI Capacity Agreement)", "$195M at 2026-09-30", "10-K Note 10; 10-Q Note 10"),
        ("Convertible Promissory Notes", "$172M issued for a 2025 acquisition; settled in shares Apr 2026", "10-K Note 10; 10-Q Note 10"),
        ("2024 Term Loan Facility", "$1.0B; repaid 2025-04-11", "10-K Note 10"),
    ],
    "IREN": [
        ("GPU Financing 2.0", "signed 2026-08-25; $2,447M capacity, $947M outstanding at 2026-09-30; parent guaranty = 10-Q Ex 10.3", "10-Q Note 19"),
        ("GPU Financing 3.0", "signed 2026-08-26; $363M capacity, $355M outstanding at 2026-09-30", "10-Q Note 19"),
        ("Other debt", "$14M at 2026-09-30, maturing 2027-2029", "10-Q Note 19"),
    ],
    "APLD": [
        ("Other debt", "$99.2M at 2026-08-31 (equipment and project-level notes)", "10-Q Note 9"),
    ],
}


# ---------------------------------------------------------------- parsing

def parse_date(m):
    try:
        if m.group(1):
            return date(int(m.group(3)), MONTHS[m.group(1)[:3].lower()], int(m.group(2)))
        y = int(m.group(6))
        return date(y + 2000 if y < 100 else y, int(m.group(4)), int(m.group(5)))
    except ValueError:
        return None


def exhibit_rows(raw):
    """Exhibit-index rows: {num, desc, accessions, form, date}."""
    out = []
    for tr in re.findall(r"(?is)<tr.*?</tr>", raw):
        cells = [c for c in (edgar._cell_text(x) for x in re.findall(r"(?is)<t[dh].*?</t[dh]>", tr)) if c]
        if not cells or not EXNUM.match(cells[0]):
            continue
        rest = " | ".join(cells[1:])
        if len(re.findall(r"[A-Za-z]", rest)) < 10:
            continue
        hrefs = re.findall(r'(?i)href="([^"]+)"', tr)
        accs = {re.sub(r"(\d{10})(\d{2})(\d{6})", r"\1-\2-\3", a)
                for a in re.findall(r"/data/\d+/(\d{18})/", " ".join(hrefs))}
        form = FORM_RE.findall(rest)
        dates = [d for d in (parse_date(m) for m in DATE_RE.finditer(rest)) if d]
        # Filing date = the last date after the form reference (earlier dates are usually "dated as of").
        fpos = [m.start() for m in FORM_RE.finditer(rest)]
        ref_dates = [parse_date(m) for m in DATE_RE.finditer(rest) if fpos and m.start() > fpos[0]]
        out.append({"num": EXNUM.match(cells[0]).group(1), "desc": rest, "accessions": accs,
                    "form": form[0] if form else "", "date": (ref_dates or [None])[-1] or (dates[-1] if form and dates else None)})
    return out


def is_debt_exhibit(desc):
    head = desc.split("(incorporated")[0].split("(Incorporated")[0]
    if re.fullmatch(r"\s*Form\s+of\s+(?:Debt\s+|Senior\s+|Subordinated\s+)?Indenture\.?\s*", head, re.I):
        return False  # shelf-registration template, not an agreement
    return bool(DEBT_EXHIBIT.search(head)) and not NOT_DEBT_EXHIBIT.search(head)


def debt_note(text):
    """Text of the debt-related notes to the financial statements (longest occurrence of each)."""
    lines = text.splitlines()
    heads = [(i, NOTE_HEAD.match(l)) for i, l in enumerate(lines) if len(l) < 100 and NOTE_HEAD.match(l)]
    best = {}
    for k, (i, m) in enumerate(heads):
        if not DEBT_HEAD.search(m.group(2)) or re.search(r"preferred|equity|stockholder|lease", m.group(2), re.I):
            continue
        nxt = next((j for j, mm in heads[k + 1:] if mm.group(1) != m.group(1)), len(lines))
        stop = next((j for j in range(i + 1, nxt) if SECTION_END.match(lines[j])), nxt)  # last note: stop at next Item
        nxt = min(nxt, stop)
        body = "\n".join(lines[i:nxt])
        title = f"Note {m.group(1)} ({m.group(2).strip()})"
        if len(body) < 300_000 and len(body) > len(best.get(title, "")):
            best[title] = body
    return best


def norm(s):
    return re.sub(r"\s+", " ", s.replace("’", "'").replace("“", '"').replace("”", '"'))


def coupon_rx(c):
    s = f"{float(c):g}"
    num = re.escape(s) + "0*" if "." in s else s + r"(?:\.0*)?"
    return rf"(?<![\d.]){num}\s?(?:%|per\s*cent)"


def amount_rx(amt, unit):
    """Regex matching a dollar amount in either millions or billions (e.g. $1.5 billion = $1,500 million)."""
    try:
        v = float(amt.replace(",", "")) * (1000 if unit.lower() == "billion" else 1)
    except ValueError:
        return None
    if v < 20:
        return None
    alts = {f"{v:,.0f}\\s+million", f"{v:.0f}\\s+million", f"{v:,.1f}\\s+million"}
    if v >= 1000:
        b = v / 1000
        alts |= {f"{b:g}\\s+billion", f"{b:.1f}\\s+billion", f"{b:.2f}\\s+billion"}
    return r"\$\s?(?:" + "|".join(a.replace(".", r"\.").replace(",", ",?") for a in sorted(alts)) + ")"


def identifiers(text):
    """Identifiers of the instrument a filing is about: [(kind, value, regex)], strongest first.

    Only the deal's own instrument is used: the first notes reference for a notes deal
    (later references are usually existing notes), or lender-side identifiers for a loan.
    """
    text = norm(text)
    first = STRONG.search(text)
    if not first:
        return []
    primary = "notes" if re.search(r"notes|indenture|debenture", first.group(0), re.I) else "loan"
    found = []  # (priority, position, kind, value, regex)

    def add(prio, pos, kind, value, rx):
        found.append((prio, pos, kind, value, re.compile(rx, re.I)))

    for m in re.finditer(r'"([A-Z0-9][^"]{3,60})"', text):
        t = m.group(1).strip()
        want = r"notes|debenture" if primary == "notes" else r"facilit|loan|credit|financing"
        if (t.lower() not in GENERIC_TERMS and re.search(want, t, re.I)
                and not re.fullmatch(r"(?:the\s+)?(?:additional|new|existing|initial|exchange|convertible|senior)?\s*(?:notes|loans?)", t, re.I)):
            add(0 if primary == "loan" else 1, m.start(), "defined term", t, re.escape(t))
        elif (primary == "loan" and re.fullmatch(r"[A-Z]{3,6}", t) and t not in ACRONYM_STOP
              and re.search(r"loan|facilit|credit", text[max(0, m.start() - 100):m.start()], re.I)):
            add(0, m.start(), "defined term", t, rf"\b{t}\b")
    if primary == "notes":
        notes_refs = []
        for m in re.finditer(r"(\d{1,2}(?:\.\d{1,3})?)\s?(?:%|per\s*cent\.?)\s+(?:[A-Za-z-]+\s+){0,5}?notes?\s+due\s+(?:\w+\s+\d{1,2},?\s+)?(20\d\d)", text, re.I):
            cp, y = coupon_rx(m.group(1)), m.group(2)
            notes_refs.append((m.start(), "coupon", f"{float(m.group(1)):g}% notes due {y}", rf"{cp}[^.]{{0,120}}{y}|{y}[^.]{{0,60}}{cp}"))
        for m in re.finditer(r"(\d{1,2}(?:\.\d{1,3})?)\s?(?:%|per\s*cent\.?)\s+(?:convertible|senior|secured|exchangeable)[\w\s]{0,30}?notes", text, re.I):
            notes_refs.append((m.start(), "coupon", f"{float(m.group(1)):g}% notes", rf"{coupon_rx(m.group(1))}[^.]{{0,60}}notes"))
        for m in re.finditer(r"notes\s+due\s+(20\d\d)", text, re.I):
            y = m.group(1)
            notes_refs.append((m.start() + 1, "maturity", f"notes due {y}", rf"notes\s+due\s+(?:\w+\s+\d{{1,2}},?\s+)?{y}|{y}\s+(?:\w+\s+){{0,3}}notes"))
        if notes_refs:
            pos, kind, value, rx = min(notes_refs)
            add(0, pos, kind, value, rx)
    else:
        for m in re.finditer(r"([A-Z][A-Za-z0-9.&'\-]+(?:,?\s+[A-Z][A-Za-z0-9.&'\-]+){0,5}),?\s+as\s+(?:the\s+)?(?:administrative\s+|facility\s+)?agent\b", text):
            name = re.sub(r"^(?:with|and|among|by|between|from)\s+", "", m.group(1)).strip(" ,")
            if len(name) > 5:
                add(1, m.start(), "agent", name, re.escape(name.split(",")[0]))
        for m in re.finditer(r"(?:credit agreement|loan agreement|promissory note|facility|loan)[^.]{0,80}?(?:with|payable\s+to|from)\s+"
                             r"((?:[A-Z][A-Za-z0-9.&'\-]+|of)(?:\s+(?:[A-Z][A-Za-z0-9.&'\-]+|of)){1,5})\s*(?:,|\(|as\b)", text, re.I):
            name = m.group(1)
            if name[0].isupper() and not re.match(r"(?:The|This|Such|Each|Certain|Lender|Investor|Holder|Purchaser|Company|Borrower)\b", name):
                add(3, m.start(), "counterparty", name, re.escape(name))
        for m in re.finditer(r"maturity\s+date[^.]{0,40}?\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+(20\d\d)", text):
            mon, y = m.group(1), m.group(2)
            add(2, m.start(), "maturity", f"matures {mon} {y}",
                rf"(?:facilit|loan)[^.]{{0,150}}{mon}\s+(?:\d{{1,2}},\s+)?{y}|{mon}\s+(?:\d{{1,2}},\s+)?{y}[^.]{{0,40}}(?:facilit|loan)")
    want = r"notes" if primary == "notes" else r"loan|facility|credit"
    for m in re.finditer(rf"(?:({want})[^.$]{{0,80}}?)?\$\s?([\d,]+(?:\.\d+)?)\s+(million|billion)(?:[^.]{{0,80}}?({want}))?", text, re.I):
        k = m.group(1) or m.group(4)
        rx = amount_rx(m.group(2), m.group(3)) if k else None
        if rx:
            add(2, m.start(), "amount", f"${m.group(2)} {m.group(3)} {k}", rf"{rx}[^.]{{0,120}}(?:{want})|(?:{want})[^.]{{0,120}}{rx}")
            break  # the first amount is the deal size
    out, seen = [], set()
    for prio, pos, kind, value, rx in sorted(found, key=lambda f: (f[0], f[1])):
        if value.lower() not in seen:
            seen.add(value.lower())
            out.append((kind, value, rx))
    return out


def item_segments(text):
    """Text under each 8-K item heading: all of Items 1.01-2.04, the start of Items 7.01/8.01/9.01."""
    heads = list(re.finditer(r"Item\s+(\d\.\d\d)\.?", text))
    segs = []
    for k, m in enumerate(heads):
        item = m.group(1)
        if item not in TXN_ITEMS + ("9.01",):
            continue
        end = next((h.start() for h in heads[k + 1:] if h.group(1) != item), len(text))
        cap = 15000 if item in ("1.01", "1.02", "2.03", "2.04") else 2500
        segs.append(text[m.end():min(end, m.end() + cap)])
    return segs


def deal_text(row, text):
    """The part of a current report that describes the transaction itself."""
    form = row["form_type"]
    if form.startswith("8-K"):
        return " ".join(item_segments(text))
    if "Exhibit:" in row["description"]:  # 6-K matched in an EX-99 press release: headline and lead
        return text[:600]
    return text if len(text) < 15000 else text[:1500]  # 6-K cover document


def filing_items(row):
    m = re.search(r"Items: ([^|]*)", row["description"])
    return re.findall(r"\d\.\d\d", m.group(1)) if m else []


def is_transaction(row, text):
    if {"2.03", "2.04"} & set(filing_items(row)):
        return True
    return bool(STRONG.search(deal_text(row, text)))


# ---------------------------------------------------------------- main

def load_reports(manifest):
    reports = {}
    for t, e in manifest.items():
        reps = []
        for kind in ("annual", "quarterly"):
            f = e.get(kind)
            if not f:
                continue
            raw = edgar.get_text(f["primary_url"])
            reps.append({"label": f.get("label") or f"{f['form']} {f['filingDate']}", "form": f["form"],
                         "accession": f["accession"], "filingDate": f["filingDate"],
                         "exhibits": exhibit_rows(raw), "notes": debt_note(edgar.html_to_text(raw, keep_lines=True))})
        reports[t] = reps
    return reports


def verify(row, reps, same_day):
    """Return (status, reason, evidence) where evidence is one of:
    manual, periodic, passing, exhibit, footnote, after, unmatched."""
    acc = row["accession_number"]
    if acc in REVIEWED:
        return (*REVIEWED[acc], "manual")
    labels = " and ".join(r["label"] for r in reps)
    for r in reps:
        if acc == r["accession"]:
            return "yes", f"Latest {r['form']}; debt disclosed in {', '.join(r['notes']) or 'its notes'}", "periodic"

    form = row["form_type"]
    if form in edgar.ANNUAL_FORMS:
        return "yes", f"Earlier annual report with debt footnotes (superseded by {reps[0]['label']})", "periodic"

    text = edgar.html_to_text(edgar.get_text(row["document_url"]))
    if not is_transaction(row, text):
        return "no", "Debt mentioned only in passing (results, operating update or unrelated agreement)", "passing"

    filed = date.fromisoformat(row["filing_date"])
    base_form = form.split("/")[0]
    for r in reps:
        for ex in r["exhibits"]:
            if is_debt_exhibit(ex["desc"]) and acc in ex["accessions"]:
                return "yes", f"= {r['form']} Ex {ex['num']}: {ex['desc'].split('|')[0][:110].strip()}", "exhibit"
    # A cited form + filing date counts only if no other CSV row of that form was filed on the cited date.
    for r in reps:
        for ex in r["exhibits"]:
            if not (is_debt_exhibit(ex["desc"]) and ex["form"] == base_form and ex["date"]):
                continue
            gap = abs((ex["date"] - filed).days)
            others = same_day.get((row["ticker"], base_form, ex["date"].isoformat()), set()) - {acc}
            if gap <= 1 and not others:
                return ("yes", f"= {r['form']} Ex {ex['num']} (cites {base_form} of {ex['date']}): "
                               f"{ex['desc'].split('|')[0][:90].strip()}", "exhibit")
    latest = max(r["filingDate"] for r in reps)
    if row["filing_date"] >= latest:
        return "no", f"Filed on/after the latest report ({latest}); can't be checked until the next 10-Q/10-K", "after"
    for kind, value, rx in identifiers(deal_text(row, text)) or identifiers(text[:5000]):
        for r in reps:
            for title, body in r["notes"].items():
                if rx.search(norm(body)):
                    return "yes", f"{r['form']} {title} names the same instrument ({kind}: {value})", "footnote"
    return "no", f"Debt transaction not found in {labels} exhibits or debt note (likely repaid, replaced or pre-period)", "unmatched"


INSTRUMENT_KIND = [("notes", re.compile(r"\bnotes\b|indenture|debenture", re.I)),
                   ("loan", re.compile(r"loan|credit|facilit|promissory", re.I))]


def kinds(text):
    return {k for k, rx in INSTRUMENT_KIND if rx.search(text)}


def link_announcements(rows, results):
    """An unverified debt filing is verified by a verified filing 7 days before to 14 days after it that
    names the same instrument, or is the same kind of instrument within 3 days (7 days for notes offerings)."""
    by_ticker = {}
    for i, r in enumerate(rows):
        by_ticker.setdefault(r["ticker"], []).append(i)
    for i, r in enumerate(rows):
        status, reason, ev = results[i]
        if ev not in ("unmatched", "after"):
            continue
        d0 = date.fromisoformat(r["filing_date"])
        t0 = deal_text(r, edgar.html_to_text(edgar.get_text(r["document_url"])))
        k0, i0 = kinds(t0), {v.lower() for _, v, _ in identifiers(t0)}
        best = None
        for j in by_ticker[r["ticker"]]:
            s, why, e = results[j]
            if j == i or e not in ("exhibit", "footnote"):
                continue
            dd = (date.fromisoformat(rows[j]["filing_date"]) - d0).days
            tj = deal_text(rows[j], edgar.html_to_text(edgar.get_text(rows[j]["document_url"])))
            shared = i0 & {v.lower() for _, v, _ in identifiers(tj)}
            common = k0 & kinds(tj)
            # notes offerings run launch -> pricing -> closing within about a week; loans need a shared identifier
            close = common and (-3 <= dd <= 3 or ("notes" in common and -7 <= dd <= 7))
            if -7 <= dd <= 14 and (shared or close) and (best is None or abs(dd) < best[0]):
                best = (abs(dd), j)
        if best:
            j = best[1]
            results[i] = ("yes", f"Same deal as the {rows[j]['form_type']} of "
                                 f"{rows[j]['filing_date']} ({results[j][1][:90]})", "announcement")


def main():
    manifest = json.loads(MANIFEST.read_text())
    reports = load_reports(manifest)

    with open(CSV, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        fields = [f for f in reader.fieldnames if f != "verified"]
        rows = list(reader)
    fields.insert(fields.index("description") + 1, "verified")

    same_day = {}
    for r in rows:
        same_day.setdefault((r["ticker"], r["form_type"].split("/")[0], r["filing_date"]), set()).add(r["accession_number"])
    results = []
    for row in rows:
        reps = reports.get(row["ticker"], [])
        results.append(verify(row, reps, same_day) if reps
                       else ("no", "No 10-K/20-F/10-Q available to check against", "unmatched"))
    link_announcements(rows, results)

    counts = {}
    for row, (status, reason, _) in zip(rows, results):
        row["verified"] = f"{status} - {reason}"
        counts.setdefault(row["ticker"], {}).setdefault(status, 0)
        counts[row["ticker"]][status] += 1

    with open(CSV, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    # Gaps: debt exhibits whose source filing has no CSV row.
    csv_accs = {r["accession_number"] for r in rows}
    csv_keys = {(r["ticker"], r["form_type"].split("/")[0], r["filing_date"]) for r in rows}
    names = {r["ticker"]: r["company"] for r in rows}
    gaps, seen = [], set()
    for t, reps in reports.items():
        for r in reps:
            for ex in r["exhibits"]:
                if not is_debt_exhibit(ex["desc"]):
                    continue
                key = (t, ex["desc"][:120].lower())
                if key in seen:
                    continue
                seen.add(key)
                near = [(ex["date"] + timedelta(days=d)).isoformat() for d in (-1, 0, 1)] if ex["date"] else []
                in_csv = (ex["accessions"] & csv_accs or any((t, ex["form"], d) in csv_keys for d in near))
                if in_csv:
                    continue
                src = f"{ex['form']} {ex['date'] or ''}".strip() if ex["form"] else f"{r['form']} itself (filed herewith)"
                if ex["form"] in ("8-K", "6-K"):
                    why = "Current report not in CSV: debt terms not in its main document"
                elif ex["form"] in ("10-Q", "10-K", "20-F"):
                    why = f"Filed with a {ex['form']}; 10-Qs and exhibits aren't scanned"
                elif ex["form"]:
                    why = f"Filed with a {ex['form']} registration statement, which isn't scanned"
                else:
                    why = f"Filed as an exhibit to the {r['form']}; exhibits aren't scanned"
                gaps.append([names.get(t, t), t, f"Ex {ex['num']}: " + ex["desc"].split("|")[0].strip()[:250],
                             f"{r['label']} exhibit index", src, why])
        for inst, detail, where in FOOTNOTE_ONLY.get(t, []):
            gaps.append([names.get(t, t), t, f"{inst} ({detail})", where, "none (footnote only)", "No exhibit or current report"])

    with open(GAPS, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["company", "ticker", "agreement", "where_disclosed", "originally_filed_with", "why_missing"])
        w.writerows(gaps)

    for t, c in counts.items():
        print(f"{t}: {c}")
    print(f"{CSV}: {len(rows)} rows; {GAPS}: {len(gaps)} gaps")


if __name__ == "__main__":
    main()
