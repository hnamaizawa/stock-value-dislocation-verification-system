"""Local, immutable Walk-Forward run records and comparisons."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
from uuid import uuid4

import numpy as np
import pandas as pd

from .walkforward_cache import result_cache_path

JST = timezone(timedelta(hours=9))
_ID = re.compile(r"^[a-f0-9]{32}$")
_CACHE_ID = re.compile(r"^[a-f0-9]{64}$")


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, default=str
    ).encode("utf-8")).hexdigest()


def make_run_metadata(*, config, settings, horizons, data_signature, app_version,
                      cache_key, data_cutoff_at=None, source_snapshot=None, diagnostics=()):
    diagnostics = list(diagnostics)
    now = datetime.now(JST)
    return {
        "schema": 1, "run_id": uuid4().hex, "generated_at": now.isoformat(),
        "app_version": str(app_version), "cache_key": str(cache_key),
        "data_signature": str(data_signature), "source_snapshot": source_snapshot,
        "data_cutoff_at": data_cutoff_at, "config_hash": _digest(config),
        "as_of": max((str(row["selection_date"]) for row in diagnostics
                      if row.get("selection_date")), default=None),
        "screen": config.get("screen", {}),
        "settings": {
            "max_snapshots": int(settings.max_snapshots),
            "spacing_trading_days": int(settings.spacing_trading_days),
            "controls_per_event": int(settings.controls_per_event),
            "minimum_history_trading_days": int(settings.minimum_history_trading_days),
            "entry_delay_trading_days": list(settings.entry_delay_trading_days),
        },
        "horizons": list(map(int, horizons)),
        "replay_dates": [str(row["selection_date"]) for row in diagnostics
                         if row.get("selection_date")],
    }


def _write_json(path: Path, value: dict) -> None:
    tmp = path.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)


def save_run_snapshot(cache_dir: Path, events: pd.DataFrame, metadata: dict) -> None:
    run_id = str(metadata.get("run_id", ""))
    if not _ID.fullmatch(run_id):
        raise ValueError("Invalid run ID")
    folder = Path(cache_dir) / "runs" / run_id
    folder.mkdir(parents=True, exist_ok=False)
    tmp = folder / "events.tmp.parquet"
    events.to_parquet(tmp, index=False)
    tmp.replace(folder / "events.parquet")
    _write_json(folder / "metadata.json", metadata)


def preserve_legacy_cache(cache_dir: Path, events: pd.DataFrame, cache_key: str) -> None:
    """Keep an old result before a forced replay overwrites its cache."""
    if not load_cache_metadata(cache_dir, cache_key):
        metadata = {"schema": 1, "run_id": uuid4().hex,
                    "archived_at": datetime.now(JST).isoformat(), "cache_key": cache_key,
                    "legacy_cache_key": cache_key}
        save_run_snapshot(cache_dir, events, metadata)
        save_cache_metadata(cache_dir, cache_key, metadata)


def save_cache_metadata(cache_dir: Path, cache_key: str, metadata: dict) -> None:
    if not _CACHE_ID.fullmatch(cache_key):
        raise ValueError("Invalid cache key")
    path = result_cache_path(cache_dir, cache_key).with_suffix(".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_json(path, metadata)


def load_cache_metadata(cache_dir: Path, cache_key: str) -> dict:
    if not _CACHE_ID.fullmatch(cache_key):
        return {}
    return _read_metadata(result_cache_path(cache_dir, cache_key).with_suffix(".json"))


def _read_metadata(path: Path) -> dict:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def list_comparison_runs(cache_dir: Path) -> list[dict]:
    """List completed snapshots and legacy result caches without metadata."""
    root = Path(cache_dir)
    entries = []
    known_keys = set()
    for path in (root / "runs").glob("*/metadata.json"):
        if not _ID.fullmatch(path.parent.name) or not (path.parent / "events.parquet").exists():
            continue
        meta = _read_metadata(path)
        if not meta:
            continue
        entries.append({"id": "run:" + path.parent.name, "metadata": meta,
                        "sort": path.stat().st_mtime})
        # Only suppress a cache if its current metadata points to this snapshot.
        key = str(meta.get("cache_key", ""))
        if load_cache_metadata(root, key).get("run_id") == path.parent.name:
            known_keys.add(key)
    for path in (root / "results").glob("*.parquet"):
        key = path.stem
        if not _CACHE_ID.fullmatch(key) or key in known_keys:
            continue
        entries.append({"id": "cache:" + key, "metadata": load_cache_metadata(root, key),
                        "sort": path.stat().st_mtime})
    return sorted(entries, key=lambda row: row["sort"], reverse=True)


def load_comparison_run(cache_dir: Path, ref: str) -> tuple[pd.DataFrame, dict]:
    kind, _, key = ref.partition(":")
    root = Path(cache_dir)
    if kind == "run" and _ID.fullmatch(key):
        folder = root / "runs" / key
        return pd.read_parquet(folder / "events.parquet"), _read_metadata(folder / "metadata.json")
    if kind == "cache" and _CACHE_ID.fullmatch(key):
        return pd.read_parquet(result_cache_path(root, key)), load_cache_metadata(root, key)
    raise ValueError("Invalid comparison reference")


def compare_walk_forward_runs(before: pd.DataFrame, after: pd.DataFrame,
                              before_meta: dict, after_meta: dict) -> dict:
    """Compare event identities, not row order; missing metadata remains unknown."""
    keys = ["selection_date", "code"]

    def normalize(frame):
        if not set(keys).issubset(frame.columns):
            if frame.empty:
                return pd.DataFrame(columns=keys)
            raise ValueError("選定日または銘柄コードがないため比較できません。")
        out = frame.copy()
        out["selection_date"] = pd.to_datetime(out["selection_date"], errors="coerce").dt.strftime("%Y-%m-%d")
        out["code"] = out["code"].astype("string")
        if out[keys].isna().any().any() or out.duplicated(keys).any():
            raise ValueError("選定日と銘柄コードに欠損または重複があり、比較できません。")
        return out

    left, right = normalize(before), normalize(after)
    merged = left.merge(right, on=keys, how="outer", suffixes=("_前", "_今回"), indicator=True)
    merged["候補の状態"] = merged["_merge"].map({
        "left_only": "前回のみ", "right_only": "今回のみ", "both": "両方",
    }).astype(str)
    both = merged["_merge"].eq("both")
    shared = set(left.columns) & set(right.columns)
    merged["比較銘柄の変更"] = pd.Series("不明", index=merged.index, dtype=object)
    if "control_codes" in shared:
        def controls(v):
            if pd.isna(v):
                return None
            return frozenset(x.strip() for x in str(v).split(",") if x.strip())
        a, b = merged["control_codes_前"].map(controls), merged["control_codes_今回"].map(controls)
        valid = both & a.notna() & b.notna()
        merged.loc[valid, "比較銘柄の変更"] = ["変更あり" if x != y else "同じ"
                                        for x, y in zip(a[valid], b[valid])]
    dates_a = set(left["selection_date"].dropna()) if "selection_date" in left else set()
    dates_b = set(right["selection_date"].dropna()) if "selection_date" in right else set()
    metadata = []
    for key, label in [
        ("app_version", "アプリ版"), ("data_signature", "データ識別子"),
        ("source_snapshot", "元データ"), ("data_cutoff_at", "データ締切"),
        ("config_hash", "全設定の識別子"), ("screen", "抽出設定"),
        ("settings", "再現設定"), ("horizons", "評価期間"), ("replay_dates", "再現日"),
    ]:
        a, b = before_meta.get(key), after_meta.get(key)
        state = "不明" if a is None or b is None else ("同じ" if a == b else "変更あり")
        metadata.append({"項目": label, "状態": state,
                         "前回": json.dumps(a, ensure_ascii=False, default=str) if a is not None else "不明",
                         "今回": json.dumps(b, ensure_ascii=False, default=str) if b is not None else "不明"})
    return_cols = sorted(c for c in shared if re.fullmatch(r"return_\d+d", c))
    result_details = merged[keys + ["候補の状態", "比較銘柄の変更"]].copy()
    if "control_codes" in shared:
        for suffix in ("前", "今回"):
            result_details["比較コード_" + suffix] = merged["control_codes_" + suffix]
    for col in return_cols:
        a = pd.to_numeric(merged[col + "_前"], errors="coerce")
        b = pd.to_numeric(merged[col + "_今回"], errors="coerce")
        result_details[col + " 前回(%)"] = a * 100
        result_details[col + " 今回(%)"] = b * 100
        result_details[col + " 差(pt)"] = (b - a) * 100
    for col in sorted(c for c in shared if re.fullmatch(r"(control_return|selection_edge)_\d+d", c)):
        a = pd.to_numeric(merged[col + "_前"], errors="coerce")
        b = pd.to_numeric(merged[col + "_今回"], errors="coerce")
        result_details[col + " 差(pt)"] = (b - a) * 100
    counts = {
        "前回候補イベント": len(left), "今回候補イベント": len(right),
        "両方": int(both.sum()), "前回のみ": int(merged["_merge"].eq("left_only").sum()),
        "今回のみ": int(merged["_merge"].eq("right_only").sum()),
        "比較銘柄が変わった共通候補": int(merged["比較銘柄の変更"].eq("変更あり").sum()),
    }
    replay_a, replay_b = before_meta.get("replay_dates"), after_meta.get("replay_dates")
    scheduled_a = set(replay_a) if isinstance(replay_a, list) else None
    scheduled_b = set(replay_b) if isinstance(replay_b, list) else None
    date_rows = [{"選定日": d, "前回候補あり": d in dates_a, "今回候補あり": d in dates_b,
                  "前回再現実施": d in scheduled_a if scheduled_a is not None else None,
                  "今回再現実施": d in scheduled_b if scheduled_b is not None else None}
                 for d in sorted(dates_a | dates_b | (scheduled_a or set()) | (scheduled_b or set()))]
    from .validation import walk_forward_summary

    horizons = sorted({int(m.group(1)) for c in shared
                       if (m := re.fullmatch(r"return_(\d+)d", c))})
    summaries = []
    if horizons:
        a = walk_forward_summary(left, horizons=horizons).set_index("期間")
        b = walk_forward_summary(right, horizons=horizons).set_index("期間")
        for period in a.index:
            row = {"期間": period}
            for col in ("確定エピソード数", "候補平均", "類似非選択平均", "選択効果",
                        "選択効果95%区間下限", "選択効果95%区間上限"):
                factor = 1 if col == "確定エピソード数" else 100
                row[col + "_前回"] = a.loc[period, col] * factor if pd.notna(a.loc[period, col]) else None
                row[col + "_今回"] = b.loc[period, col] * factor if pd.notna(b.loc[period, col]) else None
            summaries.append(row)
    return {"counts": counts, "metadata": pd.DataFrame(metadata),
            "dates": pd.DataFrame(date_rows), "details": result_details,
            "summary": pd.DataFrame(summaries)}
