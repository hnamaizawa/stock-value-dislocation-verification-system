from datetime import date, datetime
import logging

import pandas as pd
import pytest

from value_dislocation.history_dates import history_date_bounds
from value_dislocation.candidate_overview import next_sort_state, sort_clickable_frame
from value_dislocation.data.market_context import _MissingFundamentalsFilter


def test_history_period_handles_partial_and_complete_streamlit_selections():
    assert history_date_bounds(()) == (None, None)
    assert history_date_bounds((date(2026, 1, 1),)) == (None, None)
    expected = (date(2026, 1, 1), date(2026, 1, 31))
    assert history_date_bounds(expected) == expected
    assert history_date_bounds(datetime(2026, 1, 1), pd.Timestamp("2026-01-31")) == expected
    assert history_date_bounds(tuple(reversed(expected))) == expected
    assert history_date_bounds(None, None) == (None, None)
    with pytest.raises(ValueError):
        history_date_bounds(expected, date(2026, 2, 1))


def test_sort_repeated_clicks_reverse_values_and_keep_missing_last():
    frame = pd.DataFrame({"score": ["10", None, "2"], "name": ["B", "A", "C"]})
    field, asc = next_sort_state(None, True, "score")
    assert sort_clickable_frame(frame, field, asc)["name"].tolist() == ["C", "B", "A"]
    field, asc = next_sort_state(field, asc, "score")
    assert sort_clickable_frame(frame, field, asc)["name"].tolist() == ["B", "C", "A"]
    field, asc = next_sort_state(field, asc, "name")
    assert asc and sort_clickable_frame(frame, field, asc)["name"].tolist() == ["A", "B", "C"]
    assert sort_clickable_frame(frame, "missing", True).equals(frame)


def test_only_expected_yahoo_missing_fundamentals_log_is_filtered():
    filt = _MissingFundamentalsFilter()

    def record(message):
        return logging.LogRecord("yfinance", logging.ERROR, "", 0, message, (), None)

    assert not filt.filter(record('HTTP Error 404: No fundamentals data found for symbol: 2620.T'))
    assert filt.filter(record("HTTP Error 429: Too Many Requests"))
    assert filt.filter(record("HTTP Error 404: other error"))
