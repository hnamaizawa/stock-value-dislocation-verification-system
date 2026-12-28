from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from .data.security_master_history import SecurityMasterSnapshot, select_security_master_as_of
from .decision.buy_readiness import build_buy_readiness, build_intuitive_signal
from .decision.trend import build_trend_transition
from .history import STAR_OUTCOME_HORIZONS
from .strategy.attribution import add_external_shock_attribution
from .strategy.criteria import apply_quantitative_criteria, prepare_quantitative_universe
from .walkforward_cache import load_feature_cache, save_feature_cache


@dataclass(frozen=True)
class WalkForwardConfig:
    max_snapshots: int = 8
    spacing_trading_days: int = 20
    controls_per_event: int = 5
    # Production features use up to 252 observations for 52-week drawdown.
    # A replay date with less history would silently use a different definition.
    minimum_history_trading_days: int = 252
    entry_delay_trading_days: tuple[int, ...] = (3, 5)


def supported_walk_forward_horizons(
    prices: pd.DataFrame,
    horizons: Iterable[int],
    *,
    minimum_history_trading_days: int = 252,
    entry_delay_trading_days: Iterable[int] = (3, 5),
) -> tuple[int, ...]:
    """Keep requested horizons whose future outcomes can fit the stored price history.

    A replay date needs ``minimum_history_trading_days`` observations before it and
    the requested horizon plus the longest delayed-entry window after it. Capping
    to supported horizons lets shorter local datasets still produce valid shorter-
    horizon results instead of returning no replay dates because of a 180-day request.
    """
    if prices.empty or "date" not in prices.columns:
        return ()
    dates = pd.to_datetime(prices["date"], errors="coerce").dropna().dt.normalize().unique()
    maximum_delay = max((int(value) for value in entry_delay_trading_days), default=0)
    maximum_supported_horizon = len(dates) - int(minimum_history_trading_days) - maximum_delay
    return tuple(sorted({int(value) for value in horizons if int(value) <= maximum_supported_horizon}))


def walk_forward_readiness(
    prices: pd.DataFrame,
    *,
    requested_horizons: Iterable[int],
    max_snapshots: int = 8,
    spacing_trading_days: int = 20,
    minimum_history_trading_days: int = 252,
    entry_delay_trading_days: Iterable[int] = (3, 5),
) -> dict[str, int | tuple[int, ...]]:
    """Summarize local history support before starting a Walk-Forward run."""
    dates = pd.Series(dtype="datetime64[ns]")
    if not prices.empty and "date" in prices.columns:
        dates = pd.Series(
            pd.to_datetime(prices["date"], errors="coerce").dropna().dt.normalize().unique()
        ).sort_values().reset_index(drop=True)
    available = int(len(dates))
    requested = tuple(sorted({int(value) for value in requested_horizons}))
    delay = max((int(value) for value in entry_delay_trading_days), default=0)
    history = int(minimum_history_trading_days)
    usable = supported_walk_forward_horizons(
        prices,
        requested,
        minimum_history_trading_days=history,
        entry_delay_trading_days=(delay,),
    )
    maximum_horizon = max(available - history - delay, 0)
    future = max(usable, default=min(requested, default=0)) + delay
    minimum_one = history + future + 1
    snapshots = max(int(max_snapshots), 1)
    spacing = max(int(spacing_trading_days), 1)
    minimum_mode = minimum_one + (snapshots - 1) * spacing
    usable_dates = _walk_forward_dates(
        prices,
        max_snapshots=snapshots,
        spacing_trading_days=spacing,
        minimum_history_trading_days=history,
        required_future_sessions=max(future, 1),
    )
    return {
        "available_trading_days": available,
        "required_history_trading_days": history,
        "maximum_supported_horizon": maximum_horizon,
        "supported_horizons": usable,
        "requested_horizons": requested,
        "usable_replay_dates": len(usable_dates),
        "requested_snapshots": snapshots,
        "minimum_sessions_for_one_replay_date": minimum_one,
        "minimum_sessions_for_selected_mode": minimum_mode,
        "additional_sessions_for_selected_mode": max(minimum_mode - available, 0),
    }


