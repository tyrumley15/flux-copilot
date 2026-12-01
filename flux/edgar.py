"""
Step 1: Get the data from SEC EDGAR.

Every public company files its financial statements with the SEC in a
machine-readable format called XBRL. The SEC publishes all of a company's
XBRL numbers as one JSON file ("companyfacts"), free, no API key needed.

This module:
  * turns a ticker (FANG) into the SEC's company ID (CIK)
  * downloads the company's XBRL numbers
  * downloads the text of a 10-Q / 10-K and cuts out the MD&A section,
    which is where management explains why the numbers moved

The SEC asks that every automated request carry a User-Agent with a
contact email. Set SEC_USER_AGENT (e.g. "Flux Copilot you@example.com").
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample_data"

# Companies bundled with the app so the demo works even without internet.
SAMPLE_COMPANIES = {
    "FANG": {"cik": 1539838, "file": "FANG.json"},  # Diamondback Energy
    "ARLP": {"cik": 1086600, "file": "ARLP.json"},  # Alliance Resource Partners
}


# The SEC blocks requests whose User-Agent has no contact email ("undeclared
# automated tool"), so the fallback below includes a generic one. Set your own
# with the SEC_USER_AGENT secret, e.g. "Flux Copilot your-name@your-email.com".
DEFAULT_USER_AGENT = "FluxCopilot/1.0 (github.com/tyrumley15/flux-copilot) flux-copilot@example.com"


def _headers() -> dict:
    ua = os.environ.get("SEC_USER_AGENT") or DEFAULT_USER_AGENT
    return {"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}


def _get(url: str, attempts: int = 3) -> requests.Response:
    """GET with a few polite retries. SEC returns 403/429 when it thinks we are
    going too fast, so we wait a little longer each time before giving up."""
    for attempt in range(attempts):
        resp = requests.get(url, headers=_headers(), timeout=30)
        if resp.status_code not in (403, 429, 500, 502, 503) or attempt == attempts - 1:
            break
        time.sleep(1.5 * (attempt + 1))
    resp.raise_for_status()
    return resp


def ticker_to_cik(ticker: str) -> int:
    """Look up a ticker in the SEC's ticker list and return its CIK number."""
    ticker = ticker.upper().strip()
    if ticker in SAMPLE_COMPANIES:
        return SAMPLE_COMPANIES[ticker]["cik"]
    data = _get("https://www.sec.gov/files/company_tickers.json").json()
    for row in data.values():
        if row["ticker"].upper() == ticker:
            return int(row["cik_str"])
    raise ValueError(f"Ticker {ticker} not found in SEC's ticker list")


def load_company_facts(ticker: str, use_sample: bool = False) -> tuple[dict, str]:
    """
    Return (companyfacts JSON, source description).

    Tries the live SEC API first. If that fails (no internet, SEC blocked)
    and we have a bundled snapshot for this ticker, falls back to it.
    """
    ticker = ticker.upper().strip()
    sample = SAMPLE_COMPANIES.get(ticker)

    if not use_sample:
        try:
            cik = ticker_to_cik(ticker)
            url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
            return _get(url).json(), "Live from SEC EDGAR"
        except Exception as exc:  # noqa: BLE001 - we want any failure to fall back
            if not sample:
                raise RuntimeError(f"Could not reach SEC EDGAR for {ticker}: {exc}") from exc

    if not sample:
        raise ValueError(f"No bundled sample for {ticker}. Samples: {', '.join(SAMPLE_COMPANIES)}")
    with open(SAMPLE_DIR / sample["file"]) as f:
        return json.load(f), "Bundled snapshot of SEC EDGAR data (Nov 30, 2026)"


def filing_url(cik: int, accession: str) -> str:
    """Link to the filing's index page on sec.gov (good for citations)."""
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.htm"


def find_primary_document(cik: int, accession: str) -> str:
    """Find the main HTML document of a filing using the SEC submissions API."""
    subs = _get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json").json()
    recent = subs["filings"]["recent"]
    for acc, doc in zip(recent["accessionNumber"], recent["primaryDocument"]):
        if acc == accession:
            return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{doc}"
    raise ValueError(f"Filing {accession} not in the company's recent filings list")


def html_to_text(html: str) -> str:
    """Turn filing HTML into plain text, keeping table rows on their own lines."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style"]):
        tag.decompose()
    for td in soup.find_all(["td", "th"]):
        td.append(" | ")
    for block in soup.find_all(["tr", "p", "div", "br", "li"]):
        block.append("\n")
    text = soup.get_text()
    text = text.replace(" ", " ").replace("​", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text


def extract_mdna(text: str) -> str:
    """
    Cut the MD&A section (Item 2 in a 10-Q, Item 7 in a 10-K) out of the filing.

    The heading appears twice: once in the table of contents and once where
    the section really starts. We take the LAST heading that is followed by a
    real section (more than 5,000 characters before the next heading, which is
    "Quantitative and Qualitative Disclosures About Market Risk").
    """
    starts = [m.start() for m in re.finditer(
        r"management[’']s discussion and analysis of financial condition", text, re.I)]
    ends = [m.start() for m in re.finditer(
        r"quantitative and qualitative disclosures? about market risk", text, re.I)]
    best = None
    for s in starts:
        nxt = next((e for e in ends if e > s + 5000), None)
        if nxt is not None:
            best = (s, nxt)  # keep the last one that qualifies
    if best is None:
        return ""
    return text[best[0]:best[1]].strip()


def fetch_mdna(cik: int, accession: str) -> tuple[str, str]:
    """Download a filing and return (MD&A text, URL of the document)."""
    url = find_primary_document(cik, accession)
    text = html_to_text(_get(url).text)
    return extract_mdna(text), url


def mdna_from_upload(data: bytes) -> str:
    """MD&A from a filing the user downloaded and uploaded (.htm/.html or .txt)."""
    raw = data.decode("utf-8", errors="ignore")
    text = html_to_text(raw) if "<" in raw[:5000] else raw
    return extract_mdna(text) or text
