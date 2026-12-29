from pathlib import Path


def test_sort_headers_use_callback_without_explicit_second_rerun():
    text = Path("dashboard.py").read_text(encoding="utf-8")
    assert "def _toggle_sort_state(" in text
    assert "on_click=_toggle_sort_state" in text
    assert "args=(key, field)" in text
    start = text.index("def _sortable_header_button(")
    end = text.index("def _render_history_stock_buttons(", start)
    block = text[start:end]
    assert "st.rerun()" not in block


def test_sortable_tables_are_fragment_scoped():
    text = Path("dashboard.py").read_text(encoding="utf-8")
    assert text.count("@st.fragment") >= 3
    assert "def _render_history_sortable_stock_table(" in text
    assert "def _render_clickable_candidates(" in text
    assert "def _render_unified_candidate_table(" in text
    assert "_render_unified_candidate_table(result, active_mode=active_mode)" in text
    assert '_render_history_sortable_stock_table(sorted_hist, "daily_history")' in text
    assert '_render_history_sortable_stock_table(sorted_e, "evaluation_history")' in text
    assert '_render_history_sortable_stock_table(summary, "star_summary")' in text
    assert '_render_history_sortable_stock_table(event_show, "star_events_detail")' in text


def test_readme_has_single_top_level_version_history_in_descending_order():
    readme = Path("README.md").read_text(encoding="utf-8")
    lines = readme.splitlines()
    assert lines[0] == "# Stock Value Dislocation Verification System"
    assert lines[2] == "Version: **0.6.95**"
    assert readme.count("## 開発履歴（新しい順）") == 1
    assert "Version: **0.6.51**" not in readme
    versions = [
        "### v0.6.95 Walk-Forward診断に会社名を表示",
        "### v0.6.94 履歴の日付とソート表示の修正",
        "### v0.6.93 候補一覧の判定とソート改善",
        "### v0.6.92 Walk-Forward差分診断グラフ",
        "### v0.6.91 Walk-Forward検証結果の差分診断",
        "### v0.6.90 Walk-Forward判定理由の診断",
        "### v0.6.89 Walk-Forward比較の詳細診断",
        "### v0.6.88 pandas非推奨警告の解消",
        "### v0.6.87 相場環境別Walk-Forwardグラフ",
        "### v0.6.86 Walk-Forward成績を相場環境ごとに比較",
        "### v0.6.85 ◎☆実績の取引日数を統一",
        "### v0.6.84 Walk-Forwardの事前データ診断と履歴期間",
        "### v0.6.83 NumPy日時単位のDeprecationWarningを解消",
        "### v0.6.82 外因説明率を使った下落スコア比較",
        "### v0.6.81 Walk-Forwardの定義・件数・確からしさ",
        "### v0.6.80 外因説明率を業種全体の下落分で計算",
        "### v0.6.79 外因説明率の計算不能内訳",
        "### v0.6.78 外因説明率条件と比較",
        "### v0.6.77 定量スコア尺度の整理",
        "### v0.6.76 銘柄の期間比較で同じ期間を選べないよう案内",
        "### v0.6.75 分析結果の説明を分かりやすく",
        "### v0.6.74 Walk-Forwardへ適用済み抽出条件を反映",
        "### v0.6.73 Walk-Forward候補0件の理由を表示",
        "### v0.6.72 Walk-Forwardのデータ量に応じた評価期間",
        "### v0.6.71 ◎☆判定整合Walk-Forward",
        "### v0.6.70 Walk-Forward比較グラフの誤読防止",
        "### v0.6.69 実績棒グラフを多軸バブルへ置換",
        "### v0.6.68 履歴実績の多面的な分析グラフ",
        "### v0.6.67 履歴銘柄マスターによる生存者バイアス対策",
        "### v0.6.63 Walk-Forward・類似非選択比較・外因説明率",
        "### v0.6.62 構造悪化ガードでバリュートラップを識別",
        "### v0.6.61 ◎☆を反転確認済みの最上位評価へ厳格化",
        "### v0.6.60 旧実績データの期間列後方互換修正",
        "### v0.6.59 実績検証の短中期評価期間を拡張",
        "### v0.6.58 大規模データ更新・画面遷移の高速化",
        "### v0.6.57 条件設定・候補から個別銘柄を新しいタブで確認",
        "### v0.6.56 履歴一覧から個別銘柄を新しいタブで確認",
        "### v0.6.55 履歴画面の generic timedelta 警告修正",
        "### v0.6.54 履歴実績から定量抽出ルールを安全に自動改善",
        "### v0.6.53 ソート高速化・README再構成",
        "### v0.6.52 一覧表の列クリックソート復活",
        "### v0.6.51 Streamlit 1.53.0 互換性修正",
        "### v0.6.50 パステルモード強調",
        "### v0.6.23 運用上限",
        "### v0.6.19 やわらかパステルテーマ強化",
        "### v0.6.18 画面テーマと2種類の抽出ルール",
        "### v0.6.12 外的要因レビューと最新市場鮮度",
        "### v0.6.8 見える化",
        "### v0.6.6 直感判定と買い検討価格帯",
        "### v0.6.5 NumPy timedelta警告の完全修正",
        "### v0.6.4 NumPy timedelta警告の修正",
        "### v0.6.3 パッチ整合性修正",
        "### v0.6.2 最新株価によるトレンド再判定",
        "### v0.6.1 トレンド・売却判断",
        "### v0.6.0 購入判断の整理",
        "### v0.5.10 個別銘柄の補助情報・外部評価",
        "### v0.5.8 個別銘柄画面",
        "### v0.5.6 市場比較データの自動フォールバック",
        "### v0.5.3 画面操作・配当表示改善",
        "### v0.5.0 高速化とSBI CSV連携",
        "### v0.4.0 条件設定・説明性の強化",
        "### v0.3.4 TOPIX欠損時の安全性改善",
        "### v0.3.3 J-Quants契約期間対応",
        "### v0.3.2 J-Quantsレート制限制御",
    ]
    headings = [line for line in lines if line.startswith("### v")]
    assert headings == versions
    assert readme.index("## 開発履歴（新しい順）") < readme.index("## Windows / WSL での利用")
