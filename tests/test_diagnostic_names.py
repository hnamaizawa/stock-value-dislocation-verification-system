import pandas as pd

from value_dislocation.diagnostic_names import add_diagnostic_company_names, load_diagnostic_companies


def test_names_appear_next_to_both_codes_without_changing_rows():
    companies = pd.DataFrame({"code": ["72030", "123A0", "99990"], "name": ["A社", "B社", None]})
    details = pd.DataFrame({"選定日": ["2026-01-01"] * 3, "候補コード": [7203, "123A", "9999"],
                            "比較コード": ["123A0", "72030", None], "実績": [.1, .2, .3]})
    shown = add_diagnostic_company_names(details, companies)
    assert shown.columns.tolist() == ["選定日", "候補コード", "候補会社名", "比較コード", "比較会社名", "実績"]
    assert shown["候補会社名"].tolist() == ["A社", "B社", "名称不明"]
    assert shown["比較会社名"].tolist() == ["B社", "A社", "名称不明"]
    pd.testing.assert_frame_equal(shown[details.columns], details)
    assert "候補会社名" not in details


def test_missing_master_and_existing_name_columns(tmp_path):
    companies = load_diagnostic_companies(tmp_path / "missing.csv")
    data = pd.DataFrame({"比較コード": ["72030"], "比較会社名": ["old"]})
    shown = add_diagnostic_company_names(data, companies)
    assert shown["比較会社名"].tolist() == ["名称不明"]
    path = tmp_path / "companies.csv"
    path.write_text("code,name,market\n72030,A社,Prime\n", encoding="utf-8")
    assert load_diagnostic_companies(path).to_dict("records") == [{"code": "72030", "name": "A社"}]
