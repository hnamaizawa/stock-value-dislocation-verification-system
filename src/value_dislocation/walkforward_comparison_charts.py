"""Figures for comparing two saved Walk-Forward runs; no replay or data fetching."""
from __future__ import annotations

import pandas as pd


def build_walk_forward_diff_figures(result: dict) -> dict:
    import plotly.graph_objects as go

    figures = {}
    counts = result.get("counts", {})
    if all(key in counts for key in ("両方", "前回のみ", "今回のみ")):
        fig = go.Figure(go.Bar(
            x=["両方", "前回のみ", "今回のみ"],
            y=[counts["両方"], counts["前回のみ"], counts["今回のみ"]],
            marker_color=["#718096", "#2878c8", "#e58b36"], textposition="auto",
        ))
        fig.update_layout(title="候補イベントの重なり", yaxis_title="件数（選定日×銘柄）")
        figures["候補の重なり"] = fig

    summary = result.get("summary")
    if not isinstance(summary, pd.DataFrame) or summary.empty or "期間" not in summary:
        return figures
    periods = summary["期間"].tolist()

    def values(column):
        if column not in summary:
            return [None] * len(summary)
        return [float(v) if pd.notna(v) else None
                for v in pd.to_numeric(summary[column], errors="coerce")]

    colors = {"前回": "#2878c8", "今回": "#e58b36"}
    means = go.Figure()
    for run, color in colors.items():
        for metric, pattern in (("候補平均", ""), ("類似非選択平均", "/")):
            y = values(f"{metric}_{run}")
            means.add_bar(name=f"{run}・{metric}", x=periods, y=y,
                          marker={"color": color, "pattern": {"shape": pattern}},
                          hovertemplate="%{x}<br>%{y:+.2f}%<extra>%{fullData.name}</extra>")
    means.update_layout(title="期間別の平均リターン", barmode="group", yaxis_title="平均リターン（%）")
    means.add_hline(y=0, line_dash="dash", line_color="#777")
    figures["平均リターン"] = means

    edges = go.Figure()
    for run, color in colors.items():
        y = values(f"選択効果_{run}")
        low, high = values(f"選択効果95%区間下限_{run}"), values(f"選択効果95%区間上限_{run}")
        upper = [max(0, hi - v) if v is not None and hi is not None else None
                 for v, hi in zip(y, high)]
        lower = [max(0, v - lo) if v is not None and lo is not None else None
                 for v, lo in zip(y, low)]
        edges.add_scatter(name=run, x=periods, y=y, mode="lines+markers", connectgaps=False,
                          line={"color": color}, error_y={"type": "data", "symmetric": False,
                          "array": upper, "arrayminus": lower, "visible": True},
                          hovertemplate="%{x}<br>選択効果 %{y:+.2f}pt<extra>%{fullData.name}</extra>")
    edges.add_hline(y=0, line_dash="dash", line_color="#777")
    edges.update_layout(title="選択効果と95%信頼区間", yaxis_title="候補 − 類似非選択（ポイント）")
    figures["選択効果"] = edges
    for fig in figures.values():
        fig.update_layout(legend={"orientation": "h"}, margin={"l": 20, "r": 20, "t": 55, "b": 30})
    return figures
