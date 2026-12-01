"""
Step 2: Turn raw XBRL facts into a clean quarterly table.

Two accounting wrinkles make this harder than it looks:

1. Companies tag the same line item differently. Diamondback reports
   "Revenues"; Alliance reports "RevenueFromContractWithCustomer...".
   LINE_ITEMS below lists the tags we accept for each line, in order of
   preference, and we record which tag we used (an audit trail).

2. The SEC data has no "Q4". A 10-K reports the full year, and cash-flow
   statements in a 10-Q are year-to-date (6 months, 9 months). So we derive
   quarters the way you would by hand:
       Q4 = full year - nine months YTD
       Q2 cash flow = six months YTD - Q1
   Balance-sheet items are point-in-time, so no math is needed for them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd


@dataclass(frozen=True)
class LineItem:
    name: str
    statement: str          # "Income statement", "Cash flow", "Balance sheet"
    tags: tuple[str, ...]   # XBRL tags to try, in order of preference
    instant: bool = False   # True for balance-sheet (point-in-time) items


LINE_ITEMS: list[LineItem] = [
    # Income statement
    LineItem("Revenue", "Income statement", (
        "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax")),
    LineItem("Total costs and expenses", "Income statement", ("CostsAndExpenses",)),
    LineItem("Cost of revenue", "Income statement", ("CostOfRevenue",)),
    LineItem("Production taxes", "Income statement", ("ProductionTaxExpense",)),
    LineItem("Depreciation, depletion & amortization", "Income statement", (
        "DepreciationDepletionAndAmortization", "DepreciationAndAmortization")),
    LineItem("General & administrative", "Income statement", (
        "GeneralAndAdministrativeExpense", "SellingGeneralAndAdministrativeExpense")),
    LineItem("Impairment", "Income statement", (
        "ImpairmentOfOilAndGasProperties", "AssetImpairmentCharges")),
    LineItem("Operating income", "Income statement", ("OperatingIncomeLoss",)),
    LineItem("Gain (loss) on derivatives", "Income statement", ("DerivativeGainLossOnDerivativeNet",)),
    LineItem("Interest income (expense), net", "Income statement", ("InterestIncomeExpenseNonoperatingNet",)),
    LineItem("Interest expense", "Income statement", ("InterestExpense", "InterestExpenseNonoperating")),
    LineItem("Income from equity method investments", "Income statement", (
        "IncomeLossFromEquityMethodInvestments",)),
    LineItem("Pre-tax income", "Income statement", (
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",)),
    LineItem("Income tax expense", "Income statement", ("IncomeTaxExpenseBenefit",)),
    LineItem("Net income", "Income statement", ("NetIncomeLoss",)),
    # Cash flow
    LineItem("Operating cash flow", "Cash flow", ("NetCashProvidedByUsedInOperatingActivities",)),
    LineItem("Capital expenditures", "Cash flow", (
        "PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToExploreAndDevelopOilAndGasProperties")),
    LineItem("Acquisitions of oil & gas properties", "Cash flow", ("PaymentsToAcquireOilAndGasProperty",)),
    # Balance sheet
    LineItem("Cash and equivalents", "Balance sheet", ("CashAndCashEquivalentsAtCarryingValue",), True),
    LineItem("Accounts receivable", "Balance sheet", ("AccountsReceivableNetCurrent",), True),
    LineItem("Inventory", "Balance sheet", ("InventoryNet",), True),
    LineItem("Total current assets", "Balance sheet", ("AssetsCurrent",), True),
    LineItem("PP&E, net", "Balance sheet", ("PropertyPlantAndEquipmentNet",), True),
    LineItem("Total assets", "Balance sheet", ("Assets",), True),
    LineItem("Accounts payable", "Balance sheet", ("AccountsPayableCurrent", "AccountsPayableTradeCurrent"), True),
    LineItem("Total current liabilities", "Balance sheet", ("LiabilitiesCurrent",), True),
    LineItem("Long-term debt", "Balance sheet", ("LongTermDebtNoncurrent", "LongTermDebt"), True),
    LineItem("Total liabilities", "Balance sheet", ("Liabilities",), True),
    LineItem("Equity", "Balance sheet", ("StockholdersEquity", "PartnersCapital"), True),
]


def _days(start: str, end: str) -> int:
    return (date.fromisoformat(end) - date.fromisoformat(start)).days


def _latest_filed(facts: list[dict]) -> dict[tuple, dict]:
    """The same number appears in many filings (prior-year comparatives).
    Keep the most recently filed version, so restatements win."""
    best: dict[tuple, dict] = {}
    for f in facts:
        if f.get("form") not in ("10-Q", "10-K", "10-Q/A", "10-K/A"):
            continue
        key = (f.get("start"), f["end"])
        if key not in best or f["filed"] > best[key]["filed"]:
            best[key] = f
    return best


def quarterly_values(facts: list[dict], instant: bool) -> dict[str, dict]:
    """
    Return {quarter_end_date: {"value", "accn", "derived"}} for one tag.
    """
    facts_by_period = _latest_filed(facts)
    out: dict[str, dict] = {}

    if instant:
        for (_, end), f in facts_by_period.items():
            out[end] = {"value": f["val"], "accn": f["accn"], "derived": False}
        return out

    # Group cumulative (year-to-date) facts by the date the fiscal year started.
    by_start: dict[str, list[dict]] = {}
    for (start, end), f in facts_by_period.items():
        if start is None:
            continue
        d = _days(start, end)
        if 80 <= d <= 100:  # a true three-month number: use it directly
            out[end] = {"value": f["val"], "accn": f["accn"], "derived": False}
        if d >= 80:
            by_start.setdefault(start, []).append(f)

    # Fill missing quarters by subtracting consecutive YTD numbers.
    for start, group in by_start.items():
        group.sort(key=lambda f: f["end"])
        for prev, cur in zip(group, group[1:]):
            gap = _days(prev["end"], cur["end"])
            if 80 <= gap <= 100 and cur["end"] not in out:
                out[cur["end"]] = {"value": cur["val"] - prev["val"], "accn": cur["accn"], "derived": True}
    return out


def build_quarterly_table(companyfacts: dict) -> pd.DataFrame:
    """
    One row per (line item, quarter end). Columns:
    line_item, statement, period_end, value, tag, accn, derived
    """
    gaap = companyfacts.get("facts", {}).get("us-gaap", {})
    rows = []
    for item in LINE_ITEMS:
        filled: dict[str, dict] = {}
        for tag in item.tags:  # first tag that has a value for a period wins
            units = gaap.get(tag, {}).get("units", {}).get("USD")
            if not units:
                continue
            for end, v in quarterly_values(units, item.instant).items():
                if end not in filled:
                    filled[end] = {**v, "tag": tag}
        for end, v in filled.items():
            rows.append({"line_item": item.name, "statement": item.statement, "period_end": end, **v})
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    return df.sort_values(["line_item", "period_end"]).reset_index(drop=True)


def quarter_label(period_end: str) -> str:
    """'2026-09-30' -> 'Q3 2026' (calendar quarters; a guess for odd fiscal years)."""
    d = date.fromisoformat(period_end)
    return f"Q{(d.month - 1) // 3 + 1} {d.year}"


def available_quarters(df: pd.DataFrame) -> list[str]:
    """Quarter-end dates that have revenue or net income, newest first."""
    core = df[df.line_item.isin(["Revenue", "Net income"])]
    return sorted(core.period_end.unique(), reverse=True)
