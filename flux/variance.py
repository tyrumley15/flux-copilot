"""
Step 3: Flux (variance) analysis.

For each line item we compare the current quarter with
  * the prior quarter (QoQ), and
  * the same quarter last year (YoY),
and flag the change if it is BOTH:
  * bigger than a dollar threshold (is it material?), and
  * bigger than a percent threshold (is it unusual for this line?).

This is the same two-part test auditors and close teams use. A $50M swing
on a $5B line (1%) is noise; a 40% swing on a $200K line is also usually
noise. Only lines that clear both bars need an explanation.
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from .financials import LINE_ITEMS


def _find_period(periods: list[str], current: str, days_back: int, tolerance: int = 12) -> str | None:
    cur = date.fromisoformat(current)
    for p in periods:
        gap = (cur - date.fromisoformat(p)).days
        if abs(gap - days_back) <= tolerance:
            return p
    return None


def compare_periods(df: pd.DataFrame, current: str) -> tuple[str | None, str | None]:
    """Return (prior quarter end, same quarter last year end) for a quarter end."""
    periods = sorted(df.period_end.unique())
    return _find_period(periods, current, 91), _find_period(periods, current, 365)


def default_dollar_threshold(df: pd.DataFrame, current: str) -> float:
    """
    Our default materiality guess: 1% of the quarter's revenue, rounded.
    (Real audit teams set this from planning materiality. This is a
    starting point the user can change in the sidebar.)
    """
    rev = df[(df.line_item == "Revenue") & (df.period_end == current)].value
    if rev.empty or rev.iloc[0] <= 0:
        return 10_000_000.0
    raw = abs(rev.iloc[0]) * 0.01
    magnitude = 10 ** (len(str(int(raw))) - 1)
    return float(round(raw / magnitude) * magnitude)


def flux_table(df: pd.DataFrame, current: str, dollar_threshold: float, pct_threshold: float) -> pd.DataFrame:
    """
    Build the flux table for one quarter.

    pct_threshold is a fraction (0.10 = 10%).
    Returns one row per line item with current, prior, change $ and %, and flags.
    """
    prior_q, prior_y = compare_periods(df, current)
    wide = df.pivot_table(index=["statement", "line_item"], columns="period_end",
                          values="value", aggfunc="first")
    meta = df[df.period_end == current].set_index("line_item")

    rows = []
    for (statement, item), series in wide.iterrows():
        cur_val = series.get(current)
        if pd.isna(cur_val):
            continue
        row = {"statement": statement, "line_item": item, "current": cur_val,
               "tag": meta.tag.get(item), "accn": meta.accn.get(item),
               "derived": bool(meta.derived.get(item, False))}
        for label, period in (("qoq", prior_q), ("yoy", prior_y)):
            prev = series.get(period) if period else None
            row[f"{label}_prior"] = prev
            if prev is None or pd.isna(prev):
                row[f"{label}_change"] = row[f"{label}_pct"] = None
                row[f"{label}_flag"] = False
                continue
            change = cur_val - prev
            pct = change / abs(prev) if prev else None
            row[f"{label}_change"] = change
            row[f"{label}_pct"] = pct
            big_dollar = abs(change) >= dollar_threshold
            # From zero to something is always an unusual percent change.
            big_pct = pct is None or abs(pct) >= pct_threshold
            row[f"{label}_flag"] = bool(big_dollar and big_pct)
        rows.append(row)

    out = pd.DataFrame(rows)
    if out.empty:
        return out
    out["flagged"] = out.qoq_flag | out.yoy_flag
    # Keep the line items in financial-statement order (as listed in LINE_ITEMS).
    order = {item.name: i for i, item in enumerate(LINE_ITEMS)}
    out = out.sort_values("line_item", key=lambda s: s.map(order))
    out.attrs.update({"current": current, "prior_q": prior_q, "prior_y": prior_y,
                      "dollar_threshold": dollar_threshold, "pct_threshold": pct_threshold})
    return out.reset_index(drop=True)
