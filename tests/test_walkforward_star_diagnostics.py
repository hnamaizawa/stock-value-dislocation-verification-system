import json

import pandas as pd

from value_dislocation.decision import build_intuitive_signal
from value_dislocation.validation import walk_forward_star_diagnostics


def test_star_audit_uses_actual_gates_and_episode_start():
    readiness = {
        "decision_level": "consider", "evidence_score": 90,
        "checks": [{"key": "sales", "label": "売上", "status": "pass"}],
    }
    transition = {"current_score": 3, "current": {}}
    signal = build_intuitive_signal(readiness, transition)
    assert signal["legacy_star"] and not signal["reversal_star"]
    audit = json.dumps(signal["star_diagnostics"])
    events = pd.DataFrame([
        {"episode_id": "a", "selection_date": "2025-01-01", "star_diagnostics": audit},
        {"episode_id": "a", "selection_date": "2025-01-02", "star_diagnostics": audit},
        {"episode_id": "b", "selection_date": "2025-01-01", "star_diagnostics": None},
    ])
    result = walk_forward_star_diagnostics(events)
    assert result["funnel"]["通過エピソード数"].tolist() == [1, 1, 1, 0]
    assert result["unknown"] == 1
    assert "20日平均が上向きと確認できない" in set(result["reasons"]["未達理由"])


def test_quality_failures_are_reported_without_changing_badge():
    readiness = {
        "decision_level": "stop", "evidence_score": 60,
        "checks": [{"key": "sales", "label": "売上", "status": "warn"},
                   {"key": "equity", "label": "財務余力", "status": "fail"}],
    }
    signal = build_intuitive_signal(readiness, {"current_score": 1})
    assert not signal["legacy_star"] and not signal["reversal_star"]
    result = walk_forward_star_diagnostics(pd.DataFrame([
        {"star_diagnostics": json.dumps(signal["star_diagnostics"])},
    ]))
    assert result["funnel"]["通過エピソード数"].tolist() == [1, 0, 0, 0]
    assert "財務余力" in set(result["reasons"]["未達理由"])


def test_old_results_do_not_invent_star_rejection_reasons():
    result = walk_forward_star_diagnostics(pd.DataFrame([{"code": "1234"}]))
    assert result["unknown"] == 1
    assert result["reasons"].empty