def _numeric(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame.columns:
        return pd.Series(np.nan, index=frame.index, dtype=float)
    values = pd.to_numeric(frame[column], errors="coerce")
    return values if isinstance(values, pd.Series) else pd.Series(values, index=frame.index, dtype=float)


def _selected_benchmark_return(frame: pd.DataFrame) -> pd.Series:
    index = frame.index
    source = frame.get("benchmark_source", pd.Series("none", index=index)).astype(str)
    official = _numeric(frame, "topix_return_6m")
    proxy = _numeric(frame, "topix_proxy_return_6m")
    values = pd.Series(np.nan, index=index, dtype=float)
    values.loc[source.eq("official_topix")] = official.loc[source.eq("official_topix")]
    values.loc[source.eq("topix_etf_proxy")] = proxy.loc[source.eq("topix_etf_proxy")]
    return values


def _market_regime(benchmark_return_6m: object) -> str:
    """Label the replay-date market environment using only its trailing TOPIX return."""
    value = pd.to_numeric(pd.Series([benchmark_return_6m]), errors="coerce").iloc[0]
    if pd.isna(value):
        return "比較データなし"
    if value <= -0.05:
        return "市場下落（6か月 -5%以下）"
    if value >= 0.05:
        return "市場上昇（6か月 +5%以上）"
    return "市場横ばい（6か月 -5%超〜+5%未満）"


def with_attribution(frame: pd.DataFrame, method: str = "v2_sector_absolute") -> pd.DataFrame:
    out = frame.copy()
    out["benchmark_return_6m"] = _selected_benchmark_return(out)
    return add_external_shock_attribution(out, method=method)


def _walk_forward_dates(
    prices: pd.DataFrame,
    *,
    max_snapshots: int,
    spacing_trading_days: int,
    minimum_history_trading_days: int,
    required_future_sessions: int = 10,
) -> list[pd.Timestamp]:
    if prices.empty or "date" not in prices.columns:
        return []
    dates = pd.Series(pd.to_datetime(prices["date"], errors="coerce").dropna().dt.normalize().unique()).sort_values().tolist()
    future_sessions = max(int(required_future_sessions), 1)
    if len(dates) < minimum_history_trading_days + future_sessions:
        return []
    latest_usable_index = len(dates) - future_sessions - 1
    candidates: list[pd.Timestamp] = []
    i = latest_usable_index
    while i >= minimum_history_trading_days - 1 and len(candidates) < max_snapshots:
        candidates.append(pd.Timestamp(dates[i]))
        i -= max(int(spacing_trading_days), 1)
    return sorted(candidates)


def walk_forward_history_diagnostics(
    prices: pd.DataFrame,
    *,
    settings: WalkForwardConfig,
    horizons: Iterable[int],
) -> dict[str, int | str]:
    """Describe replay dates omitted because full production feature history is absent."""
    if prices.empty or "date" not in prices.columns:
        return {
            "available_trading_days": 0,
            "required_history_trading_days": int(settings.minimum_history_trading_days),
            "excluded_replay_dates": int(settings.max_snapshots),
            "excluded_for_insufficient_history": int(settings.max_snapshots),
            "excluded_for_insufficient_future": 0,
            "excluded_security_date_pairs": 0,
        }
    dates = pd.Series(pd.to_datetime(prices["date"], errors="coerce").dropna().dt.normalize().unique()).sort_values().tolist()
    future_sessions = max((int(value) for value in horizons), default=10) + max(
        (int(value) for value in settings.entry_delay_trading_days), default=0
    )
    latest_index = len(dates) - future_sessions - 1
    insufficient_history = 0
    insufficient_future = 0
    scheduled_indices = [latest_index - i * max(int(settings.spacing_trading_days), 1) for i in range(max(int(settings.max_snapshots), 0))]
    for index in scheduled_indices:
        if index < 0:
            insufficient_future += 1
        elif index + 1 < int(settings.minimum_history_trading_days):
            insufficient_history += 1
    replay_dates = _walk_forward_dates(
        prices,
        max_snapshots=settings.max_snapshots,
        spacing_trading_days=settings.spacing_trading_days,
        minimum_history_trading_days=settings.minimum_history_trading_days,
        required_future_sessions=future_sessions,
    )
    security_date_pairs = 0
    if replay_dates and {"code", "date"}.issubset(prices.columns):
        p = prices[["code", "date"]].copy()
        p["date"] = pd.to_datetime(p["date"], errors="coerce").dt.tz_localize(None).dt.normalize()
        p = p.dropna(subset=["date"])
        for replay_date in replay_dates:
            counts = p.loc[p["date"] <= replay_date].groupby("code", sort=False).size()
            security_date_pairs += int(counts.lt(settings.minimum_history_trading_days).sum())
    return {
        "available_trading_days": len(dates),
        "required_history_trading_days": int(settings.minimum_history_trading_days),
        "required_future_trading_days": int(future_sessions),
        "scheduled_replay_dates": len(scheduled_indices),
        "usable_replay_dates": len(replay_dates),
        "excluded_replay_dates": insufficient_history + insufficient_future,
        "excluded_for_insufficient_history": insufficient_history,
        "excluded_for_insufficient_future": insufficient_future,
        "excluded_security_date_pairs": security_date_pairs,
    }


def _price_groups(prices: pd.DataFrame) -> dict[str, pd.DataFrame]:
    p = prices.copy()
    p["code"] = p["code"].astype(str)
    p["date"] = pd.to_datetime(p["date"], errors="coerce").dt.tz_localize(None)
    p["close"] = pd.to_numeric(p["close"], errors="coerce")
    p = p.dropna(subset=["date", "close"]).sort_values(["code", "date"])
    return {code: g.reset_index(drop=True) for code, g in p.groupby("code", sort=False)}


def _price_index(prices: pd.DataFrame) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """Build one immutable binary-search index for every security."""
    groups = _price_groups(prices)
    return {
        code: (
            group["date"].to_numpy(dtype="datetime64[ns]"),
            group["close"].to_numpy(dtype=float),
        )
        for code, group in groups.items()
    }


def _forward_return_indexed(
    index: dict[str, tuple[np.ndarray, np.ndarray]],
    code: str,
    anchor: pd.Timestamp,
    entry_price: float,
    horizon_days: int,
) -> tuple[float | None, int | None]:
    values = index.get(str(code))
    if values is None or not np.isfinite(entry_price) or entry_price <= 0:
        return None, None
    dates, closes = values
    anchor_day = np.datetime64(pd.Timestamp(anchor).tz_localize(None).normalize(), "ns")
    position = int(np.searchsorted(dates, anchor_day, side="right")) + int(horizon_days) - 1
    if position < 0 or position >= len(dates):
        return None, None
    price = float(closes[position])
    actual_days = int(
        (pd.Timestamp(dates[position]).normalize() - pd.Timestamp(anchor).normalize()).days
    )
    return price / float(entry_price) - 1.0, actual_days


def _diagnostic_benchmark_indexes(prices: pd.DataFrame) -> dict:
    """Build dated benchmark series from the same stored prices used for replay."""
    result = {}
    if "date" not in prices:
        return result
    for source, column in (("official_topix", "topix_close"), ("topix_etf_proxy", "topix_proxy_close")):
        if column not in prices:
            continue
        frame = prices[["date", column]].copy()
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.tz_localize(None).dt.normalize()
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
        frame = frame.dropna().loc[lambda x: x[column] > 0].drop_duplicates("date").sort_values("date")
        if not frame.empty:
            result[source] = (frame["date"].to_numpy(dtype="datetime64[ns]"), frame[column].to_numpy(dtype=float))
    return result


def _diagnostic_entry_price(values, anchor) -> float:
    if values is None:
        return float("nan")
    dates, closes = values
    day = np.datetime64(pd.Timestamp(anchor).tz_localize(None).normalize(), "ns")
    pos = int(np.searchsorted(dates, day, side="right")) - 1
    # Do not carry a stale quote across a missing selection session.
    return float(closes[pos]) if pos >= 0 and dates[pos] == day else float("nan")


def _diagnostic_sector_returns(sector_codes, price_index, as_of, horizons) -> dict:
    """Equal-weight median of observable sector members; require five outcomes."""
    result = {}
    for sector, codes in sector_codes.items():
        for horizon in horizons:
            values = []
            for code in codes:
                entry = _diagnostic_entry_price(price_index.get(code), as_of)
                value, _ = _forward_return_indexed(price_index, code, as_of, entry, int(horizon))
                if value is not None and np.isfinite(value):
                    values.append(value)
            if len(values) >= 5:
                result[(sector, horizon)] = float(np.median(values))
    return result


def _delayed_entry_indexed(
    index: dict[str, tuple[np.ndarray, np.ndarray]],
    code: str,
    anchor: pd.Timestamp,
    delay_days: int,
) -> tuple[pd.Timestamp | None, float | None]:
    """Return the close on the Nth session after selection (zero means selection close)."""
    values = index.get(str(code))
    if values is None:
        return None, None
    dates, closes = values
    anchor_day = np.datetime64(pd.Timestamp(anchor).tz_localize(None).normalize(), "ns")
    if int(delay_days) <= 0:
        position = int(np.searchsorted(dates, anchor_day, side="right")) - 1
    else:
        position = int(np.searchsorted(dates, anchor_day, side="right")) + int(delay_days) - 1
    if position < 0 or position >= len(dates):
        return None, None
    price = float(closes[position])
    if not np.isfinite(price) or price <= 0:
        return None, None
    return pd.Timestamp(dates[position]).normalize(), price


def _point_in_time_signal(row: pd.Series, prices: pd.DataFrame) -> tuple[dict, dict, dict]:
    """Replay the production badge functions using only prices known at the replay date."""
    transition = build_trend_transition(prices, lookback_days=90)
    benchmark_source = str(row.get("benchmark_source", "") or "")
    relative_value = pd.to_numeric(pd.Series([row.get("relative_return_6m")]), errors="coerce").iloc[0]
    benchmark_available = (
        benchmark_source in {"official_topix", "topix_etf_proxy"}
        if benchmark_source else bool(pd.notna(relative_value))
    )
    readiness = build_buy_readiness(
        row.to_dict(),
        external_quote_available=True,
        benchmark_available=benchmark_available,
        trend=transition.get("current", {}),
    )
    return readiness, build_intuitive_signal(readiness, transition), transition


def _forward_return(
    groups: dict[str, pd.DataFrame],
    code: str,
    anchor: pd.Timestamp,
    entry_price: float,
    horizon_days: int,
) -> tuple[float | None, int | None]:
    g = groups.get(str(code))
    if g is None or g.empty or not np.isfinite(entry_price) or entry_price <= 0:
        return None, None
    anchor_day = pd.Timestamp(anchor).tz_localize(None).normalize()
    # Horizons are trading sessions, not calendar days.  Use strictly later
    # observations so "10d" means the tenth available session after selection.
    future = g.loc[g["date"].dt.normalize() > anchor_day]
    position = int(horizon_days) - 1
    if position < 0 or len(future) <= position:
        return None, None
    row = future.iloc[position]
    price = float(row["close"])
    actual_days = int((pd.Timestamp(row["date"]).normalize() - pd.Timestamp(anchor).normalize()).days)
    return price / float(entry_price) - 1.0, actual_days


def _control_distance(pool: pd.DataFrame, target: pd.Series) -> pd.Series:
    # Match on the dimensions that materially affect expected return while keeping
    # the control independent of the final selection decision itself.
    metrics = ["market_cap", "drawdown_52w", "volatility_60d", "per_vs_sector", "pbr_vs_sector"]
    distances = pd.Series(0.0, index=pool.index, dtype=float)
    observed = pd.Series(0, index=pool.index, dtype=int)
    for column in metrics:
        target_value = pd.to_numeric(pd.Series([target.get(column)]), errors="coerce").iloc[0]
        values = _numeric(pool, column)
        if pd.isna(target_value):
            continue
        finite = values.dropna()
        if finite.empty:
            continue
        if column == "market_cap":
            values = np.log1p(values.clip(lower=0))
            target_value = float(np.log1p(max(float(target_value), 0.0)))
            finite = values.dropna()
        q1, q3 = finite.quantile([0.25, 0.75]).tolist() if len(finite) >= 4 else (finite.min(), finite.max())
        scale = float(q3 - q1)
        if not np.isfinite(scale) or scale <= 0:
            scale = float(finite.std())
        if not np.isfinite(scale) or scale <= 0:
            continue
        valid = values.notna()
        distances.loc[valid] += (values.loc[valid] - float(target_value)).abs() / scale
        observed.loc[valid] += 1
    return (distances / observed.replace(0, np.nan)).where(observed >= 2)


def matched_controls(universe: pd.DataFrame, target: pd.Series, *, count: int = 5) -> pd.DataFrame:
    """Choose non-selected controls with deterministic sector-first backfilling."""
    if universe.empty:
        return pd.DataFrame()
    requested = max(int(count), 1)
    target_code = str(target.get("code", ""))
    pool = universe.loc[universe.get("code", pd.Series("", index=universe.index)).astype(str).ne(target_code)].copy()
    if "selected_for_review" in pool.columns:
        pool = pool.loc[~pool["selected_for_review"].fillna(False).astype(bool)].copy()
    if pool.empty:
        return pool

    pool["match_distance"] = _control_distance(pool, target)
    pool = pool.dropna(subset=["match_distance"]).copy()
    if pool.empty:
        return pool

    sector = str(target.get("sector", ""))
    market = str(target.get("market", ""))
    same_sector = pool.loc[pool.get("sector", pd.Series("", index=pool.index)).astype(str).eq(sector)]
    same_market = pool.loc[
        pool.get("market", pd.Series("", index=pool.index)).astype(str).eq(market)
        & ~pool.index.isin(same_sector.index)
    ]
    remainder = pool.loc[~pool.index.isin(same_sector.index.union(same_market.index))]

    ranked_parts = [
        part.sort_values(["match_distance", "code"], kind="stable")
        for part in (same_sector, same_market, remainder)
        if not part.empty
    ]
    if not ranked_parts:
        return pool.head(0)
    return pd.concat(ranked_parts).head(requested).copy()


def _point_in_time_inputs(
    companies: pd.DataFrame,
    prices: pd.DataFrame,
    financials: pd.DataFrame,
    as_of: pd.Timestamp,
    historical_masters: list[SecurityMasterSnapshot] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, int | float | str | bool]]:
    """Build an auditable as-of cohort before feature preparation.

    Prefer a dated historical company master observed on or before ``as_of``.
    If none exists, retain the current-master fallback and disclose it.
    """
    cutoff = pd.Timestamp(as_of).tz_localize(None).normalize()
    p = prices.copy()
    p["code"] = p["code"].astype(str)
    p["date"] = pd.to_datetime(p["date"], errors="coerce").dt.tz_localize(None)
    p = p.loc[p["date"].notna() & (p["date"].dt.normalize() <= cutoff)].copy()

    f = financials.copy()
    f["code"] = f["code"].astype(str)
    f["disclosure_date"] = pd.to_datetime(f["disclosure_date"], errors="coerce").dt.tz_localize(None)
    f = f.loc[f["disclosure_date"].notna() & (f["disclosure_date"].dt.normalize() <= cutoff)].copy()

    selected_master = select_security_master_as_of(historical_masters or [], cutoff)
    c = (selected_master.companies if selected_master is not None else companies).copy()
    c["code"] = c["code"].astype(str)
    price_codes = set(p["code"])
    financial_codes = set(f["code"])
    observable_codes = price_codes & financial_codes
    master_codes = set(c["code"])
    missing_master = observable_codes - master_codes
    eligible_codes = observable_codes & master_codes
    c = c.loc[c["code"].isin(eligible_codes)].copy()

    master_snapshot_date = (
        selected_master.as_of.date().isoformat() if selected_master is not None else ""
    )
    master_age_days = (
        int((cutoff - selected_master.as_of).days) if selected_master is not None else -1
    )
    historical_available = selected_master is not None
    audit: dict[str, int | float | str | bool] = {
        "universe_source": (
            "historical_master_with_point_in_time_price_and_financial_eligibility"
            if historical_available
            else "current_master_fallback_with_point_in_time_price_and_financial_eligibility"
        ),
        "historical_master_available": historical_available,
        "master_snapshot_date": master_snapshot_date,
        "master_snapshot_age_days": master_age_days,
        "observable_code_count": len(observable_codes),
        "eligible_master_code_count": len(eligible_codes),
        "missing_master_code_count": len(missing_master),
        "master_coverage_ratio": (
            len(eligible_codes) / len(observable_codes) if observable_codes else 1.0
        ),
        "survivorship_bias_warning": (
            ""
            if historical_available and not missing_master
            else (
                "The selected historical master does not cover every observable security."
                if historical_available
                else "No historical master exists on or before this replay date; current-master fallback is used."
            )
        ),
    }
    return c, p, f, audit

