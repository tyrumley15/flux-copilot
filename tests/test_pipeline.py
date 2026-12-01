"""Run with:  python -m pytest -q"""
import json

import anthropic
import httpx2 as httpx  # the HTTP library the anthropic SDK uses

from flux.edgar import extract_mdna, html_to_text, load_company_facts
from flux.explain import explain_variances, quote_in_text
from flux.financials import build_quarterly_table, quarterly_values
from flux.variance import flux_table


def _quarterly(ticker):
    facts, _ = load_company_facts(ticker, use_sample=True)
    return build_quarterly_table(facts)


def value(df, item, end):
    return df[(df.line_item == item) & (df.period_end == end)].value.iloc[0]


def test_q4_is_full_year_minus_nine_months():
    df = _quarterly("FANG")
    # FY2025 revenue 15,026M minus 9M YTD 11,650M = 3,376M
    assert value(df, "Revenue", "2025-12-31") == 3_376_000_000


def test_cash_flow_quarters_from_ytd():
    df = _quarterly("FANG")
    # 9M YTD 2026 operating cash flow 8,016M minus 6M YTD 5,417M
    assert value(df, "Operating cash flow", "2026-09-30") == 8_016_000_000 - 5_417_000_000


def test_restated_value_wins():
    facts = [
        {"start": "2025-01-01", "end": "2025-03-31", "val": 100, "accn": "a", "form": "10-Q", "filed": "2025-05-01"},
        {"start": "2025-01-01", "end": "2025-03-31", "val": 90, "accn": "b", "form": "10-Q", "filed": "2026-05-01"},
    ]
    assert quarterly_values(facts, instant=False)["2025-03-31"]["value"] == 90


def test_flags_need_both_thresholds():
    df = _quarterly("FANG")
    flux = flux_table(df, "2026-09-30", dollar_threshold=50e6, pct_threshold=0.10)
    rev = flux[flux.line_item == "Revenue"].iloc[0]
    assert rev.yoy_flag            # +38% and +$1.5B
    assert not rev.qoq_flag        # -2.4%: big dollars, small percent
    ga = flux[flux.line_item == "General & administrative"].iloc[0]
    assert not ga.qoq_flag         # +15% but only $11M


def test_mdna_skips_table_of_contents():
    toc = "Item 2. Management's Discussion and Analysis of Financial Condition | 29\nItem 3. Quantitative and Qualitative Disclosures About Market Risk | 45\n"
    body = "ITEM 2. MANAGEMENT’S DISCUSSION AND ANALYSIS OF FINANCIAL CONDITION\n" + "Revenue rose. " * 1000
    text = toc + "financial statements...\n" + body + "\nITEM 3. QUANTITATIVE AND QUALITATIVE DISCLOSURES ABOUT MARKET RISK\nrisk"
    mdna = extract_mdna(text)
    assert mdna.startswith("MANAGEMENT’S DISCUSSION")  # the real section, not the TOC line
    assert "| 29" not in mdna and mdna.rstrip().endswith("ITEM 3.")


def test_html_to_text_keeps_table_rows():
    text = html_to_text("<table><tr><td>Oil</td><td>$1,000</td></tr><tr><td>Gas</td><td>$50</td></tr></table>")
    assert "Oil | $1,000" in text and "\n" in text.strip()


def test_quote_check_is_forgiving_on_formatting_only():
    filing = "Revenues increased  due to higher\nproduction volumes from the Endeavor merger."
    assert quote_in_text("revenues increased due to higher production volumes", filing)
    assert quote_in_text("“Revenues increased due to higher production volumes.”", filing)
    assert not quote_in_text("revenues increased due to higher oil prices", filing)


def test_explain_variances_with_fake_api():
    """Checks the request we send and how we read the response, without a real API key."""
    mdna = "Oil revenues increased by $1.2 billion primarily due to higher average realized prices."
    reply = {"summary": "Revenue rose on price.", "explanations": [{
        "line_item": "Revenue", "explanation": "Higher prices.", "drivers": ["price"],
        "supporting_quotes": ["Oil revenues increased by $1.2 billion primarily due to higher average realized prices",
                              "volumes fell sharply"],
        "confidence": "high", "follow_up": "Price/volume bridge."}]}
    seen = {}

    def handler(request: httpx.Request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": json.dumps(reply)}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 50}})

    client = anthropic.Anthropic(api_key="test", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    df = _quarterly("FANG")
    flux = flux_table(df, "2026-09-30", 50e6, 0.10)
    out = explain_variances("Diamondback", "Q3 2026", flux, mdna, client=client)

    assert seen["body"]["model"] == "claude-opus-5-5"
    assert seen["body"]["output_config"]["format"]["type"] == "json_schema"
    assert "<mdna>" in seen["body"]["messages"][0]["content"]
    checks = out["explanations"][0]["quote_checks"]
    assert [c["verified"] for c in checks] == [True, False]


def test_mdna_from_uploaded_html():
    from flux.edgar import mdna_from_upload
    html = ("<html><body><p>Item 2. Management's Discussion and Analysis of Financial Condition 29</p>"
            "<p>ITEM 2. MANAGEMENT'S DISCUSSION AND ANALYSIS OF FINANCIAL CONDITION</p>"
            + "<p>Oil revenue rose on higher volumes.</p>" * 300
            + "<p>ITEM 3. QUANTITATIVE AND QUALITATIVE DISCLOSURES ABOUT MARKET RISK</p></body></html>")
    mdna = mdna_from_upload(html.encode())
    assert "Oil revenue rose" in mdna and " 29" not in mdna
