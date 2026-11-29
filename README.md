# AI Infrastructure Debt Tracker

Tracks how AI infrastructure companies borrow, using SEC EDGAR filings. For six companies the scripts find every current and annual report that mentions a credit agreement, loan or notes, list them in one CSV, and check each row against the exhibit indexes and debt footnotes of the company's latest annual and quarterly reports.

| Company | Ticker | Filer type | Annual report used | Quarterly report used | Debt principal outstanding |
|---|---|---|---|---|---|
| CoreWeave | CRWV | 8-K / 10-K | 10-K filed 2026-03-02 | 10-Q filed 2026-11-12 | $47.5B (2026-09-30) |
| Nebius | NBIS | 6-K / 20-F | 20-F filed 2026-04-30 | 6-K filed 2026-11-12 (interim statements) | $16.5B (2026-09-30) |
| Applied Digital | APLD | 8-K / 10-K | 10-K filed 2026-07-29 | 10-Q filed 2026-10-07 | $6.7B (2026-08-31) |
| TeraWulf | WULF | 8-K / 10-K | 10-K filed 2026-02-27 | 10-Q filed 2026-11-06 | $5.7B in notes (2026-09-30) |
| Cipher Mining | CIFR | 8-K / 10-K | 10-K filed 2026-02-24 | 10-Q filed 2026-11-02 | $6.0B (2026-09-30) |
| IREN | IREN | 8-K / 10-K (6-K / 20-F before mid-2025) | 10-K filed 2026-08-27 | 10-Q filed 2026-11-05 | $10.0B (2026-09-30) |

Principal amounts come from each company's latest debt note, before unamortized discounts and issuance costs.

## Why it matters

The AI compute buildout is financed largely with debt. The companies here are GPU cloud providers ("neoclouds") and former bitcoin miners that now lease data centers to AI customers. Together they show the main structures in AI infrastructure credit:

- **Asset-level secured notes and loans.** These are issued by special-purpose subsidiaries and secured by data centers, GPUs and specific customer leases. Examples are CoreWeave's DDTLs, Cipher's Black Pearl and Stingray notes, Applied Digital's ComputeCo notes, and IREN's DDTL and USPP notes. Many are non-recourse to the parent.
- **High-yield senior notes and convertible notes** at the parent level. The convertibles are often paired with capped calls, which limit dilution if the notes convert.
- **Bridge loans and revolving credit facilities** used between financings.
- **Vendor and GPU financing.** These are often disclosed only in the footnotes, and for CoreWeave they make up the largest single line item.

8-Ks and 6-Ks show each new deal as it happens, and the 10-K, 10-Q and 20-F footnotes show the full picture, including debt that never got its own filing. Reading the two together is the only way to be sure the list is complete.

## Repository layout

| File | Purpose |
|---|---|
| `edgar.py` | Shared EDGAR helpers: User-Agent, rate limiting, download cache, filing-index parsing, debt keyword patterns, default company list |
| `edgar_debt_filings.py` | Scans each company's filings since 2021 and writes `debt_filings.csv` |
| `fetch_crosscheck_sources.py` | Downloads each company's latest annual and quarterly report and writes `cache/crosscheck_manifest.json` |
| `crosscheck.py` | Adds the `verified` column to the CSV and writes `debt_gaps.csv`; runs offline |
| `debt_filings.csv` | One row per matching filing: company, ticker, date, form, description, verified, links, accession number |
| `debt_gaps.csv` | Debt agreements in the latest reports that have no CSV row |

## How to run

The scripts need Python 3.9+ and `requests`; the `.venv` in this folder already has both. SEC requires a User-Agent that includes a contact email, and the scripts read it from `SEC_CONTACT_EMAIL`:

```bash
export SEC_CONTACT_EMAIL="you@example.com"

.venv/bin/python edgar_debt_filings.py          # 1. scan filings -> debt_filings.csv
.venv/bin/python fetch_crosscheck_sources.py    # 2. download the latest annual and quarterly reports
.venv/bin/python crosscheck.py                  # 3. add the verified column, write debt_gaps.csv (offline)
```

Options for step 1 are `--tickers CRWV IREN` and `--since 2024-01-01`. The default is all six companies, starting 2021-01-01.

- A full first run makes about 2,000 requests, under SEC's limit of 10 per second, and takes 10–15 minutes.
- Filing documents are cached in `cache/` and never downloaded twice, so later runs only fetch new filings.
- Step 1 rewrites the CSV without the `verified` column, so always run steps 2 and 3 after it.

**What is scanned:** for 8-K, 10-K and 20-F filings, the main document. For 6-Ks, the cover page plus the EX-99 exhibits, because a 6-K's cover page usually has no content.

## How rows are verified

`crosscheck.py` checks each row against the company's latest annual report and the latest quarterly report filed after it. Nebius files no 10-Qs, so its quarterly report is the latest 6-K with interim financial statements. The script reads each report's exhibit index, its debt notes and its subsequent-events note.

