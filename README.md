# Flux Copilot

**AI-assisted flux analysis on real SEC filings.** Pick a public company and a quarter.
Flux Copilot pulls the numbers from SEC EDGAR, flags material quarter-over-quarter and
year-over-year swings, and has Claude draft an explanation for each one. Every
explanation quotes the company's own MD&A, and the app checks each quote against the
filing before a human reviews it.

Built on the two energy companies I audited as an intern: **Diamondback Energy (FANG)**
and **Alliance Resource Partners (ARLP)**. It works for any SEC filer.

## Why I built it

Flux analysis is a core step in every month-end close and every quarterly review. On
my audit internships, explaining variances meant pulling the numbers, setting
thresholds, reading MD&A and board materials, and writing up each swing by hand. It's
slow and repetitive, and it's the kind of work close automation tools like Numeric are
built to speed up. I wanted to see how far I could get with public data and an LLM,
while keeping a reviewer's skepticism built in.

## How it works

```
SEC EDGAR (XBRL)  ->  quarterly table  ->  flux test  ->  Claude reads MD&A  ->  quote check  ->  Excel workpaper
```

| Step | File | What it does |
|---|---|---|
| 1. Get data | `flux/edgar.py` | Turns the ticker into the SEC's company ID, downloads the XBRL facts, and pulls the MD&A section out of the 10-Q/10-K |
| 2. Clean it | `flux/financials.py` | Maps XBRL tags to line items and builds a quarterly table. **Q4 = full year minus 9-month YTD**, and cash-flow quarters are de-cumulated from YTD |
| 3. Flag | `flux/variance.py` | Flags a line only if the change is over **both** a dollar threshold (materiality) and a percent threshold |
| 4. Explain | `flux/explain.py` | Sends the flagged lines and the MD&A to Claude and gets structured JSON back: explanation, drivers, exact quotes, confidence, and an auditor follow-up request |
| 5. Verify | `flux/explain.py` | Searches the filing for every quote. ✅ if it's there word for word, ⚠️ if not |
| 6. Show | `app.py` | Streamlit app with the flux table, a trend chart, explanation cards, and an Excel export |

## Design choices (good interview talking points)

- **The code does the math, not the AI.** Variances and flags are plain Python, so they're
  exact and repeatable. The model only writes the narrative.
- **Trust but verify.** LLMs can make up plausible quotes. Every quote is checked against
  the source text, and anything that doesn't match is flagged for a human. That's how an
  auditor treats a client's explanation.
- **"I don't know" is allowed.** The prompt tells Claude to say when the MD&A doesn't explain
  a swing and to mark it low confidence instead of guessing.
- **Audit trail.** The table shows which XBRL tag each number came from and which numbers were
  derived (Q4 and cash-flow quarters, marked \*). Each explanation links to the filing.
- **Two-part threshold.** Dollar and percent together, as in real flux reviews. The default
  dollar threshold is 1% of quarterly revenue. That's my rough stand-in for materiality, and
  you can change it in the sidebar.

## Run it yourself

```bash
pip install -r requirements.txt
cp .streamlit/secrets.toml.example .streamlit/secrets.toml   # then add your keys
streamlit run app.py
python -m pytest -q                                          # 8 tests
```

- **No API key?** The flux table, chart, and export all still work. Only the AI step needs an
  [Anthropic API key](https://console.anthropic.com/). One run costs roughly 10 to 20 cents
  (estimate).
- **Demo mode for visitors:** without a key, the app shows a saved real run for any company and
  quarter that has a file in `sample_data/demo/` (save one with the "Download AI results (JSON)"
  button after a live run).
- **Offline?** FANG and ARLP ship with a saved snapshot of their SEC data in `sample_data/`.
  The AI step needs internet, though, because it downloads the filing text.

## Known limits

- It only uses standard `us-gaap` tags. Company-specific tags (for example, Diamondback's
  lease operating expense) aren't included yet.
- Quarter labels assume a calendar fiscal year.
- MD&A explains the company's own comparisons (usually year over year), so explanations
  for quarter-over-quarter swings can be thinner.
- AI drafts are a starting point for review, not audit evidence.

## Ideas for next versions

- Add company-specific XBRL tags and production volumes, to build a price/volume bridge for oil and gas
- Compare against peer companies (FANG vs. other Permian producers)
- Let users upload their own trial balance (CSV) to run a month-end flux
