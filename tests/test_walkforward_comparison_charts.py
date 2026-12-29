import pandas as pd
import pytest

from value_dislocation.walkforward_audit import compare_walk_forward_runs
from value_dislocation.walkforward_comparison_charts import build_walk_forward_diff_figures


def test_charts_show_counts_percentages_and_confidence_intervals():
    pytest.importorskip("plotly")
    a = pd.DataFrame([
        {"selection_date": "2026-01-01", "code": "1111", "return_30d": .10,
         "control_return_30d": .03, "selection_edge_30d": .07},
        {"selection_date": "2026-01-02", "code": "2222", "return_30d": .04,
         "control_return_30d": .02, "selection_edge_30d": .02},
    ])
    b = a.iloc[:1].copy()
    result = compare_walk_forward_runs(a, b, {}, {})
    figs = build_walk_forward_diff_figures(result)
    assert list(figs["候補の重なり"].data[0].y) == [1, 1, 0]
    assert list(figs["平均リターン"].data[0].y) == pytest.approx([7])
    edge = figs["選択効果"].data[0]
    assert list(edge.y) == pytest.approx([4.5])
    assert edge.error_y.symmetric is False
    assert edge.error_y.array is not None


def test_charts_do_not_invent_missing_outcomes():
    pytest.importorskip("plotly")
    figs = build_walk_forward_diff_figures({"counts": {}, "summary": pd.DataFrame()})
    assert figs == {}
    figs = build_walk_forward_diff_figures({"summary": pd.DataFrame({"期間": ["30取引日"]})})
    assert list(figs["平均リターン"].data[0].y) == [None]
    assert list(figs["選択効果"].data[0].y) == [None]
