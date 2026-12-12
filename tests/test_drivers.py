"""The 'companies behind the move' dropdowns on the Overview and Sector Rotation cards."""
import numpy as np
import pandas as pd

from dashboard import common as C

MEM = pd.DataFrame({
    "level": ["subsector"] * 7,
    "entity_id": ["banks"] * 6 + ["other"],
    "nse_symbol": ["A", "B", "C", "D", "E", "F", "Z"],
    "company_name": ["Alpha & Co", "Beta", "Gamma", "Delta", "Eps", "Phi", "Zed"],
    "market_cap_category": ["Large", "Mid", "Small", None, "Large", "Micro", "Large"],
    "return_1m": [0.30, -0.10, 0.05, 0.20, np.nan, -0.25, 0.99],
})


def _names(html: str) -> list[str]:
    return [chunk.split("<span>")[0] for chunk in html.split("<div class='dn_'>")[1:]]


def test_gainers_first_and_only_the_groups_own_priced_stocks():
    h = C.drivers(MEM, "subsector", "banks", "1m", "up", n=3)
    assert _names(h) == ["Alpha &amp; Co", "Delta", "Gamma"]      # escaped, other group and unpriced excluded
    assert "3 of 5 stocks rose over 1M" in h and "Biggest gainers" in h
    assert "+6.0 pts" in h                                        # 30% ÷ 5 priced stocks


def test_decliners_first_and_small_group_label():
    h = C.drivers(MEM, "subsector", "banks", "1m", "down", n=5)
    assert _names(h)[:2] == ["Phi", "Beta"]
    assert "All 5, worst first" in h


def test_empty_group():
    assert "No priced companies" in C.drivers(MEM, "sector", "nothing", "1m", "up")
