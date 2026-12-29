"""Normalize Streamlit date selections before filtering local history."""
from __future__ import annotations

from datetime import date

import pandas as pd


def history_date_bounds(start, end=None) -> tuple[date | None, date | None]:
    """Accept dates or a date-input range, including an unfinished selection."""
    if isinstance(start, (tuple, list)):
        if end is not None:
            raise ValueError("期間の指定が重複しています。")
        if len(start) > 2:
            raise ValueError("期間は開始日と終了日で指定してください。")
        if len(start) < 2:
            return None, None
        start, end = start
    if isinstance(end, (tuple, list)):
        if len(end) != 1:
            return None, None
        end = end[0]

    def as_date(value):
        if value is None or value == "":
            return None
        stamp = pd.Timestamp(value)
        if pd.isna(stamp):
            return None
        return stamp.date()

    first, last = as_date(start), as_date(end)
    if first and last and first > last:
        first, last = last, first
    return first, last
