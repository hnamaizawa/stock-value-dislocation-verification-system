import json

import numpy as np
import pandas as pd

from value_dislocation.validation import (
    _diagnostic_benchmark_indexes, _diagnostic_entry_price,
    _diagnostic_sector_returns, _price_index, walk_forward_selection_diagnostics,
)


def test_diagnostics_use_paired_episodes_and_show_concentrated_controls():
    events = pd.DataFrame([
        {"episode_id": "A", "code": "A", "selection_date": "2025-01-01",
         "return_20d": .1, "control_return_20d": .3,
         "control_details_20d": json.dumps([{"code": "B", "scope": "同業種", "return": .3}]),
         "benchmark_forward_20d": .05, "sector_forward_20d": .2},
        {"episode_id": "A", "code": "A", "selection_date": "2025-01-02",
         "return_20d": .9, "control_return_20d": .9},
        {"episode_id": "C", "code": "C", "selection_date": "2025-01-01",
         "return_20d": .8, "control_return_20d": np.nan},
    ])
    result = walk_forward_selection_diagnostics(events, horizon_days=20)
    summary = result["summary"].set_index("区分")
    assert summary.loc["候補", "平均"] == .1
    assert summary.loc["類似非選択", "中央値"] == .3
    assert summary.loc["候補", "比較件数"] == 1
    assert result["concentration"].iloc[0]["使用回数"] == 1
    assert result["top_controls"].iloc[0]["比較コード"] == "B"
    assert result["top_controls"].iloc[0]["使用回数"] == 1
    assert np.isclose(result["benchmarks"].iloc[0]["差"], .05)
    assert np.isclose(result["benchmarks"].iloc[1]["差"], -.1)


def test_benchmarks_require_exact_entry_and_sector_minimum():
    dates = pd.bdate_range("2025-01-01", periods=4)
    prices = pd.DataFrame([{"code": str(c), "date": day, "close": 100 + i * (c + 1),
                            "topix_close": 1000 + i * 10}
                           for c in range(5) for i, day in enumerate(dates)])
    indexes = _diagnostic_benchmark_indexes(prices)
    assert _diagnostic_entry_price(indexes["official_topix"], dates[0]) == 1000
    assert np.isnan(_diagnostic_entry_price(indexes["official_topix"], pd.Timestamp("2024-12-31")))
    sector = _diagnostic_sector_returns({"S": [str(c) for c in range(5)], "T": ["0"]},
                                        _price_index(prices), dates[0], (2,))
    assert np.isclose(sector[("S", 2)], .06)
    assert ("T", 2) not in sector
