from __future__ import annotations

from rickyhuang_pipeline import (
    ChannelBrand,
    CrawledSource,
    DesignTokens,
    EpisodeScript,
    RickyHuangScriptwriter,
    RickyHuangUnattendedPipeline,
    ShortBeatSpec,
    VisualBeat,
    VisualNode,
    load_channel_brand,
)
from garychen_pipeline.config import load_cluster_endpoints
from garychen_pipeline.html_renderer import build_long_beat_html, build_short_beat_html
from garychen_pipeline.scriptwriter import (
    STOCKS_CHAPTER_LAYOUT_MAP,
    TUTORIAL_CHAPTER_LAYOUT_MAP,
    normalize_visual_numbers,
    resolve_agy_models,
    scrub_slop_phrases,
    split_into_clauses,
    taiwanize_text,
)
from garychen_pipeline.thumbnail_gen import _pick_real_portrait, render_studio_thumbnail
from garychen_pipeline.topic_scout import UnattendedTopicScout
from garychen_pipeline.tts_normalizer import (
    count_spoken_syllable_units,
    infer_expressive_voice_style,
    join_spoken_clauses_naturally,
    reconstruct_expressive_spoken_text,
    replace_cjk_blanks,
    split_expressive_sentences,
    to_cosyvoice3_tts_text,
    to_qwen3_tts_glyphs,
    to_spoken_tts_text,
)
from garychen_pipeline.voice_cloner import RickyHuangVoiceCloner


def test_ricky_huang_brand_rebrand():
    brand = load_channel_brand()
    assert brand.name == "Ricky Huang"
    assert brand.first_name == "Ricky"
    assert brand.slug == "rickyhuang"
    assert "#RickyHuang" == brand.hashtag
    assert "Ricky Huang" in RickyHuangScriptwriter._genre_system_prompt()
    assert "老朋友主角" not in scrub_slop_phrases("我們請出老朋友主角 Ricky 實測")


def test_v7_ai_scout_and_compound_word_clauses():
    # Ensure compound words like `現在` are never chopped into `現` + `在` across clause boundaries
    tricky = "想要看懂為什麼市場現在對這套工具的評價出現兩極分化，我們直接打開終端機實際跑一遍。"
    clauses = split_into_clauses(tricky)
    for cl in clauses:
        assert not cl.endswith("現"), f"Chopped compound word '現在' in: {clauses}"
    assert "現在" in "".join(clauses)

    # Ensure unmatched half-quotes and marketing slop are scrubbed cleanly
    slop_line = "接下來這章價值連城，我們請出老朋友主角 Gary 展示『AI 實戰營，這套黑科技讓你進入第二層思考！"
    cleaned_clauses = split_into_clauses(slop_line)
    joined_clean = " ".join(cleaned_clauses)
    for banned in ("價值連城", "黑科技", "老朋友主角", "第二層思考", "『", "』"):
        assert banned not in joined_clean, f"Found banned token {banned!r} in {joined_clean!r}"

    # Verify @garychenai 84-video semantic deduplication & AI-only focus
    scout = UnattendedTopicScout()
    assert scout._is_duplicate("pstack")
    assert scout._is_duplicate("grill-me")
    assert scout._is_duplicate("Grok Bot")
    assert scout._is_duplicate("CI/CD")
    custom = scout.pick_unattended("給非技術人員的資料庫教學，Vibe Coding 必學基本功")
    assert custom.category == "ai_fundamentals"
    assert custom.archetype == "vibe_fundamentals"
    assert custom.tickers == []


def test_v6_lossless_clauses_and_numbers():
    # Previously truncated at 26 chars in V5 — must preserve 100% of characters in V6!
    s1 = "輝達股價從五十二週高點兩百四十三美金一路殺到一百四十一美金，市場滿街都在喊泡沫。"
    c1 = split_into_clauses(s1)
    j1 = "".join(c1)
    assert "141" in j1 or "一百四十一" in j1, f"Truncated tail in: {c1}"
    assert "泡沫" in j1

    s2 = "系統會在送出最終付款或預約確認前停下來請 Gary 檢視結果，確保每一分錢都安全。"
    c2 = split_into_clauses(s2)
    assert any("結果" in x for x in c2), f"Lost '結果' in: {c2}"

    assert "65.5%" in normalize_visual_numbers("年增率高達百分之六十五點五")
    assert "$200 美金" in normalize_visual_numbers("每個月花兩百美元訂閱")

    # Verify 64-beat layout maps & zero PR-card spam
    flat_tut = [lt for row in TUTORIAL_CHAPTER_LAYOUT_MAP for lt in row]
    flat_stk = [lt for row in STOCKS_CHAPTER_LAYOUT_MAP for lt in row]
    assert len(flat_tut) == 64 and len(flat_stk) == 64
    assert flat_tut.count("github_pr_blast_radius") <= 1


