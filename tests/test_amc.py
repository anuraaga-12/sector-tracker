"""Direct fund-house disclosures: file-name dates, the generic Excel parser and scheme matching (offline)."""
import io
import zipfile

import openpyxl
import pandas as pd
import pytest

from tracker import config, funds as F, store
from tracker.providers import amc, mf


def _xlsx(sheets: dict[str, list[list]]) -> bytes:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _stocks(n: int, start: int = 0, frac: bool = False, total: float = 90.0):
    w = total / n
    return [[f"Company {i} Ltd", f"INE{i:04d}A0105", "Banks", 1000 + i, 50.0 + i, w / 100 if frac else w]
            for i in range(start, start + n)]


HEAD = ["Name of the Instrument", "ISIN", "Industry / Rating", "Quantity", "Market value (Rs. in Lakhs)", "% to NAV"]


def _scheme(title: str, frac: bool = False) -> list[list]:
    """One scheme block like SBI / ICICI: title rows, header, a section heading that also carries its
    subtotal, stocks, cash lines, a grand total, then a futures table that is not part of the portfolio."""
    k = 0.01 if frac else 1
    return [["XYZ Mutual Fund", None, "Back to Index"], ["SCHEME NAME :", title], ["PORTFOLIO STATEMENT AS ON :", "30 Nov 2026"],
            [], HEAD, ["Equity & Equity related Instruments", None, None, None, 9999.0, 90 * k], ["(a) Listed / awaiting listing"],
            *_stocks(12, frac=frac), ["Sub Total", None, None, None, 9999.0, 90 * k],
            ["TREPS", None, None, None, 300.0, 6 * k], ["Net Receivables / (Payables)", None, None, None, 200.0, 4 * k],
            ["Grand Total", None, None, None, 99999.0, 100 * k], [],
            ["Nifty Index 23-11-2026", "2026-11-23", "Long", 22818.8, 23098.9, 18683.45]]


def test_month_patterns_seen_on_fund_house_sites():
    nov = amc._month_re(pd.Timestamp("2026-11-30"))
    for name in ["sbi-midcap-fund-monthly-portfolio---november-2026.xlsx", "NIMF-MONTHLY-PORTFOLIO-30-Nov-26.xls",
                 "PPFCF_PPFAS_Monthly_Portfolio_Report_November_30_2026.xlsx", "Monthly Portfolio- Nov 30 2026.xlsx",
                 "helios-small-cap-fund-monthly-portfolio-as-on-30th-november-2026.xlsx",
                 "fw_uti_mf_scheme_portfolios_30.11.2026.zip", "Monthly_Portfolio_30_11_2026_c2a63f995a.xlsx",
                 "Monthly-Portfolio-Disclosure-November-2026.zip"]:
        assert nov.search(name), name
    for name in ["monthly-portfolio---october-2026.xlsx", "NIMF-MONTHLY-PORTFOLIO-30-Nov-25.xls", "november-2025.xlsx"]:
        assert not nov.search(name), name


def test_parse_stacked_schemes_with_subtotals_cash_and_trailing_futures():
    raw = _xlsx({"ALL": _scheme("XYZ Small Cap Fund") + [[]] + _scheme("XYZ Nifty Smallcap 250 Index Fund")})
    blocks = amc.parse_file("all.xlsx", raw)
    assert len(blocks) == 2
    df = blocks[0][1]
    assert df["pct_nav"].sum() == pytest.approx(100.0)              # subtotal, total and futures rows excluded
    assert (df["holding_type"] == "equity").sum() == 12
    assert set(df.loc[df["isin"].isna(), "holding_type"]) == {"money_market", "cash"}
    assert df["value_cr"].iloc[0] == pytest.approx(0.5)                # lakh → crore
    assert df["industry"].iloc[0] == "Banks"


def test_fractions_are_converted_to_percent():
    df = amc.parse_file("f.xlsx", _xlsx({"S": _scheme("XYZ Mid Cap Fund", frac=True)}))[0][1]
    assert df["pct_nav"].sum() == pytest.approx(100.0)


def test_match_picks_the_active_fund_not_index_or_large_and_mid():
    raw = _xlsx({"A": _scheme("XYZ Large & Mid Cap Fund"), "B": _scheme("XYZ Nifty Midcap 150 Index Fund"),
                 "C": _scheme("XYZ Mid Cap Fund (An open ended equity scheme predominantly investing in mid cap stocks)"),
                 "D": _scheme("XYZ Flexi Cap Fund")})
    blocks = amc.parse_file("pack.xlsx", raw)
    found = amc.match_blocks(blocks, {"1": "Mid cap", "2": "Flexi cap", "3": "Small cap"})
    assert set(found) == {"1", "2"}
    assert found["1"]["pct_nav"].sum() == pytest.approx(100.0)


