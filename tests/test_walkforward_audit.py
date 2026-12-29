import pandas as pd
import pytest

from value_dislocation.validation import WalkForwardConfig
from value_dislocation.walkforward_audit import (
    compare_walk_forward_runs, list_comparison_runs, load_comparison_run,
    make_run_metadata, preserve_legacy_cache, save_cache_metadata, save_run_snapshot,
)
from value_dislocation.walkforward_cache import save_walk_forward_result


def test_comparison_distinguishes_selection_controls_and_returns():
    before = pd.DataFrame([
        {"selection_date": "2026-01-01", "code": "1111", "control_codes": "2222,3333",
         "return_30d": .1, "control_return_30d": .2, "selection_edge_30d": -.1},
        {"selection_date": "2026-01-02", "code": "4444", "control_codes": "5555",
         "return_30d": .1},
    ])
    after = pd.DataFrame([
        {"selection_date": "2026-01-01", "code": "1111", "control_codes": "3333,6666",
         "return_30d": .15, "control_return_30d": .05, "selection_edge_30d": .1},
        {"selection_date": "2026-01-03", "code": "7777", "control_codes": "8888",
         "return_30d": .2},
    ])
    result = compare_walk_forward_runs(before, after, {}, {"app_version": "new"})
    assert result["counts"]["両方"] == 1
    assert result["counts"]["前回のみ"] == result["counts"]["今回のみ"] == 1
    assert result["counts"]["比較銘柄が変わった共通候補"] == 1
    row = result["details"].iloc[0]
    assert row["return_30d 差(pt)"] == pytest.approx(5)
    assert row["control_return_30d 差(pt)"] == pytest.approx(-15)
    assert result["metadata"].iloc[0]["状態"] == "不明"
    assert len(result["summary"]) == 1


def test_snapshots_preserved_and_legacy_metadata_not_invented(tmp_path):
    key = "a" * 64
    events = pd.DataFrame([{"selection_date": "2026-01-01", "code": "1111"}])
    save_walk_forward_result(tmp_path, key, events)
    preserve_legacy_cache(tmp_path, events, key)
    settings = WalkForwardConfig()
    meta = make_run_metadata(config={"screen": {"x": 1}}, settings=settings, horizons=(30,),
                             data_signature="data", app_version="test", cache_key="b"*64,
                             diagnostics=[{"selection_date": "2026-01-01"}])
    save_run_snapshot(tmp_path, events, meta)
    save_cache_metadata(tmp_path, "b"*64, meta)
    runs = list_comparison_runs(tmp_path)
    assert len(runs) == 2
    legacy = next(r for r in runs if r["metadata"].get("legacy_cache_key"))
    loaded, old = load_comparison_run(tmp_path, legacy["id"])
    pd.testing.assert_frame_equal(loaded, events)
    assert "config_hash" not in old and "data_signature" not in old
    assert meta["replay_dates"] == ["2026-01-01"]
    assert all(k in meta for k in ("run_id", "as_of", "data_cutoff_at", "generated_at", "source_snapshot"))


def test_duplicate_keys_are_not_silently_compared():
    rows = pd.DataFrame([{"selection_date": "2026-01-01", "code": "1111"}] * 2)
    with pytest.raises(ValueError):
        compare_walk_forward_runs(rows, rows, {}, {})


def test_comparison_includes_replayed_dates_without_candidates():
    rows = pd.DataFrame([{"selection_date": "2026-01-01", "code": "1111", "return_10d": .1}])
    result = compare_walk_forward_runs(rows, rows, {"replay_dates": ["2026-01-01", "2026-01-02"]},
                                       {"replay_dates": ["2026-01-01"]})
    day = result["dates"].set_index("選定日").loc["2026-01-02"]
    assert bool(day["前回再現実施"]) and not bool(day["今回再現実施"])