def walk_forward_validation(
    companies: pd.DataFrame,
    prices: pd.DataFrame,
    financials: pd.DataFrame,
    config: dict,
    *,
    settings: WalkForwardConfig | None = None,
    horizons: Iterable[int] = STAR_OUTCOME_HORIZONS,
    cache_dir: Path | None = None,
    data_signature: str = "",
    progress: Callable[[dict], None] | None = None,
    historical_masters: list[SecurityMasterSnapshot] | None = None,
    diagnostics: list[dict] | None = None,
) -> pd.DataFrame:
    """Replay today's quantitative rule at historical as-of dates without look-ahead.

    Selection uses only rows whose price/disclosure date is on or before each replay
    date.  Future prices are joined *after* selection solely for outcome evaluation.
    The routine deliberately does not reconstruct historical external-event reviews or
    news. It does replay the same readiness and ◎☆ badge functions used by the app from
    the point-in-time quantitative rows and local price history.
    """
    settings = settings or WalkForwardConfig()
    horizons = tuple(int(value) for value in horizons)
    dates = _walk_forward_dates(
        prices,
        max_snapshots=settings.max_snapshots,
        spacing_trading_days=settings.spacing_trading_days,
        minimum_history_trading_days=settings.minimum_history_trading_days,
        required_future_sessions=max(horizons, default=10) + max(settings.entry_delay_trading_days, default=0),
    )
    if not dates:
        return pd.DataFrame()
    price_index = _price_index(prices)
    benchmark_indexes = _diagnostic_benchmark_indexes(prices)
    events: list[dict] = []
    total_dates = len(dates)
    last_episode_by_code: dict[str, tuple[int, str, str, int]] = {}
    for snapshot_number, as_of in enumerate(dates, start=1):
        if progress is not None:
            progress({
                "stage": "features",
                "snapshot": snapshot_number,
                "total_snapshots": total_dates,
                "as_of": pd.Timestamp(as_of),
                "message": "過去時点の特徴量を準備しています",
            })
        point_companies, point_prices, point_financials, cohort_audit = _point_in_time_inputs(
            companies, prices, financials, as_of, historical_masters
        )
        price_counts = point_prices.groupby("code", sort=False)["date"].nunique()
        eligible_codes = set(price_counts.loc[price_counts >= settings.minimum_history_trading_days].index.astype(str))
        short_history_codes = set(point_companies["code"].astype(str)) - eligible_codes
        point_companies = point_companies.loc[point_companies["code"].astype(str).isin(eligible_codes)].copy()
        point_prices = point_prices.loc[point_prices["code"].astype(str).isin(eligible_codes)].copy()
        point_financials = point_financials.loc[point_financials["code"].astype(str).isin(eligible_codes)].copy()
        cohort_audit["excluded_short_price_history_security_count"] = len(short_history_codes)
        feature_signature = f"{data_signature}:minimum_history={settings.minimum_history_trading_days}"
        prepared = None
        if cache_dir is not None and data_signature:
            prepared = load_feature_cache(cache_dir, feature_signature, as_of)
        if prepared is None:
            prepared = prepare_quantitative_universe(
                point_companies, point_prices, point_financials, as_of
            )
            if cache_dir is not None and data_signature:
                save_feature_cache(cache_dir, feature_signature, as_of, prepared)
        elif progress is not None:
            progress({
                "stage": "feature_cache",
                "snapshot": snapshot_number,
                "total_snapshots": total_dates,
                "as_of": pd.Timestamp(as_of),
                "message": "保存済みの過去特徴量を再利用しています",
            })
        evaluated = apply_quantitative_criteria(prepared, config)
        evaluated = with_attribution(
            evaluated,
            str(config.get("screen", {}).get("external_shock_attribution_method", "v2_sector_absolute")),
        )
        selected_mask = evaluated.get(
            "selected_for_review", pd.Series(False, index=evaluated.index, dtype=bool)
        ).fillna(False).astype(bool)
        selected = evaluated.loc[selected_mask].copy()
        if diagnostics is not None:
            fail_reason_counts: Counter[str] = Counter()
            fail_reasons = evaluated.get(
                "fail_reasons", pd.Series("", index=evaluated.index, dtype=str)
            ).fillna("").astype(str)
            for reason_list in fail_reasons:
                fail_reason_counts.update(
                    reason.strip() for reason in reason_list.split(" / ") if reason.strip()
                )
            diagnostics.append({
                "selection_date": pd.Timestamp(as_of).date().isoformat(),
                "evaluated_rows": int(len(evaluated)),
                "selected_rows": int(len(selected)),
                "excluded_short_price_history_security_count": len(short_history_codes),
                "fail_reason_counts": dict(fail_reason_counts),
            })
        point_price_groups = _price_groups(point_prices)
        sector_codes = {
            str(sector): list(group["code"].astype(str))
            for sector, group in point_companies.groupby("sector", dropna=True)
        } if "sector" in point_companies else {}
        sector_returns = _diagnostic_sector_returns(sector_codes, price_index, as_of, horizons)
        for _, row in selected.sort_values("code", kind="stable").iterrows():
            code = str(row.get("code", ""))
            prior_episode = last_episode_by_code.get(code)
            if prior_episode is not None and prior_episode[0] == snapshot_number - 1:
                episode_id, episode_start, occurrence = prior_episode[1], prior_episode[2], prior_episode[3] + 1
            else:
                episode_start = pd.Timestamp(as_of).date().isoformat()
                episode_id = f"{code}:{episode_start}"
                occurrence = 1
            last_episode_by_code[code] = (snapshot_number, episode_id, episode_start, occurrence)
            entry = float(pd.to_numeric(pd.Series([row.get("close")]), errors="coerce").iloc[0])
            controls = matched_controls(evaluated, row, count=settings.controls_per_event)
            readiness, intuitive, transition = _point_in_time_signal(
                row, point_price_groups.get(str(row.get("code", "")), pd.DataFrame())
            )
            trend = transition.get("current", {})
            event = {
                "selection_date": pd.Timestamp(as_of).date().isoformat(),
                "code": code,
                "episode_id": episode_id,
                "episode_start_date": episode_start,
                "episode_occurrence": occurrence,
                "name": row.get("name", ""),
                "sector": row.get("sector", ""),
                "entry_price": entry,
                "quantitative_score": row.get("quantitative_score"),
                "external_shock_attribution": row.get("external_shock_attribution"),
                "benchmark_return_6m": row.get("benchmark_return_6m"),
                "market_regime": _market_regime(row.get("benchmark_return_6m")),
                "external_shock_attribution_score": row.get("external_shock_attribution_score"),
                "external_shock_attribution_method": row.get("external_shock_attribution_method", "v2_sector_absolute"),
                "company_specific_component_6m": row.get("company_specific_component_6m"),
                "control_codes": ",".join(controls.get("code", pd.Series(dtype=str)).astype(str).tolist()),
                "control_count": len(controls),
                "intuitive_symbol": intuitive.get("symbol", ""),
                "evidence_score": readiness.get("evidence_score"),
                "legacy_star_eligible": bool(intuitive.get("legacy_star", False)),
                "reversal_star_eligible": bool(intuitive.get("reversal_star", False)),
                "star_rule_version": intuitive.get("star_rule_version", ""),
                "star_diagnostics": json.dumps(intuitive.get("star_diagnostics", {}), ensure_ascii=False),
                "trend_score": trend.get("trend_score"),
                **cohort_audit,
            }
            for horizon in horizons:
                selected_return, actual_days = _forward_return_indexed(price_index, event["code"], as_of, entry, int(horizon))
                event[f"return_{horizon}d"] = selected_return
                event[f"actual_days_{horizon}d"] = actual_days
                control_returns: list[float] = []
                control_details = []
                for _, control in controls.iterrows():
                    c_entry = pd.to_numeric(pd.Series([control.get("close")]), errors="coerce").iloc[0]
                    if pd.isna(c_entry):
                        continue
                    c_return, _ = _forward_return_indexed(price_index, str(control.get("code", "")), as_of, float(c_entry), int(horizon))
                    if c_return is not None:
                        control_returns.append(float(c_return))
                    match_scope = (
                        "同業種" if str(control.get("sector", "")) == str(row.get("sector", ""))
                        else "同じ市場" if str(control.get("market", "")) == str(row.get("market", ""))
                        else "その他"
                    )
                    control_details.append({
                        "code": str(control.get("code", "")),
                        "scope": match_scope,
                        "return": c_return,
                    })
                c_mean = float(np.mean(control_returns)) if control_returns else None
                event[f"control_return_{horizon}d"] = c_mean
                event[f"selection_edge_{horizon}d"] = (
                    float(selected_return) - c_mean if selected_return is not None and c_mean is not None else None
                )
                event[f"control_completed_{horizon}d"] = len(control_returns)
                event[f"control_details_{horizon}d"] = json.dumps(control_details, ensure_ascii=False)
                source = str(row.get("benchmark_source", ""))
                benchmark_index = benchmark_indexes.get(source)
                benchmark_return, _ = _forward_return_indexed(
                    {"benchmark": benchmark_index} if benchmark_index is not None else {},
                    "benchmark", as_of,
                    _diagnostic_entry_price(benchmark_index, as_of), int(horizon),
                )
                event[f"benchmark_forward_{horizon}d"] = benchmark_return
                event[f"benchmark_forward_source_{horizon}d"] = source if benchmark_return is not None else ""
                event[f"sector_forward_{horizon}d"] = sector_returns.get((str(row.get("sector", "")), horizon))
                for delay in settings.entry_delay_trading_days:
                    delayed_date, delayed_price = _delayed_entry_indexed(
                        price_index, event["code"], as_of, int(delay)
                    )
                    delayed_return = None
                    if delayed_date is not None and delayed_price is not None:
                        delayed_return, _ = _forward_return_indexed(
                            price_index, event["code"], delayed_date, delayed_price, int(horizon)
                        )
                    event[f"return_{horizon}d_entry_delay_{int(delay)}d"] = delayed_return
            events.append(event)
        if progress is not None:
            progress({
                "stage": "completed",
                "snapshot": snapshot_number,
                "total_snapshots": total_dates,
                "as_of": pd.Timestamp(as_of),
                "selected_count": len(selected),
                "message": "再現時点の評価が完了しました",
            })
    return pd.DataFrame(events)


