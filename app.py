"""
Flux Copilot: AI-assisted flux (variance) analysis on real SEC filings.

Run it with:   streamlit run app.py
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from flux.edgar import SAMPLE_COMPANIES, fetch_mdna, filing_url, load_company_facts, mdna_from_upload
from flux.explain import explain_variances
from flux.financials import available_quarters, build_quarterly_table, quarter_label
from flux.variance import default_dollar_threshold, flux_table

st.set_page_config(page_title="Flux Copilot", page_icon="📊", layout="wide")

SERIES = "#257de0"     # bar color
HIGHLIGHT = "#0f4a96"  # the quarter under review


def secret(name: str) -> str | None:
    """Read a setting from Streamlit secrets or environment variables."""
    try:
        if name in st.secrets:
            return st.secrets[name]
    except Exception:  # noqa: BLE001 - no secrets file is fine
        pass
    return os.environ.get(name)


if secret("SEC_USER_AGENT"):
    os.environ["SEC_USER_AGENT"] = secret("SEC_USER_AGENT")


@st.cache_data(show_spinner="Pulling XBRL data from SEC EDGAR...", ttl=3600)
def get_data(ticker: str, use_sample: bool):
    facts, source = load_company_facts(ticker, use_sample=use_sample)
    return facts, source, build_quarterly_table(facts)


@st.cache_data(show_spinner="Reading the MD&A section of the filing...", ttl=3600)
def get_mdna(cik: int, accn: str):
    return fetch_mdna(cik, accn)


DEMO_DIR = Path(__file__).parent / "sample_data" / "demo"
DEMO_NAMES = [f.stem for f in DEMO_DIR.glob("*.json")] if DEMO_DIR.exists() else []


def load_demo(ticker: str, period_end: str) -> dict | None:
    """A saved real run (sample_data/demo/TICKER_YYYY-MM-DD.json), shown when there is no API key."""
    path = DEMO_DIR / f"{ticker}_{period_end}.json"
    return json.loads(path.read_text()) if path.exists() else None


def money(x) -> str:
    if x is None or pd.isna(x):
        return ""
    sign = "-" if x < 0 else ""
    x = abs(x)
    return f"{sign}${x / 1e9:,.2f}B" if x >= 1e9 else f"{sign}${x / 1e6:,.1f}M"


def pct(x) -> str:
    return "" if x is None or pd.isna(x) else f"{x:+.1%}"


# ---------------------------------------------------------------- sidebar
with st.sidebar:
    st.header("Setup")
    choice = st.selectbox(
        "Company",
        ["FANG - Diamondback Energy", "ARLP - Alliance Resource Partners", "Other ticker..."])
    if choice.startswith("Other"):
        ticker = st.text_input("Ticker", "XOM").upper().strip()
    else:
        ticker = choice.split(" ")[0]
    use_sample = st.toggle(
        "Use bundled snapshot", value=False, disabled=ticker not in SAMPLE_COMPANIES,
        help="Uses a saved copy of the SEC data instead of downloading it live.")

try:
    facts, source, quarterly = get_data(ticker, use_sample)
except Exception as exc:  # noqa: BLE001
    st.error(f"Could not load data for {ticker}: {exc}")
    st.stop()

if quarterly.empty:
    st.error("No usable financial data found for this company.")
    st.stop()

company = facts.get("entityName", ticker)
cik = int(facts.get("cik"))
quarters = available_quarters(quarterly)

with st.sidebar:
    current = st.selectbox("Quarter to review", quarters, format_func=quarter_label)
    st.subheader("Flag a change when it is over BOTH")
    default_th = default_dollar_threshold(quarterly, current)
    dollar_m = st.number_input(
        "Dollar threshold ($M)", min_value=0.0, value=default_th / 1e6, step=1.0,
        help="Default: 1% of the quarter's revenue, a rough stand-in for materiality.")
    pct_threshold = st.slider("Percent threshold", 1, 50, 10, format="%d%%") / 100
    st.divider()
    api_key = secret("ANTHROPIC_API_KEY") or st.text_input(
        "Anthropic API key", type="password", help="Needed only for AI explanations.")

flux = flux_table(quarterly, current, dollar_m * 1e6, pct_threshold)
meta = flux.attrs

# ---------------------------------------------------------------- header
st.title("📊 Flux Copilot")
st.caption("AI-assisted flux analysis on SEC filings: flag material swings, then draft "
           "explanations that cite the company's own MD&A.")
st.markdown(f"**{company}** · {quarter_label(current)} · Source: {source}")

flagged = flux[flux.flagged]
rev = flux[flux.line_item == "Revenue"]
ni = flux[flux.line_item == "Net income"]
c1, c2, c3 = st.columns(3)
if not rev.empty:
    c1.metric("Revenue", money(rev.current.iloc[0]), pct(rev.yoy_pct.iloc[0]) + " YoY" if pd.notna(rev.yoy_pct.iloc[0]) else None)
if not ni.empty:
    c2.metric("Net income", money(ni.current.iloc[0]), pct(ni.yoy_pct.iloc[0]) + " YoY" if pd.notna(ni.yoy_pct.iloc[0]) else None)
c3.metric("Lines flagged for review", f"{len(flagged)} of {len(flux)}")

# ---------------------------------------------------------------- flux table
st.subheader("1. Flux table")
st.caption(f"Compared with {quarter_label(meta['prior_q']) if meta['prior_q'] else 'n/a'} (QoQ) "
           f"and {quarter_label(meta['prior_y']) if meta['prior_y'] else 'n/a'} (YoY). "
           f"Flag = change over {money(meta['dollar_threshold'])} and over {meta['pct_threshold']:.0%}. "
           "Q4 figures and cash-flow quarters are derived from year-to-date totals (marked *).")

show = pd.DataFrame({
    "Flag": flux.flagged.map({True: "⚑", False: ""}),
    "Statement": flux.statement,
    "Line item": flux.line_item + flux.derived.map({True: " *", False: ""}),
    quarter_label(current): flux.current.map(money),
    "QoQ $": flux.qoq_change.map(money),
    "QoQ %": flux.qoq_pct.map(pct),
    "YoY $": flux.yoy_change.map(money),
    "YoY %": flux.yoy_pct.map(pct),
    "XBRL tag": flux.tag,
})


FLAG_BG = "background-color: rgba(242,166,0,0.25); font-weight: 600"


def highlight(row):
    """Shade the cells that tripped the flag: QoQ cells, YoY cells, or both."""
    r = flux.loc[row.name]
    styles = []
    for col in row.index:
        hit = (col.startswith("QoQ") and r.qoq_flag) or (col.startswith("YoY") and r.yoy_flag) \
            or (col in ("Flag", "Line item") and r.flagged)
        styles.append(FLAG_BG if hit else "")
    return styles


st.dataframe(show.style.apply(highlight, axis=1), hide_index=True, width="stretch",
             height=min(38 * (len(show) + 1), 700))

# ---------------------------------------------------------------- trend chart
st.subheader("2. Trend for one line item")
default_item = flagged.line_item.iloc[0] if not flagged.empty else flux.line_item.iloc[0]
item = st.selectbox("Line item", list(flux.line_item), index=list(flux.line_item).index(default_item))
hist = quarterly[(quarterly.line_item == item) & (quarterly.period_end <= current)].tail(9)
fig = go.Figure(go.Bar(
    x=[quarter_label(p) for p in hist.period_end], y=hist.value / 1e6,
    marker=dict(color=[HIGHLIGHT if p == current else SERIES for p in hist.period_end], cornerradius=4),
    hovertemplate="%{x}<br>$%{y:,.1f}M<extra></extra>"))
fig.update_layout(height=300, margin=dict(l=0, r=0, t=10, b=0), yaxis_title="$ millions",
                  bargap=0.45, plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
fig.update_yaxes(tickformat=",.0f", gridcolor="rgba(128,128,128,0.2)", zerolinecolor="rgba(128,128,128,0.4)")
st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})

# ---------------------------------------------------------------- AI explanations
st.subheader("3. AI variance explanations")
current_accn = quarterly[(quarterly.period_end == current) & (~quarterly.derived)].accn.mode()
accn = current_accn.iloc[0] if not current_accn.empty else None
if accn:
    st.caption(f"Explanations are drafted from the MD&A of filing "
               f"[{accn}]({filing_url(cik, accn)}). Every quote is checked against the filing text.")

run_key = (ticker, current, len(flagged))


def run_claude(mdna: str, doc_url: str) -> None:
    try:
        with st.spinner("Claude is reading the MD&A and drafting explanations (about a minute)..."):
            res = explain_variances(company, quarter_label(current), flux, mdna, api_key=api_key)
        res["meta"] = {"ticker": ticker, "company": company, "period_end": current,
                       "dollar_threshold": dollar_m * 1e6, "pct_threshold": pct_threshold,
                       "model": "claude-opus-5-5", "doc_url": doc_url,
                       "generated_at": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d %H:%M UTC")}
        st.session_state["result"] = res
        st.session_state["result_key"] = run_key
        st.session_state["doc_url"] = doc_url
    except Exception as exc:  # noqa: BLE001
        st.error(f"Claude step failed: {exc}")


if flagged.empty:
    st.info("Nothing flagged at these thresholds. Lower them in the sidebar to see more.")
elif not api_key:
    demo = load_demo(ticker, current)
    if demo:
        m = demo["meta"]
        st.info(f"**Demo mode:** showing a saved, real Claude run from {m['generated_at']} "
                f"(flag thresholds {money(m['dollar_threshold'])} and {m['pct_threshold']:.0%}). "
                "Add an Anthropic API key in the sidebar to run it live on any company and quarter.")
        st.session_state["result"] = demo
        st.session_state["result_key"] = run_key
        st.session_state["doc_url"] = m.get("doc_url")
    else:
        st.info("Add an Anthropic API key in the sidebar to generate explanations. "
                "Saved demo runs: " + ", ".join(sorted(DEMO_NAMES)) if DEMO_NAMES else
                "Add an Anthropic API key in the sidebar to generate explanations.")
else:
    if st.button(f"Explain {len(flagged)} flagged variances with Claude", type="primary"):
        try:
            mdna, doc_url = get_mdna(cik, accn)
        except Exception as exc:  # noqa: BLE001 - SEC sometimes blocks cloud servers
            st.session_state["sec_blocked"] = (run_key, str(exc))
            mdna = None
        if mdna:
            run_claude(mdna, doc_url)
        elif mdna == "":
            st.session_state["sec_blocked"] = (run_key, "MD&A section not found in the filing")

    # Fallback when SEC refuses the download: the user supplies the filing instead.
    blocked = st.session_state.get("sec_blocked")
    if blocked and blocked[0] == run_key and st.session_state.get("result_key") != run_key:
        st.warning(
            "SEC EDGAR didn't let this server download the filing text "
            f"({blocked[1][:120]}). You can give it the filing yourself instead: open the "
            f"[filing on sec.gov]({filing_url(cik, accn)}), download the main 10-Q/10-K document "
            "(.htm), and upload it here. Or paste the MD&A section as text.")
        upload = st.file_uploader("Upload the filing (.htm or .txt)", type=["htm", "html", "txt"])
        pasted = st.text_area("...or paste the MD&A text", height=120)
        if st.button("Explain using this filing", disabled=not (upload or pasted.strip())):
            mdna = mdna_from_upload(upload.getvalue()) if upload else pasted
            run_claude(mdna, filing_url(cik, accn))

result = st.session_state.get("result")
if result and st.session_state.get("result_key") == run_key:
    st.markdown(f"**Summary.** {result['summary']}")
    badge = {"high": "🟢 High", "medium": "🟡 Medium", "low": "🔴 Low"}
    for ex in result["explanations"]:
        checks = ex.get("quote_checks", [])
        ok = sum(c["verified"] for c in checks)
        with st.expander(f"{ex['line_item']} · confidence {badge.get(ex['confidence'], ex['confidence'])} "
                         f"· {ok}/{len(checks)} quotes verified", expanded=True):
            st.write(ex["explanation"])
            if ex["drivers"]:
                st.markdown("**Drivers:** " + "; ".join(ex["drivers"]))
            for c in checks:
                mark = "✅ found in filing" if c["verified"] else "⚠️ not found word for word, check manually"
                st.markdown(f"> {c['quote']}\n\n{mark}")
            st.markdown(f"**Suggested follow-up:** {ex['follow_up']}")
    st.caption(f"Model: claude-opus-5-5 · tokens in/out: {result['usage']['input_tokens']:,} / "
               f"{result['usage']['output_tokens']:,} · [Source document]({st.session_state.get('doc_url')})")
    st.download_button("Download AI results (JSON)", json.dumps(result, indent=2),
                       file_name=f"{ticker}_{current}.json", mime="application/json",
                       help="Save this run. Files in sample_data/demo/ are shown to visitors without a key.")

# ---------------------------------------------------------------- export
st.subheader("4. Export workpaper")
buf = io.BytesIO()
with pd.ExcelWriter(buf, engine="openpyxl") as xl:
    flux.to_excel(xl, sheet_name="Flux", index=False)
    if result and st.session_state.get("result_key") == run_key:
        pd.DataFrame([{
            "Line item": e["line_item"], "Explanation": e["explanation"],
            "Drivers": "; ".join(e["drivers"]), "Confidence": e["confidence"],
            "Quotes (verified?)": "\n".join(f"[{'OK' if c['verified'] else 'CHECK'}] {c['quote']}"
                                            for c in e.get("quote_checks", [])),
            "Follow-up": e["follow_up"]} for e in result["explanations"]]
        ).to_excel(xl, sheet_name="Explanations", index=False)
st.download_button("Download Excel workpaper", buf.getvalue(),
                   file_name=f"{ticker}_{current}_flux.xlsx",
                   mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

st.divider()
st.caption("Built by Ty with Python, SEC EDGAR XBRL data and Claude. "
           "AI drafts are a starting point for review, not audit evidence.")
