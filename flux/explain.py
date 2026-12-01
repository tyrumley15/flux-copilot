"""
Step 4: Ask Claude to explain the flagged variances, then CHECK its work.

We give Claude three things:
  1. the flagged variances (numbers we computed ourselves, not the AI),
  2. the MD&A section of the company's filing (management's own explanation),
  3. strict instructions to quote the filing word for word.

Claude returns structured JSON (one entry per variance). Then we do what a
reviewer would do: for every quote Claude gives, we search the filing text
for it. Quotes we can find are marked "verified"; anything we cannot find is
marked so a human looks at it. The AI drafts; the code verifies; a person
signs off.
"""

from __future__ import annotations

import json
import re

import anthropic
import pandas as pd

MODEL = "claude-opus-5-5"

SYSTEM_PROMPT = """You are a senior financial analyst preparing a flux (variance) analysis \
workpaper for a quarterly close review, the way a Big 4 auditor or a corporate controller would.

You will receive a list of flagged variances (computed by code, treat the numbers as correct) \
and the Management's Discussion and Analysis (MD&A) section of the company's SEC filing.

For each flagged variance:
- Explain the main business drivers in 2 to 4 plain, specific sentences (prices, volumes, \
acquisitions, impairments, hedging, timing). Use numbers from the MD&A where it gives them.
- Support every claim with exact quotes copied word for word from the MD&A. Quotes must be \
continuous text from the filing, 10 to 60 words, with no edits, ellipses, or added words.
- If the MD&A does not explain a variance, say so plainly, set confidence to "low", and leave \
the quotes empty. Never invent a reason.
- Suggest one follow-up an auditor would request from the client (a document or analysis).

Note: MD&A in a 10-Q usually compares to the same quarter last year, and sometimes to the prior \
quarter. Say which comparison the filing's explanation addresses."""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "3-4 sentence overview of the quarter's key movements."},
        "explanations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "line_item": {"type": "string"},
                    "explanation": {"type": "string"},
                    "drivers": {"type": "array", "items": {"type": "string"}},
                    "supporting_quotes": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                    "follow_up": {"type": "string"},
                },
                "required": ["line_item", "explanation", "drivers", "supporting_quotes",
                             "confidence", "follow_up"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "explanations"],
    "additionalProperties": False,
}


def _money(x) -> str:
    if x is None or pd.isna(x):
        return "n/a"
    return f"${x / 1e6:,.1f}M"


def _pct(x) -> str:
    if x is None or pd.isna(x):
        return "n/a"
    return f"{x:+.1%}"


def variances_for_prompt(flux: pd.DataFrame) -> str:
    """Write the flagged rows as a small text table for the prompt."""
    lines = []
    for _, r in flux[flux.flagged].iterrows():
        parts = [f"- {r.line_item} ({r.statement}): current {_money(r.current)}"]
        if r.qoq_flag:
            parts.append(f"QoQ vs {_money(r.qoq_prior)} = {_money(r.qoq_change)} ({_pct(r.qoq_pct)})")
        if r.yoy_flag:
            parts.append(f"YoY vs {_money(r.yoy_prior)} = {_money(r.yoy_change)} ({_pct(r.yoy_pct)})")
        lines.append("; ".join(parts))
    return "\n".join(lines)


def explain_variances(company: str, quarter: str, flux: pd.DataFrame, mdna: str,
                      api_key: str | None = None, client: anthropic.Anthropic | None = None) -> dict:
    """Call Claude and return {"summary", "explanations": [...]} with quotes verified."""
    if client is None:
        client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()

    user_msg = (
        f"Company: {company}\nQuarter: {quarter}\n\n"
        f"Flagged variances:\n{variances_for_prompt(flux)}\n\n"
        f"<mdna>\n{mdna}\n</mdna>"
    )
    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_msg}],
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
        # If the main model declines, the API retries on a fallback model automatically.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude declined this request.")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("Response was cut off (max_tokens). Try fewer flagged items.")

    text = next(b.text for b in response.content if b.type == "text")
    result = json.loads(text)
    for item in result["explanations"]:
        item["quote_checks"] = [{"quote": q, "verified": quote_in_text(q, mdna)}
                                for q in item["supporting_quotes"]]
    result["usage"] = {"input_tokens": response.usage.input_tokens,
                       "output_tokens": response.usage.output_tokens}
    return result


def _normalize(s: str) -> str:
    """Lowercase, unify quote marks and dashes, drop table pipes, squash spaces."""
    s = s.lower()
    s = s.translate(str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-"}))
    s = s.replace("|", " ")
    return re.sub(r"\s+", " ", s).strip()


def quote_in_text(quote: str, text: str) -> bool:
    """True if the quote appears in the text (ignoring spacing, case and quote styles)."""
    q = _normalize(quote).strip(" .\"'")
    return bool(q) and q in _normalize(text)
