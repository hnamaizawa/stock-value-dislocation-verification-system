"""Add local company names to Walk-Forward diagnostic display tables."""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd


def _code_key(value) -> str:
    if value is None or pd.isna(value):
        return ""
    text = str(value).strip()
    # CSV readers may have represented a numeric code as a float.
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    text = text.upper()
    if not re.fullmatch(r"[0-9A-Z]{4,5}", text):
        return ""
    return text + "0" if len(text) == 4 else text


def add_diagnostic_company_names(frame: pd.DataFrame, companies: pd.DataFrame) -> pd.DataFrame:
    """Insert names beside codes without changing the diagnostic data or row order."""
    result = frame.copy()
    names = {}
    if {"code", "name"}.issubset(companies.columns):
        for code, name in companies[["code", "name"]].itertuples(index=False, name=None):
            key = _code_key(code)
            if key and pd.notna(name) and str(name).strip():
                names.setdefault(key, str(name).strip())
    for code_col, name_col in (("比較コード", "比較会社名"), ("候補コード", "候補会社名")):
        if code_col not in result.columns:
            continue
        labels = result[code_col].map(lambda value: names.get(_code_key(value), "名称不明"))
        if name_col in result.columns:
            result = result.drop(columns=name_col)
        result.insert(result.columns.get_loc(code_col) + 1, name_col, labels)
    return result


def load_diagnostic_companies(path: Path) -> pd.DataFrame:
    """Read only the local code/name columns; unavailable masters leave names unknown."""
    try:
        return pd.read_csv(path, usecols=["code", "name"], dtype={"code": str})
    except (OSError, ValueError, pd.errors.ParserError):
        return pd.DataFrame(columns=["code", "name"])