def test_tts_phonetic_normalizer():
    assert "二十一萬" in to_spoken_tts_text("GitHub 突破 211,995 Stars")
    assert "一千三百零五億美金" in to_spoken_tts_text("全年營收 $1,305 億")
    assert "成長百分之九十四" in to_spoken_tts_text("營收 +94%")
    assert "N eight N" in to_spoken_tts_text("n8n 自動化")
    assert "CI CD" in to_spoken_tts_text("先等 CI/CD 通過")
    assert "零點零點八六" in to_spoken_tts_text("最新的 v0.0.86 版本")
    assert "版版本" not in to_spoken_tts_text("最新的 v0.0.86 版本")
    assert "Claude點MD檔案" in to_spoken_tts_text("寫進 CLAUDE.md 檔案")
    assert "Playwright CLI" in to_spoken_tts_text("改用 Playwright CLI")
    assert "Chat G P T" not in to_spoken_tts_text("網頁版 ChatGPT 看")
    assert "Yamo" not in to_spoken_tts_text("寫成 YAML 設定檔")
    assert "十五 分鐘" not in to_spoken_tts_text("接下來這支 15 分鐘的實戰教學")
    assert "[K][L][AO1][D]点[EH1][M] [D][IY1]" in to_cosyvoice3_tts_text(to_spoken_tts_text("寫進 CLAUDE.md 檔案"))
    assert "[g][ān][j][ìng]" in to_cosyvoice3_tts_text("把個人隱私切乾淨")
    assert "浏览器" in to_qwen3_tts_glyphs("打開瀏覽器點按鈕")
    j = join_spoken_clauses_naturally(["想更進階還能搭", "design extract 核對色票", "或用 no VNC 在背景定時巡檢"])
    assert "還能搭design extract" in j and "色票，或用" in j
    # Ensure split Mandarin compounds heal without artificial commas
    assert "標準手機尺寸" in join_spoken_clauses_naturally(["再把視窗寬度拉成標準手", "機尺寸逐一檢查"], ["再把視窗寬度拉成標準手", "機尺寸逐一檢查"])
    assert "Console錯誤" in join_spoken_clauses_naturally(["抓出背後的 Console", "錯誤再直接修好"], ["抓出背後的 Console", "錯誤再直接修好"])
    assert replace_cjk_blanks("這支 十五 分鐘 Playwright MCP 實戰") == "這支十五分鐘Playwright MCP實戰"


def test_taiwanize_and_clauses():
    cl = split_into_clauses("首先，我們打開瀏覽器，把這段代碼放進服務器的數據庫裡，才不會做 A 壞 B。")
    joined = " ".join(cl)
    assert "程式碼" in joined and "伺服器" in joined and "資料庫" in joined
    assert all(len(c) >= 6 for c in cl)


def test_all_14_v3_layouts_render():
    tokens = DesignTokens()
    src = CrawledSource(source_id="S1", title="SEC 10-K NVDA", url="https://sec.gov", domain="sec.gov", published_date="2026-01")
    layouts = [
        "claude_chat_dialog",
        "app_squircles_strikethrough",
        "ecosystem_node_graph",
        "protagonist_app_flow",
        "agenda_four_steps",
        "concept_hero_split_3d",
        "feature_pill_matrix",
        "browser_ui_live_tour",
        "github_pr_checks_card",
        "before_after_workflow_card",
        "stocks_kpi_asymmetric",
        "stocks_big_statement",
        "stocks_four_pillars",
        "stocks_valuation_scenarios",
    ]
    beats = []
    for idx, lt in enumerate(layouts):
        beats.append(
            VisualBeat(
                beat_id=f"b_{idx}",
                chapter_index=2,
                total_chapters=7,
                chapter_title="架構拆解",
                layout_type=lt,  # type: ignore[arg-type]
                clauses=["第一句話", "第二句話", "第三句話"],
                spoken_clauses=["第一句話", "第二句話", "第三句話"],
                visual_title="測試標題",
                nodes=[
                    VisualNode(label="營收", sub="年增 114%", tag="高成長", metric="$1,305 億", icon="nvidia", trend="up"),
                    VisualNode(label="毛利率", sub="定價權極強", tag="護城河", metric="75.0%", icon="github", trend="up"),
                    VisualNode(label="現金流", sub="自由現金充沛", tag="穩健", metric="$641 億", icon="shield", trend="neutral"),
                ],
                source_ids=["S1"],
            )
        )
    sb = ShortBeatSpec(
        beat_id="sb_1",
        layout_type="short_shock_metric_hero",
        clauses=["第一句", "第二句"],
        spoken_clauses=["第一句", "第二句"],
        headline="精華重點",
        nodes=beats[0].nodes,
        source_ids=["S1"],
    )
    sc = EpisodeScript(
        episode_id="t_v3",
        title="V3 Test",
        thumbnail_line1="NVDA 財報",
        thumbnail_line2="三大護城河",
        category="us_stocks",
        avatar_mode=True,
        youtube_description_summary="desc",
        beats=beats,
        short_title="S #Shorts",
        short_hook_banner="NVDA",
        short_cta_target_title="V3 Test",
        short_beats=[sb],
    )
    for b in beats:
        doc, n_st = build_long_beat_html(sc, b, None, {"S1": src}, tokens)
        assert ('data-step="0"' in doc or 'data-typing="1"' in doc) and n_st == 3
    sdoc, sn = build_short_beat_html(sc, sb, None, None, {"S1": src}, tokens)
    assert 'data-step="0"' in sdoc and sn == 2


