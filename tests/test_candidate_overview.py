import pandas as pd

from value_dislocation.candidate_overview import (
    candidate_overview, candidate_sort_key, next_sort_state, sparkline_svg,
)


def test_modes_keep_independent_sort_state_and_toggle():
    assert candidate_sort_key("active_trading") != candidate_sort_key("value_dislocation")
    field, ascending = next_sort_state(None, True, "コード")
    assert (field, ascending) == ("コード", True)
    assert next_sort_state(field, ascending, "コード") == ("コード", False)
    assert next_sort_state(field, False, "企業名") == ("企業名", True)


def test_overview_uses_only_local_prices_as_of_analysis_date():
    dates = pd.bdate_range("2024-01-01", periods=310)
    prices = pd.DataFrame({"code": "12340", "date": dates, "close": range(100, 410)})
    candidates = pd.DataFrame([{"code": "12340", "selection_strategy": "value_dislocation",
                                "warning_reasons": "配当確認"}])
    result = candidate_overview(prices, candidates, dates[299])["12340"]
    assert result["date"] == dates[299].date().isoformat()
    assert len(result["spark"]) == 60 and result["spark"][-1] == 399
    assert "配当確認" in result["warnings"]
    assert result["badge"] and result["trend"]
    assert "<svg " in sparkline_svg(result["spark"])


def test_missing_prices_and_daytrade_do_not_fabricate_value_badge():
    candidates = pd.DataFrame([{"code": "A", "selection_strategy": "active_trading"}])
    assert candidate_overview(pd.DataFrame(), candidates, "2026-01-01") == {}
    prices = pd.DataFrame({"code": ["A", "A"], "date": ["2025-01-01", "2025-01-02"],
                           "close": [100, 101]})
    assert candidate_overview(prices, candidates, "2025-01-02")["A"]["badge"] == "対象外（デイトレ）"
    assert sparkline_svg([1]) == ""