1. **Annual reports** (10-K, 20-F) are verified, because they contain the debt notes.
2. **Current reports** (8-K, 6-K) are first classified. A filing counts as a debt transaction if it reports Item 2.03 or 2.04, or if its deal text (Items 1.01, 1.02, 7.01 and 8.01, or a 6-K's headline) describes a loan, credit facility, notes offering or indenture. Earnings releases, operating updates and unrelated agreements are marked `no`.
3. **Debt transactions** are verified by the strongest evidence available:
   - **a.** A debt exhibit in the latest report links to this filing's accession number.
   - **b.** A debt exhibit cites this form and filing date. This only counts if no other row was filed that day.
   - **c.** A debt note names the same instrument: the deal's own coupon and maturity, a defined term such as "DDTL 4.0 Facility", the administrative agent or lender, the maturity date, or the deal size.
   - **d.** Launch, pricing and closing filings of the same deal are linked. They need a shared identifier, or the same kind of instrument within 3 days (7 days for notes offerings).
   - Rows filed after the latest report are marked as not checkable yet.
4. **Manual decisions** in `REVIEWED` take precedence over these rules.

The `verified` column reads `yes - <reason>` or `no - <reason>`, and the reason cites the exhibit, note or linked filing it relies on. I tuned the rules on CoreWeave first, where they reproduce a full manual review (22 of 23 rows). I then reviewed every row for the other five companies by hand. The manual decisions cover cases the rules get wrong, such as a lease or joint-venture agreement that mentions existing notes, or a revolver announced weeks before it was signed.

## Results

| Ticker | Rows | Verified (yes) | Not a debt deal | Debt, but not in latest reports | Too new to check |
|---|---|---|---|---|---|
| CRWV | 23 | 22 | 1 | 0 | 0 |
| NBIS | 73 | 27 | 41 | 5 | 0 |
| APLD | 51 | 42 | 7 | 1 | 1 |
| WULF | 43 | 37 | 2 | 4 | 0 |
| CIFR | 31 | 29 | 1 | 1 | 0 |
| IREN | 68 | 23 | 41 | 4 | 0 |
| **Total** | **289** | **180** | **93** | **15** | **1** |

- **"Not a debt deal"** rows are mostly Nebius and IREN 6-K earnings releases and monthly updates that mention notes in passing.
- **"Debt, but not in latest reports"** rows are older debt that has since been repaid, converted or restructured. Examples are Yandex's 2020 convertible notes, TeraWulf's 2022 Yorkville and insider notes, and IREN's 2022 non-recourse SPV equipment loans.
- **"Too new to check"** is Applied Digital's bridge loan of 2026-11-24, filed after its latest 10-Q.

`debt_gaps.csv` lists 35 debt agreements with no CSV row:

- **CoreWeave:** pre-IPO credit agreements filed with the S-1, amendments filed only with a 10-Q or 10-K, and footnote-only debt (OEM and software financing, the Magnetar loan).
- **IREN:** GPU Financing 2.0 and 3.0 ($2.8B capacity, signed August 2026), disclosed only in the 10-Q.
- **Applied Digital and Cipher:** S-1 loans and amendments filed with a 10-Q.

## CoreWeave debt summary

The largest borrower tracked. Balances are principal outstanding at 2026-09-30, from 10-Q Note 10.

| Instrument | Size | Signed or issued | Maturity | Outstanding ($M) |
|---|---|---|---|---|
| DDTL 1.0 / 2.0 / 2.1 / 3.0 (recourse) | $15.5B combined | Jul 2023 – Sep 2025 | 2028–2031 | 8,752 |
| DDTL 4.0 (non-recourse) | $8.5B | Mar 2026 | Mar 2032 | 4,583 |
| DDTL 5.0 / 5.5 | $5.7B combined | May / Aug 2026 | 2031 | 4,304 |
| Revolving credit facility | $2.5B | Jun 2024 (amended 2025) | Nov 2029 | 1,200 |
| Senior notes: 9.25% 2030, 9.00% 2031, 9.75% 2031, 9.625% 2032, 8.50% EUR 2032 | — | May 2025 – Jun 2026 | 2030–2032 | 10,022 |
| Convertible notes: 2031, 2032, 2033 | — | Dec 2025 – Sep 2026 | 2031–2033 | 10,788 |
| OEM and software financing | — | Ongoing | 2026–2030 | 7,661 |
| Magnetar loan | $230M | Feb 2025 | Jan 2029 | 195 |
| **Total principal** | | | | **47,505** |

$42.2B is recourse to CoreWeave, Inc. and $5.4B is non-recourse. $10.6B is due within 12 months.

## Limitations

- **Only main documents and 6-K press releases are scanned.** 8-K exhibits and 10-Qs aren't scanned, so agreements filed only as exhibits are missed; `debt_gaps.csv` lists the ones found so far.
- **Matching relies on rules plus a manual review.** The rules use text patterns, and the manual decisions apply to the reports listed above. Both need re-checking when new periodic reports come out.
- **Coverage starts in 2021** (change it with `--since`). Older debt only shows up if the latest reports still mention it.
- **The data comes from SEC EDGAR and is not investment advice.**