def test_expressive_prosody_and_7_voice_styles():
    # 1. Verify 7 real-human ICL voice styles & fused speaker embedding
    cloner = RickyHuangVoiceCloner()
    expected_styles = {"hook", "question", "warning", "excited", "explainer", "warm", "stocks"}
    assert expected_styles.issubset(set(cloner.ref_by_style.keys()))
    assert cloner.fused_spk_embedding is not None and len(cloner.fused_spk_embedding) >= 512

    # 2. Verify zero mid-phrase comma breaks & preserved expressive punctuation
    disp = [
        "每次微調版面都要瘋狂截圖貼給網頁版",
        "ChatGPT 看，光是來回描述按鈕歪掉",
        "手機版跑版就耗掉整個下午",
        "老實講這流程真的非常耗神",
    ]
    spok = [to_spoken_tts_text(c) for c in disp]
    rebuilt = reconstruct_expressive_spoken_text(spok, disp)
    assert "網頁版，ChatGPT" not in rebuilt
    assert "網頁版ChatGPT看" in rebuilt
    assert rebuilt.endswith("！")

    # 3. Verify rhetorical question detection vs indirect '明白為什麼'
    q_txt = reconstruct_expressive_spoken_text([], [], spoken_paragraph="但問題來了，為什麼這麼多人裝完還是卡關？千萬不要把個人密碼設定檔直接掛進去！")
    sents = split_expressive_sentences(q_txt)
    assert len(sents) == 2
    assert sents[0].endswith("？") and sents[1].endswith("！")
    assert infer_expressive_voice_style(sents[0]) == "question"
    assert infer_expressive_voice_style(sents[1]) == "warning"
    indirect = reconstruct_expressive_spoken_text([], [], spoken_paragraph="搞懂這兩個概念後，你就明白為什麼微軟官方會強調它又快又輕量。")
    assert "？" not in indirect


def test_reference_channel_pace_alignment():
    cloner = RickyHuangVoiceCloner()
    assert cloner.PACE_PROFILE_VERSION == "cosy3_native_v3"
    assert 1.14 <= cloner.LONG_BASE_SPEED <= 1.24
    assert cloner.SHORT_BASE_SPEED > cloner.LONG_BASE_SPEED

    sample_beat = {
        "clauses": [
            "接下來這支 15 分鐘的實戰教學",
            "我會先用最白話的比喻講懂底層原理",
            "再拿報名表單當真實案例一步步跑通",
        ],
        "chapter_index": 1,
        "layout_type": "agenda_four_steps",
        "voice_style": "hook",
    }
    st_l, spok_l, sents_l = cloner._build_expressive_sentence_plan(sample_beat, 7, is_short=False)
    st_s, _, sents_s = cloner._build_expressive_sentence_plan(sample_beat, 0, is_short=True)
    assert st_l == "hook" and st_s == "hook"
    assert all(1.12 <= s["speed"] <= 1.32 for s in sents_l)
    assert all(s["speed"] > sents_l[0]["speed"] - 0.02 for s in sents_s)
    assert all(s["pause_after"] <= 0.20 for s in sents_l)
    assert all(s["spoken_units"] > 0 and s["target_rate_range"] == [5.75, 6.95] for s in sents_l)
    assert count_spoken_syllable_units(spok_l) >= 38.0


def test_b850_master_first_and_agy_cli_guard():
    brand = load_channel_brand()
    assert brand.youtube_channel_id == "UC8mEStROskuQskzXVhCWDqA"
    assert brand.youtube_custom_url == "@rickyhuang-g9l"

    eps = load_cluster_endpoints()
    assert eps, "Cluster endpoints should not be empty"
    assert eps[0].priority == 1 and "b850" in eps[0].name
    assert all("mps" not in ep.name for ep in eps), f"Alan-Hub MPS must not be enabled by default: {eps}"

    models = resolve_agy_models()
    assert models[0] == "gemini-4-carbon-high"
    assert RickyHuangScriptwriter._model_has_effort_suffix("gemini-4-carbon-high") is True
    assert RickyHuangScriptwriter._model_has_effort_suffix("claude-sonnet-5-5-medium") is True
    assert RickyHuangScriptwriter._model_has_effort_suffix("gemini-4-carbon") is False
    assert RickyHuangScriptwriter._model_has_effort_suffix(None) is False


if __name__ == "__main__":
    test_ricky_huang_brand_rebrand()
    test_b850_master_first_and_agy_cli_guard()
    test_tts_phonetic_normalizer()
    test_expressive_prosody_and_7_voice_styles()
    test_reference_channel_pace_alignment()
    test_taiwanize_and_clauses()
    test_v6_lossless_clauses_and_numbers()
    test_v7_ai_scout_and_compound_word_clauses()
    test_all_14_v3_layouts_render()
    print("ALL_V7_UNIT_TESTS_PASSED")