def test_zip_packs_and_member_filter():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("XYZ Small Cap Fund.xlsx", _xlsx({"S": _scheme("XYZ Small Cap Fund")}))
        z.writestr("XYZ Liquid Fund.xlsx", _xlsx({"L": _scheme("XYZ Liquid Fund")}))
        z.writestr("XYZ Equity FOF ISIN Portfolio.xlsx", _xlsx({"M": _scheme("XYZ Midcap Fund")}))
    keep = lambda n: amc._wanted_member(n, {"Small cap", "Mid cap"})
    titles = [t for t, _ in amc.parse_file("pack.zip", buf.getvalue(), keep=keep)]
    assert any("Small Cap" in t for t in titles) and any("Midcap" in t for t in titles)
    assert not any("Liquid" in t for t in titles)


def test_due_month_ends():
    assert amc.due_month_ends(2, pd.Timestamp("2026-12-16").date()) == [pd.Timestamp("2026-11-30"), pd.Timestamp("2026-10-31")]
    assert amc.due_month_ends(1, pd.Timestamp("2026-12-11").date()) == [pd.Timestamp("2026-10-31")]


def test_refresh_falls_back_to_the_fund_house(monkeypatch, tmp_path):
    """Archive stuck at October: November comes from the fund house; a fund house without a source is skipped."""
    for name, fn in (("MF_NAV_FILE", "nav.csv.gz"), ("MF_HOLDINGS_FILE", "h.csv.gz"), ("MF_FUNDS_FILE", "f.csv"),
                     ("ISIN_FILE", "isin.csv.gz"), ("REFRESH_LOG", "log.json")):
        monkeypatch.setattr(config, name, tmp_path / fn)
    monkeypatch.setattr(config, "settings", lambda: {"funds": {"months": 2, "categories": {"Small cap": {
        "benchmark": {"code": 9, "name": "Index"}, "funds": {1: "SBI Small", 2: "HDFC Small"}}}}})
    idx = pd.bdate_range(end=pd.Timestamp.today(), periods=30)
    houses = {"1": "SBI Mutual Fund", "2": "HDFC Mutual Fund", "9": "Some Mutual Fund"}
    monkeypatch.setattr(mf, "nav_history", lambda c: ({"scheme_name": f"S{c}", "fund_house": houses[str(c)]},
                                                      pd.Series(10.0, index=idx)))
    monkeypatch.setattr(mf, "monthly_filings", lambda: ["2026-10-31"])
    monkeypatch.setattr(mf, "catalogue", lambda: {c: {"portfolio_id": f"p{c}", "available_as_of": ["2026-10-31"]} for c in "12"})
    port = amc.parse_file("x.xlsx", _xlsx({"S": _scheme("XYZ Small Cap Fund")}))[0][1]
    monkeypatch.setattr(mf, "portfolio", lambda m, pid: port.copy())
    monkeypatch.setattr(mf, "isin_reference", lambda: pd.DataFrame())
    calls = []
    monkeypatch.setattr(amc, "fetch_month", lambda src, m, wanted: calls.append((src, str(m.date()), wanted)) or
                        {c: port.copy() for c in wanted})
    monkeypatch.setattr(amc, "due_month_ends", lambda n, today=None, grace_days=12:
                        [pd.Timestamp("2026-11-30"), pd.Timestamp("2026-10-31")][:n])
    F.refresh_funds(log=lambda *a: None)
    hold = store.read_table(config.MF_HOLDINGS_FILE)
    have = sorted(set(zip(hold["as_of"], hold["amfi"].astype(str))))
    assert have == [("2026-10-31", "1"), ("2026-10-31", "2"), ("2026-11-30", "1")]
    assert calls == [("sbi", "2026-11-30", {"1": "Small cap"})]           # HDFC has no public source → skipped
    assert "read directly from fund houses" in store.read_log()["funds"]["detail"]


def test_year_digits_are_not_separators():
    nov = amc._month_re(pd.Timestamp("2026-11-30"))
    assert not nov.search("portfolio-november-2020-26.xlsx".replace("2020-", "2020"))   # "november-202026"
    assert not nov.search("november-2020.xlsx")


def test_cash_line_written_in_the_isin_column():
    """Franklin: ISIN first, and 'Call, Cash & Other Assets' sits in the ISIN column with an empty name cell."""
    head = ["ISIN Number", "Name of the Instrument", "Industry", "Quantity", "Market Value (Rs. in Lakhs)", "% to Net Assets"]
    stocks = [[f"INE{i:04d}A0105", f"Company {i} Ltd", "Banks", 100, 9000.0, 9.5] for i in range(10)]
    rows = [["Franklin India Mid Cap Fund"], head, *stocks, ["Total", "", "", "", 90000.0, 95.0, ""],
            ["Call, Cash & Other Assets", "", "", "", 5000.0, 5.0, ""], ["Net Assets", "", "", "", 95000.0, 100.0, ""]]
    df = amc.parse_file("f.xlsx", _xlsx({"FIMICF": rows}))[0][1]
    assert df["pct_nav"].sum() == pytest.approx(100.0)
    cash = df[df["isin"].isna()].iloc[0]
    assert cash["instrument"] == "Call, Cash & Other Assets" and cash["holding_type"] == "cash"
    assert cash["value_cr"] == pytest.approx(50.0)