def _episode_first_occurrences(events: pd.DataFrame) -> pd.DataFrame:
    if events.empty:
        return events.copy()
    frame = events.copy()
    if "episode_id" not in frame.columns:
        frame["episode_id"] = [f"row:{index}" for index in frame.index]
    sort_columns = [column for column in ("selection_date", "code") if column in frame.columns]
    if sort_columns:
        frame = frame.sort_values(sort_columns, kind="stable")
    return frame.drop_duplicates("episode_id", keep="first")


def _bootstrap_selection_edge(edge: pd.Series, *, seed: int = 20261019, samples: int = 2000) -> tuple[float | None, float | None, float | None]:
    values = pd.to_numeric(edge, errors="coerce").dropna().to_numpy(dtype=float)
    if len(values) < 2:
        return None, None, None
    rng = np.random.default_rng(seed)
    means = np.empty(samples, dtype=float)
    batch_size = max(1, min(64, 1_000_000 // len(values)))
    offset = 0
    while offset < samples:
        size = min(batch_size, samples - offset)
        indices = rng.integers(0, len(values), size=(size, len(values)))
        means[offset:offset + size] = values[indices].mean(axis=1)
        offset += size
    low, high = np.quantile(means, [0.025, 0.975])
    nonpositive_share = float((means <= 0).mean())
    return float(low), float(high), nonpositive_share


def walk_forward_summary(events: pd.DataFrame, horizons: Iterable[int] = STAR_OUTCOME_HORIZONS) -> pd.DataFrame:
    rows: list[dict] = []
    for horizon in horizons:
        repeated = events.copy()
        if not repeated.empty and "episode_id" not in repeated.columns:
            repeated["episode_id"] = [f"row:{index}" for index in repeated.index]
        episodes = _episode_first_occurrences(repeated)
        selected_all = _numeric(repeated, f"return_{horizon}d").dropna()
        selected = _numeric(episodes, f"return_{horizon}d").dropna()
        control = _numeric(episodes, f"control_return_{horizon}d").dropna()
        edge = _numeric(episodes, f"selection_edge_{horizon}d").dropna()
        ci_low, ci_high, nonpositive_share = _bootstrap_selection_edge(edge)
        rows.append(
            {
                "期間": f"{int(horizon)}取引日",
                "確定件数": len(selected),
                "確定エピソード数": len(selected),
                "延べ確定件数": len(selected_all),
                "候補平均": float(selected.mean()) if len(selected) else None,
                "候補プラス率": float((selected > 0).mean()) if len(selected) else None,
                "類似非選択平均": float(control.mean()) if len(control) else None,
                "選択効果": float(edge.mean()) if len(edge) else None,
                "選択効果95%区間下限": ci_low,
                "選択効果95%区間上限": ci_high,
                "再標本化時に選択効果が0以下となる割合": nonpositive_share,
                "信頼区間が0を含む": bool(ci_low is None or ci_low <= 0 <= ci_high),
                "選択効果プラス率": float((edge > 0).mean()) if len(edge) else None,
            }
        )
    return pd.DataFrame(rows)


def walk_forward_market_regime_summary(
    events: pd.DataFrame,
    horizons: Iterable[int] = STAR_OUTCOME_HORIZONS,
) -> pd.DataFrame:
    """Summarize outcomes by the market environment known on each selection date."""
    if events.empty:
        return pd.DataFrame()
    frame = events.copy()
    if "market_regime" not in frame.columns:
        source = frame.get("benchmark_return_6m", pd.Series(np.nan, index=frame.index))
        frame["market_regime"] = source.map(_market_regime)
    rows: list[dict] = []
    regimes = (
        "市場下落（6か月 -5%以下）",
        "市場横ばい（6か月 -5%超〜+5%未満）",
        "市場上昇（6か月 +5%以上）",
        "比較データなし",
    )
    for regime in regimes:
        subset = frame.loc[frame["market_regime"].astype(str).eq(regime)].copy()
        if subset.empty:
            continue
        for row in walk_forward_summary(subset, horizons=horizons).to_dict("records"):
            rows.append({"相場環境": regime, **row})
    return pd.DataFrame(rows)


def walk_forward_external_attribution_comparison(
    companies: pd.DataFrame,
    prices: pd.DataFrame,
    financials: pd.DataFrame,
    config: dict,
    *,
    settings: WalkForwardConfig,
    horizons: Iterable[int],
    cache_dir: Path | None = None,
    data_signature: str = "",
    historical_masters: list[SecurityMasterSnapshot] | None = None,
    progress: Callable[[dict], None] | None = None,
) -> pd.DataFrame:
    """Compare attribution cutoffs and the fixed -8% TOPIX-relative gate.

    All variants replay the same local source frames and point-in-time date schedule.
    ``walk_forward_validation`` limits prices and disclosures to each replay date
    before features (including external-shock attribution) are calculated.
    """
    comparison_rows: list[dict] = []
    horizons = tuple(int(value) for value in horizons)
    variants = [
        (method, minimum, enabled)
        for method in ("v2_sector_absolute", "v1_legacy")
        for minimum in (0.0, 0.3, 0.5, 0.7)
        for enabled in (True, False)
    ]
    replay_dates = _walk_forward_dates(
        prices,
        max_snapshots=settings.max_snapshots,
        spacing_trading_days=settings.spacing_trading_days,
        minimum_history_trading_days=settings.minimum_history_trading_days,
        required_future_sessions=max((int(value) for value in horizons), default=10)
        + max(settings.entry_delay_trading_days, default=0),
    )
    replay_period = (
        f"{pd.Timestamp(replay_dates[0]).date()}～{pd.Timestamp(replay_dates[-1]).date()}"
        if replay_dates else "検証可能な過去時点なし"
    )
    for variant_number, (method, minimum, relative_enabled) in enumerate(variants, start=1):
        variant_config = deepcopy(config)
        variant_config.setdefault("screen", {}).update({
            "minimum_external_shock_attribution": minimum,
            "external_shock_attribution_method": method,
            "external_shock_attribution_when_missing": "skip_with_warning",
            "use_relative_underperformance_filter": relative_enabled,
            "minimum_relative_underperformance_6m": -0.08,
        })

        def report_variant(info: dict) -> None:
            if progress is not None:
                progress({**info, "variant": variant_number, "total_variants": len(variants)})

        events = walk_forward_validation(
            companies, prices, financials, variant_config,
            settings=settings,
            horizons=horizons,
            cache_dir=cache_dir,
            data_signature=data_signature,
            historical_masters=historical_masters,
            progress=report_variant,
        )
        summary = walk_forward_summary(events, horizons=horizons)
        for _, result in summary.iterrows():
            comparison_rows.append({
                "再現期間": replay_period,
                "計算方式": "新方式（業種全体）" if method == "v2_sector_absolute" else "旧方式",
                "外因説明率下限": f"{minimum:.0%}" if minimum else "なし",
                "TOPIX比 -8%以下": "あり" if relative_enabled else "なし",
                "候補イベント数": int(len(events)),
                **result.to_dict(),
            })
    return pd.DataFrame(comparison_rows)


def walk_forward_cohort_summary(events: pd.DataFrame, *, horizon_days: int = 30) -> pd.DataFrame:
    """Compare nested selection stages with robust outcome statistics."""
    if events.empty:
        return pd.DataFrame()
    episode_events = _episode_first_occurrences(events)
    cohorts = [
        ("定量候補全体", pd.Series(True, index=episode_events.index)),
        ("旧◎☆条件", episode_events.get("legacy_star_eligible", pd.Series(False, index=episode_events.index)).fillna(False).astype(bool)),
        ("反転確認済み◎☆", episode_events.get("reversal_star_eligible", pd.Series(False, index=episode_events.index)).fillna(False).astype(bool)),
    ]
    rows: list[dict] = []
    for label, mask in cohorts:
        values = _numeric(episode_events.loc[mask], f"return_{int(horizon_days)}d").dropna()
        repeated_mask = pd.Series(True, index=events.index)
        if label == "旧◎☆条件":
            repeated_mask = events.get("legacy_star_eligible", pd.Series(False, index=events.index)).fillna(False).astype(bool)
        elif label == "反転確認済み◎☆":
            repeated_mask = events.get("reversal_star_eligible", pd.Series(False, index=events.index)).fillna(False).astype(bool)
        repeated_confirmed = int(_numeric(events.loc[repeated_mask], f"return_{int(horizon_days)}d").notna().sum())
        rows.append({
            "判定段階": label,
            "該当件数": int(mask.sum()),
            "確定エピソード数": len(values),
            "延べ確定件数": repeated_confirmed,
            "確定件数": len(values),
            "平均リターン": float(values.mean()) if len(values) else None,
            "中央値": float(values.median()) if len(values) else None,
            "プラス率": float((values > 0).mean()) if len(values) else None,
            "5%以上下落率": float((values <= -0.05).mean()) if len(values) else None,
        })
    return pd.DataFrame(rows)


def walk_forward_star_diagnostics(events: pd.DataFrame) -> dict:
    """Audit badge gates on first episodes; old results without audit stay unknown."""
    episodes = _episode_first_occurrences(events)
    audits = []
    for raw in episodes.get("star_diagnostics", pd.Series(index=episodes.index, dtype=object)):
        try:
            value = json.loads(raw) if isinstance(raw, str) else None
        except (ValueError, TypeError):
            value = None
        audits.append(value if isinstance(value, dict) and
                      all(k in value for k in ("quality_clear", "legacy_clear", "reversal_clear",
                                                "decision_clear", "score_clear", "trend_clear",
                                                "reversal_checks")) else None)
    known = [a for a in audits if a is not None]
    stages = [
        ("定量候補", lambda a: True),
        ("基本・財務条件と全項目の失敗なし", lambda a: a["quality_clear"]),
        ("さらに判断・スコア・トレンド条件", lambda a: a["legacy_clear"]),
        ("さらに反転確認", lambda a: a["reversal_clear"]),
    ]
    funnel = pd.DataFrame([{"判定段階": label, "通過エピソード数": sum(bool(fn(a)) for a in known)}
                           for label, fn in stages])
    labels = {
        "trend_score_at_least_5": "トレンド点数が5未満",
        "return_20d_nonnegative": "直近20日の騰落が0%以上と確認できない",
        "price_above_sma20": "株価が20日平均を上回ると確認できない",
        "sma20_rising": "20日平均が上向きと確認できない",
        "sma20_above_sma50": "20日平均が50日平均を上回ると確認できない",
    }
    reasons: Counter[str] = Counter()
    for a in known:
        if a["legacy_clear"]:
            checks = a["reversal_checks"] if isinstance(a["reversal_checks"], dict) else {}
            for key, label in labels.items():
                if not checks.get(key, False):
                    reasons[label] += 1
        else:
            if not a["decision_clear"]:
                reasons["判断が「条件付きで検討」に届かない"] += 1
            if not a["score_clear"]:
                reasons["判断スコアが85未満"] += 1
            if not a["trend_clear"]:
                reasons["トレンド点数が2未満"] += 1
            reasons.update(set(a.get("quality_blockers", []) + a.get("failure_labels", [])))
    return {"funnel": funnel, "reasons": pd.DataFrame(
        [{"未達理由": key, "件数": count} for key, count in reasons.most_common()],
        columns=["未達理由", "件数"]),
        "unknown": len(audits) - len(known)}


def walk_forward_entry_timing_summary(
    events: pd.DataFrame, *, horizon_days: int = 30, reversal_only: bool = True,
) -> pd.DataFrame:
    """Compare immediate and delayed entries; eligibility always remains fixed at selection time."""
    if events.empty:
        return pd.DataFrame()
    frame = events
    frame = _episode_first_occurrences(frame)
    if reversal_only:
        mask = events.get("reversal_star_eligible", pd.Series(False, index=events.index)).fillna(False).astype(bool)
        frame = events.loc[mask]
    columns = [("選定日終値", f"return_{int(horizon_days)}d")]
    for delay in (3, 5):
        columns.append((f"{delay}取引日待機", f"return_{int(horizon_days)}d_entry_delay_{delay}d"))
    rows: list[dict] = []
    for label, column in columns:
        values = _numeric(frame, column).dropna()
        rows.append({
            "買付タイミング": label,
            "確定件数": len(values),
            "平均リターン": float(values.mean()) if len(values) else None,
            "中央値": float(values.median()) if len(values) else None,
            "プラス率": float((values > 0).mean()) if len(values) else None,
            "5%以上下落率": float((values <= -0.05).mean()) if len(values) else None,
        })
    return pd.DataFrame(rows)


def attribution_outcome_summary(events: pd.DataFrame, *, horizon_days: int = 30) -> pd.DataFrame:
    if events.empty or "external_shock_attribution_score" not in events.columns:
        return pd.DataFrame()
    frame = _episode_first_occurrences(events.copy())
    score = _numeric(frame, "external_shock_attribution_score")
    returns = _numeric(frame, f"return_{int(horizon_days)}d")
    frame = frame.loc[score.notna() & returns.notna()].copy()
    if frame.empty:
        return pd.DataFrame()
    frame["外因説明率帯"] = pd.cut(
        _numeric(frame, "external_shock_attribution_score"),
        bins=[-0.001, 25, 50, 75, 100.001],
        labels=["0-25%", "25-50%", "50-75%", "75-100%"],
        include_lowest=True,
    )
    frame["_return"] = _numeric(frame, f"return_{int(horizon_days)}d")
    grouped = frame.groupby("外因説明率帯", observed=True)["_return"]
    return grouped.agg(件数="count", 平均リターン="mean", プラス率=lambda s: float((s > 0).mean())).reset_index()


def walk_forward_dislocation_score_comparison(
    companies: pd.DataFrame,
    prices: pd.DataFrame,
    financials: pd.DataFrame,
    config: dict,
    *,
    settings: WalkForwardConfig,
    horizons: Iterable[int],
    cache_dir: Path | None = None,
    data_signature: str = "",
    historical_masters: list[SecurityMasterSnapshot] | None = None,
    progress: Callable[[dict], None] | None = None,
) -> pd.DataFrame:
    """Compare both scoring modes using an identical point-in-time schedule."""
    output: list[dict] = []
    horizon_values = tuple(int(h) for h in horizons)
    replay_dates = _walk_forward_dates(
        prices,
        max_snapshots=settings.max_snapshots,
        spacing_trading_days=settings.spacing_trading_days,
        minimum_history_trading_days=settings.minimum_history_trading_days,
        required_future_sessions=max(horizon_values, default=10) + max(settings.entry_delay_trading_days, default=0),
    )
    date_position = {pd.Timestamp(d).date().isoformat(): i for i, d in enumerate(replay_dates)}
    for variant_no, mode in enumerate(("legacy_depth", "external_explained"), start=1):
        variant_config = deepcopy(config)
        variant_config.setdefault("screen", {})["dislocation_score_mode"] = mode
        events = walk_forward_validation(
            companies, prices, financials, variant_config,
            settings=settings, horizons=horizon_values,
            cache_dir=cache_dir,
            data_signature=f"{data_signature}:dislocation-score:{mode}",
            historical_masters=historical_masters,
            progress=(lambda info, n=variant_no: progress({**info, "variant": n, "total_variants": 2}) if progress else None),
        )
        mode_label = "従来方式（下落幅そのもの）" if mode == "legacy_depth" else "外因説明分を重視"
        for horizon in horizon_values:
            row = events.copy()
            selected_return = _numeric(row, f"return_{horizon}d")
            edge = _numeric(row, f"selection_edge_{horizon}d")
            row = row.loc[selected_return.notna() & edge.notna()].copy()
            if row.empty:
                output.append({
                    "点数方式": mode_label, "期間": f"{horizon}取引日",
                    "候補数（全時点延べ）": len(events), "選択効果": None,
                    "選択効果95%信頼区間下限": None, "選択効果95%信頼区間上限": None,
                    "候補プラス率": None, "確定エピソード数": 0,
                    "確定延べ件数": 0, "信頼区間が0以下となる再標本割合": None,
                })
                continue
            row["_position"] = row["selection_date"].astype(str).map(date_position)
            row = row.sort_values(["code", "_position"])
            prior_pos = row.groupby("code", sort=False)["_position"].shift(1)
            starts_episode = prior_pos.isna() | row["_position"].sub(prior_pos).ne(1)
            episodes = row.loc[starts_episode].copy()
            episode_returns = _numeric(episodes, f"return_{horizon}d").dropna()
            episode_edges = _numeric(episodes, f"selection_edge_{horizon}d").dropna()
            low = high = at_or_below_zero = None
            if len(episode_edges):
                rng = np.random.default_rng(20261018)
                samples = rng.choice(episode_edges.to_numpy(dtype=float), size=(2000, len(episode_edges)), replace=True).mean(axis=1)
                low, high = (float(v) for v in np.quantile(samples, [0.025, 0.975]))
                at_or_below_zero = float(np.mean(samples <= 0))
            output.append({
                "点数方式": mode_label,
                "期間": f"{horizon}取引日",
                "候補数（全時点延べ）": len(events),
                "選択効果": float(episode_edges.mean()) if len(episode_edges) else None,
                "選択効果95%信頼区間下限": low,
                "選択効果95%信頼区間上限": high,
                "候補プラス率": float((episode_returns > 0).mean()) if len(episode_returns) else None,
                "確定エピソード数": int(len(episode_returns)),
                "確定延べ件数": int(len(row)),
                "信頼区間が0以下となる再標本割合": at_or_below_zero,
            })
    return pd.DataFrame(output)


def walk_forward_selection_diagnostics(events: pd.DataFrame, *, horizon_days: int) -> dict:
    """Describe episode outcomes and control concentration without changing selection."""
    import json

    horizon = int(horizon_days)
    episodes = _episode_first_occurrences(events.copy())
    selected = _numeric(episodes, f"return_{horizon}d")
    controls = _numeric(episodes, f"control_return_{horizon}d")
    paired = selected.notna() & controls.notna()
    frame = episodes.loc[paired].copy()
    selected, controls = selected.loc[paired], controls.loc[paired]
    rows = []
    for label, values in (("候補", selected), ("類似非選択", controls)):
        rows.append({
            "区分": label, "比較件数": len(values),
            "平均": values.mean() if len(values) else np.nan,
            "中央値": values.median() if len(values) else np.nan,
            "プラス率": (values > 0).mean() if len(values) else np.nan,
            "上位5件を除く平均": values.sort_values(ascending=False).iloc[5:].mean() if len(values) > 5 else np.nan,
        })
    details = []
    for _, event in frame.iterrows():
        raw = event.get(f"control_details_{horizon}d")
        try:
            items = json.loads(raw) if isinstance(raw, str) else []
        except (ValueError, TypeError):
            items = []
        for item in items:
            details.append({"選定日": event.get("selection_date"), "候補コード": event.get("code"),
                            "比較コード": item.get("code"), "比較範囲": item.get("scope"),
                            "実績": item.get("return")})
    detail_frame = pd.DataFrame(details)
    concentration = pd.DataFrame()
    if not detail_frame.empty:
        concentration = (detail_frame.groupby("比較コード", dropna=False)
                         .agg(使用回数=("比較コード", "size"), 平均実績=("実績", "mean"))
                         .reset_index().sort_values("使用回数", ascending=False))
    benchmarks = []
    for label, col in (("TOPIX／代理ETF", f"benchmark_forward_{horizon}d"),
                       ("業種中央値", f"sector_forward_{horizon}d")):
        values = _numeric(episodes, col)
        valid = _numeric(episodes, f"return_{horizon}d").notna() & values.notna()
        stock = _numeric(episodes, f"return_{horizon}d").loc[valid]
        base = values.loc[valid]
        benchmarks.append({"比較先": label, "比較件数": int(valid.sum()),
                           "候補平均": stock.mean(), "比較先平均": base.mean(),
                           "差": (stock - base).mean()})
    top_controls = pd.DataFrame()
    if not detail_frame.empty:
        valid_details = detail_frame.copy()
        valid_details["実績"] = pd.to_numeric(valid_details["実績"], errors="coerce")
        valid_details = valid_details.loc[valid_details["実績"].notna()]
        top_controls = valid_details.sort_values("実績", ascending=False, kind="stable").head(5).copy()
        if not top_controls.empty:
            counts = concentration.set_index("比較コード")["使用回数"]
            top_controls["使用回数"] = top_controls["比較コード"].map(counts)
    return {"summary": pd.DataFrame(rows), "controls": detail_frame,
            "concentration": concentration, "benchmarks": pd.DataFrame(benchmarks),
            "top_controls": top_controls}
