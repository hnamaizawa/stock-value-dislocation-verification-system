"""Local, point-in-time evidence for the candidate list."""
from __future__ import annotations

import pandas as pd

from .decision import build_buy_readiness, build_intuitive_signal, build_trend_transition


def candidate_overview(prices: pd.DataFrame, candidates: pd.DataFrame, as_of) -> dict:
    """Build badges and compact price series from local data only."""
    if prices.empty or candidates.empty or not {"code", "date", "close"}.issubset(prices):
        return {}
    end = pd.Timestamp(as_of).normalize()
    codes = set(candidates["code"].astype(str))
    selected = prices.loc[prices["code"].astype(str).isin(codes), ["code", "date", "close"]].copy()
    selected["date"] = pd.to_datetime(selected["date"], errors="coerce")
    selected["close"] = pd.to_numeric(selected["close"], errors="coerce")
    selected = selected.loc[(selected["date"] <= end) & (selected["close"] > 0)]
    selected = selected.dropna().sort_values(["code", "date"]).drop_duplicates(["code", "date"], keep="last")
    metrics = candidates.assign(code=candidates["code"].astype(str)).drop_duplicates("code").set_index("code")
    results = {}
    for code, group in selected.groupby(selected["code"].astype(str), sort=False):
        if code not in metrics.index:
            continue
        row = metrics.loc[code]
        # Keep enough history for the 200-day average at the earlier comparison date.
        history = group.tail(400)
        transition = build_trend_transition(history, lookback_days=90)
        badge = "対象外（デイトレ）"
        concerns = []
        if str(row.get("selection_strategy", "value_dislocation")) != "active_trading":
            if len(history) < 252:
                badge = "判定保留（履歴不足）"
                concerns.append("252取引日分の価格履歴が必要")
            else:
                benchmark = str(row.get("benchmark_source", "")) in {"official_topix", "topix_etf_proxy"}
                readiness = build_buy_readiness(row.to_dict(), external_quote_available=True,
                                                benchmark_available=benchmark, trend=transition["current"])
                signal = build_intuitive_signal(readiness, transition)
                badge = f"{signal['symbol']} {signal['label']}"
                concerns = [str(item["label"]) for item in readiness["failures"]]
                concerns += [str(item["label"]) + ("（未確認）" if item["status"] == "unknown" else "")
                             for item in readiness["warnings"]]
        screen_warnings = row.get("warning_reasons")
        if isinstance(screen_warnings, str) and screen_warnings.strip():
            concerns.append(screen_warnings)
        current = transition["current"]
        results[code] = {
            "badge": badge, "trend": transition["current_state"],
            "transition": transition["transition_state"],
            "date": history["date"].iloc[-1].date().isoformat(),
            "spark": tuple(float(v) for v in history["close"].tail(60)),
            "warnings": tuple(dict.fromkeys(concerns + list(current.get("warnings", [])[:2]))),
        }
    return results


def sparkline_svg(values) -> str:
    """Return a small SVG using numeric prices only."""
    import math

    try:
        values = [float(v) for v in values if math.isfinite(float(v))]
    except (TypeError, ValueError):
        return ""
    if len(values) < 2:
        return ""
    lo, hi = min(values), max(values)
    span = hi - lo or 1
    points = " ".join(f"{2 + i * 116 / (len(values) - 1):.1f},{26 - (v - lo) * 24 / span:.1f}"
                      for i, v in enumerate(values))
    color = "#16856b" if values[-1] >= values[0] else "#d05b50"
    return (f'<svg viewBox="0 0 120 30" width="120" height="30" role="img" '
            f'aria-label="直近60取引日の株価推移"><polyline points="{points}" fill="none" '
            f'stroke="{color}" stroke-width="1.8" stroke-linejoin="round"/></svg>')


def candidate_sort_key(strategy: str) -> str:
    """Keep the two candidate modes' widget and sort state independent."""
    return "unified_candidates_" + (
        "active_trading" if strategy == "active_trading" else "value_dislocation"
    )


def next_sort_state(current_field, ascending: bool, field: str) -> tuple[str, bool]:
    """A new column starts ascending; repeated clicks reverse its direction."""
    return field, not ascending if current_field == field else True


def sort_clickable_frame(frame: pd.DataFrame, field, ascending: bool) -> pd.DataFrame:
    """Sort only existing columns; keep missing values last in either direction."""
    if frame.empty or not field or field not in frame.columns:
        return frame.reset_index(drop=True)
    series = frame[field]
    numeric = pd.to_numeric(series, errors="coerce")
    present = series.notna()
    if bool(present.any()) and bool(numeric.loc[present].notna().all()):
        values = numeric
    else:
        values = series.astype("string").str.casefold()
    return frame.assign(_sort_value=values).sort_values(
        "_sort_value", ascending=ascending, na_position="last", kind="mergesort"
    ).drop(columns="_sort_value").reset_index(drop=True)
