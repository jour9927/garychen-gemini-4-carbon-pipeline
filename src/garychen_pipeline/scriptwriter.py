from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from .config import (
    BeatLayoutType,
    CONFIGS_DIR,
    CrawledSource,
    EpisodeScript,
    OUTPUTS_DIR,
    PROJECT_ROOT,
    ShortBeatLayoutType,
    ShortBeatSpec,
    TopicCandidate,
    VisualBeat,
    VisualNode,
    load_channel_brand,
    load_seo_defaults,
)
from .seo import (
    build_seo_tags,
    clean_chapter_title,
    enrich_chapter_titles,
    extract_pinned_comment_question,
    fetch_youtube_suggest,
    infer_primary_keyword,
    optimize_long_title,
    optimize_short_title,
    select_seo_hashtags,
)
from .tts_normalizer import (
    infer_expressive_voice_style,
    reconstruct_expressive_spoken_text,
    to_spoken_tts_text,
)

# 8 Chapters x 8 VisualBeats = 64 High-Density Remotion Beats (~13.5-16.0 min, ~7.5s/beat!)
# Strictly at most ONE `github_pr_blast_radius` across the entire 64-beat episode!
TUTORIAL_CHAPTER_LAYOUT_MAP: list[list[BeatLayoutType]] = [
    ["app_squircles_strikethrough", "claude_chat_dialog", "slash_command_prompt_bar", "browser_ui_live_tour", "stocks_kpi_asymmetric", "before_after_workflow_card", "protagonist_app_flow", "agenda_four_steps"],
    ["ecosystem_node_graph", "code_editor_live_preview", "browser_ui_live_tour", "slash_command_prompt_bar", "second_level_thinking_crowd", "claude_chat_dialog", "stocks_four_pillars", "concept_hero_split_3d"],
    ["protagonist_app_flow", "claude_chat_dialog", "browser_ui_live_tour", "code_editor_live_preview", "before_after_workflow_card", "stocks_kpi_asymmetric", "slash_command_prompt_bar", "animated_growth_curve"],
    ["claude_chat_dialog", "code_editor_live_preview", "browser_ui_live_tour", "slash_command_prompt_bar", "ecosystem_node_graph", "protagonist_app_flow", "stocks_four_pillars", "before_after_workflow_card"],
    ["swarm_subagents_grid", "ecosystem_node_graph", "code_editor_live_preview", "browser_ui_live_tour", "claude_chat_dialog", "github_pr_blast_radius", "moat_shield_architecture", "slash_command_prompt_bar"],
    ["before_after_workflow_card", "animated_growth_curve", "stocks_kpi_asymmetric", "browser_ui_live_tour", "second_level_thinking_crowd", "ecosystem_node_graph", "stocks_four_pillars", "concept_hero_split_3d"],
    ["moat_shield_architecture", "claude_chat_dialog", "browser_ui_live_tour", "before_after_workflow_card", "code_editor_live_preview", "second_level_thinking_crowd", "stocks_kpi_asymmetric", "protagonist_app_flow"],
    ["stocks_four_pillars", "animated_growth_curve", "second_level_thinking_crowd", "before_after_workflow_card", "ecosystem_node_graph", "stocks_kpi_asymmetric", "concept_hero_split_3d", "stocks_big_statement"],
]

STOCKS_CHAPTER_LAYOUT_MAP: list[list[BeatLayoutType]] = [
    ["stocks_kpi_asymmetric", "animated_growth_curve", "browser_ui_live_tour", "second_level_thinking_crowd", "stocks_four_pillars", "before_after_workflow_card", "ecosystem_node_graph", "agenda_four_steps"],
    ["ecosystem_node_graph", "stocks_kpi_asymmetric", "operating_leverage_chart", "browser_ui_live_tour", "protagonist_app_flow", "stocks_four_pillars", "before_after_workflow_card", "concept_hero_split_3d"],
    ["animated_growth_curve", "stocks_kpi_asymmetric", "browser_ui_live_tour", "operating_leverage_chart", "second_level_thinking_crowd", "stocks_four_pillars", "before_after_workflow_card", "ecosystem_node_graph"],
    ["second_level_thinking_crowd", "stocks_kpi_asymmetric", "browser_ui_live_tour", "operating_leverage_chart", "before_after_workflow_card", "ecosystem_node_graph", "stocks_four_pillars", "animated_growth_curve"],
    ["moat_shield_architecture", "ecosystem_node_graph", "stocks_four_pillars", "browser_ui_live_tour", "before_after_workflow_card", "stocks_kpi_asymmetric", "second_level_thinking_crowd", "concept_hero_split_3d"],
    ["stocks_valuation_scenarios", "animated_growth_curve", "stocks_kpi_asymmetric", "operating_leverage_chart", "second_level_thinking_crowd", "before_after_workflow_card", "stocks_four_pillars", "stocks_big_statement"],
    ["moat_shield_architecture", "stocks_four_pillars", "browser_ui_live_tour", "stocks_kpi_asymmetric", "before_after_workflow_card", "ecosystem_node_graph", "second_level_thinking_crowd", "operating_leverage_chart"],
    ["stocks_kpi_asymmetric", "second_level_thinking_crowd", "animated_growth_curve", "stocks_four_pillars", "moat_shield_architecture", "before_after_workflow_card", "concept_hero_split_3d", "stocks_big_statement"],
]

SHORT_TUTORIAL_SEQUENCE: list[ShortBeatLayoutType] = [
    "short_squircles_hook",
    "short_live_typing_card",
    "short_browser_zoom_proof",
    "short_kpi_stack",
    "short_versus_stamp",
    "short_live_typing_card",
    "short_growth_curve",
    "short_second_level_crowd",
    "short_kpi_stack",
    "short_funnel_cta",
]

SHORT_STOCKS_SEQUENCE: list[ShortBeatLayoutType] = [
    "short_shock_metric_hero",
    "short_growth_curve",
    "short_browser_zoom_proof",
    "short_second_level_crowd",
    "short_kpi_stack",
    "short_versus_stamp",
    "short_growth_curve",
    "short_kpi_stack",
    "short_second_level_crowd",
    "short_funnel_cta",
]

# 5 genuinely distinct opening hook styles (visual Beat-1 + Shorts Beat-1 + verbal opening structure)
# Rotated automatically against recent episodes so no two videos ever share a cookie-cutter intro!
OPENING_HOOK_STYLES: dict[str, dict[str, Any]] = {
    "live_demo_first": {
        "label": "實機成品畫面直切（開門見山 Demo 開場）",
        "preferred_archetypes": ("agent_guide", "skill_workflow"),
        "long_ch1_layouts": [
            "browser_ui_live_tour",
            "stocks_kpi_asymmetric",
            "before_after_workflow_card",
            "code_editor_live_preview",
            "protagonist_app_flow",
            "claude_chat_dialog",
            "slash_command_prompt_bar",
            "agenda_four_steps",
        ],
        "short_sequence": [
            "short_browser_zoom_proof",
            "short_kpi_stack",
            "short_live_typing_card",
            "short_versus_stamp",
            "short_live_typing_card",
            "short_growth_curve",
            "short_second_level_crowd",
            "short_kpi_stack",
            "short_squircles_hook",
            "short_funnel_cta",
        ],
        "long_opening_instruction": (
            "【實機成品直切開場】：第 1 句直接帶觀眾看畫面上這個專案／工具跑出來的真實結果或官方介面（零鋪陳、不講閒聊故事），"
            "前兩段先展示「它能直接做到什麼過去很麻煩的事」與真實操作效果，再倒推介紹這個工具是什麼與本集實測重點。"
        ),
        "short_opening_instruction": (
            "第 1 幕直接描述畫面上正在發生的真實工具成果或介面操作（不要問『你還在…嗎』，直接講眼前這個東西怎麼運作）。"
        ),
    },
    "hard_metric_shock": {
        "label": "硬核實測數據反差（數字直球開場）",
        "preferred_archetypes": ("skill_workflow", "official_playbook", "agent_guide"),
        "long_ch1_layouts": [
            "stocks_kpi_asymmetric",
            "animated_growth_curve",
            "browser_ui_live_tour",
            "before_after_workflow_card",
            "code_editor_live_preview",
            "protagonist_app_flow",
            "slash_command_prompt_bar",
            "agenda_four_steps",
        ],
        "short_sequence": [
            "short_shock_metric_hero",
            "short_growth_curve",
            "short_browser_zoom_proof",
            "short_live_typing_card",
            "short_versus_stamp",
            "short_kpi_stack",
            "short_live_typing_card",
            "short_second_level_crowd",
            "short_kpi_stack",
            "short_funnel_cta",
        ],
        "long_opening_instruction": (
            "【硬核數據直球開場】：第 1 句直接丟出本集爬蟲查證到的具體數字（例如真實星標暴衝、省下的時間／Token 比例、或版本關鍵效能差距），"
            "立刻指出這個數字背後的真正含義，不鋪墊人設小劇場，直接用證據勾起好奇心。"
        ),
        "short_opening_instruction": (
            "第 1 幕直接用本集查證到的最驚人具體數字開場，一秒拉出反差（禁止套用『你有沒有遇過…』或『你還在…嗎』）。"
        ),
    },
    "before_after_disaster": {
        "label": "真實翻車現場直擊（事故對比開場）",
        "preferred_archetypes": ("vibe_fundamentals", "skill_workflow"),
        "long_ch1_layouts": [
            "before_after_workflow_card",
            "code_editor_live_preview",
            "browser_ui_live_tour",
            "stocks_kpi_asymmetric",
            "protagonist_app_flow",
            "claude_chat_dialog",
            "slash_command_prompt_bar",
            "agenda_four_steps",
        ],
        "short_sequence": [
            "short_versus_stamp",
            "short_live_typing_card",
            "short_browser_zoom_proof",
            "short_kpi_stack",
            "short_growth_curve",
            "short_live_typing_card",
            "short_second_level_crowd",
            "short_kpi_stack",
            "short_squircles_hook",
            "short_funnel_cta",
        ],
        "long_opening_instruction": (
            "【真實翻車現場直擊開場】：第 1 句直接切進一個跟本集技術主題高度專屬的具體出包瞬間（例如上線後帳單異常、資料漏存、改壞既有功能、權限裸奔），"
            "用具體的『舊做法出事 vs 正確機制兜底』對比抓住注意力，不要泛泛聊聊天機器人。"
        ),
        "short_opening_instruction": (
            "第 1 幕直接描繪一個跟本集主題專屬的具體上線翻車瞬間與反轉解法（不要用泛用問句）。"
        ),
    },
    "live_command_terminal": {
        "label": "終端機一行指令實戰（實作直切開場）",
        "preferred_archetypes": ("agent_guide", "skill_workflow", "vibe_fundamentals"),
        "long_ch1_layouts": [
            "code_editor_live_preview",
            "slash_command_prompt_bar",
            "browser_ui_live_tour",
            "before_after_workflow_card",
            "stocks_kpi_asymmetric",
            "protagonist_app_flow",
            "ecosystem_node_graph",
            "agenda_four_steps",
        ],
        "short_sequence": [
            "short_live_typing_card",
            "short_browser_zoom_proof",
            "short_versus_stamp",
            "short_kpi_stack",
            "short_growth_curve",
            "short_live_typing_card",
            "short_second_level_crowd",
            "short_kpi_stack",
            "short_squircles_hook",
            "short_funnel_cta",
        ],
        "long_opening_instruction": (
            "【終端機實作直切開場】：第 1 句直接亮出本集最核心的設定檔、指令或串接動作（例如一行啟動指令或設定檔關鍵欄位），"
            "講清楚把這一步接進專案後整個工作流立刻改變了什麼，讓觀眾先看到可落地的硬實力。"
        ),
        "short_opening_instruction": (
            "第 1 幕直接點出一個最關鍵的指令或設定動作與它省下的工作量，乾淨俐落。"
        ),
    },
    "paradigm_shift_contrast": {
        "label": "反直覺架構觀點（底層邏輯翻轉開場）",
        "preferred_archetypes": ("official_playbook", "vibe_fundamentals", "agent_guide"),
        "long_ch1_layouts": [
            "ecosystem_node_graph",
            "second_level_thinking_crowd",
            "browser_ui_live_tour",
            "app_squircles_strikethrough",
            "stocks_kpi_asymmetric",
            "before_after_workflow_card",
            "protagonist_app_flow",
            "agenda_four_steps",
        ],
        "short_sequence": [
            "short_second_level_crowd",
            "short_squircles_hook",
            "short_browser_zoom_proof",
            "short_live_typing_card",
            "short_kpi_stack",
            "short_versus_stamp",
            "short_growth_curve",
            "short_kpi_stack",
            "short_live_typing_card",
            "short_funnel_cta",
        ],
        "long_opening_instruction": (
            "【反直覺觀點開場】：第 1 句直接提出一個打破多數人預設假設的精準觀察（針對本集主題的底層架構盲點，而非泛談 AI 趨勢），"
            "說明為什麼大家花最多力氣優化的地方其實不是瓶頸，順勢引出本集主角怎麼從架構層解決問題。"
        ),
        "short_opening_instruction": (
            "第 1 幕直接丟出一句針對本集主題的反直覺核心判斷，立刻點破常見誤區。"
        ),
    },
}

_LAYOUT_TO_HOOK_KEY: dict[str, str] = {
    v["long_ch1_layouts"][0]: k for k, v in OPENING_HOOK_STYLES.items()
}


def _scan_recent_episode_openings(exclude_episode_id: str = "", limit: int = 3) -> tuple[list[str], list[str]]:
    """Inspects recent episodes in outputs/ so consecutive videos never reuse the same visual or verbal opening."""
    recent_styles: list[str] = []
    recent_first_lines: list[str] = []
    if not OUTPUTS_DIR.exists():
        return recent_styles, recent_first_lines
    script_files = sorted(
        OUTPUTS_DIR.glob("ricky_ep*/episode_script.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for sp in script_files:
        if exclude_episode_id and sp.parent.name == exclude_episode_id:
            continue
        try:
            d = json.loads(sp.read_text(encoding="utf-8"))
            beats = d.get("beats") or []
            if beats:
                lt0 = str(beats[0].get("layout_type") or "")
                hk = _LAYOUT_TO_HOOK_KEY.get(lt0, lt0)
                if hk:
                    recent_styles.append(hk)
                txt0 = str(beats[0].get("spoken_paragraph") or "，".join(beats[0].get("clauses") or []))[:48]
                if txt0:
                    recent_first_lines.append(txt0)
        except Exception:
            continue
        if len(recent_styles) >= limit:
            break
    return recent_styles, recent_first_lines


def select_opening_hook_style(
    topic: TopicCandidate,
    sources: list[CrawledSource],
    episode_id: str = "",
    hook_style_override: str | None = None,
) -> tuple[str, dict[str, Any], list[str]]:
    """Deterministically picks a fresh, topic-fitting opening style that avoids repeating the last 2-3 episodes."""
    recent_styles, recent_lines = _scan_recent_episode_openings(exclude_episode_id=episode_id, limit=3)
    if hook_style_override and hook_style_override in OPENING_HOOK_STYLES:
        return hook_style_override, OPENING_HOOK_STYLES[hook_style_override], recent_lines
    arch = getattr(topic, "archetype", "agent_guide") or "agent_guide"
    has_captures = any(s.screenshot_path or s.live_video_path for s in sources)
    has_cmds = any(s.code_or_commands for s in sources)
    has_metrics = any(s.metrics for s in sources)

    scored: list[tuple[float, str]] = []
    seed_h = int(hashlib.sha256(f"{episode_id}:{topic.topic_id}:{topic.title}".encode("utf-8")).hexdigest()[:8], 16)
    for idx, (k, spec) in enumerate(OPENING_HOOK_STYLES.items()):
        sc = 0.0
        if arch in spec["preferred_archetypes"]:
            sc += 1.0
        if k == "live_demo_first" and has_captures:
            sc += 0.55 if arch == "agent_guide" else 0.25
        elif k == "before_after_disaster" and arch == "vibe_fundamentals":
            sc += 0.65
        elif k == "paradigm_shift_contrast" and arch == "official_playbook":
            sc += 0.65
        elif k == "live_command_terminal" and has_cmds:
            sc += 0.45 if arch == "skill_workflow" else 0.20
        elif k == "hard_metric_shock" and has_metrics:
            sc += 0.45
        if k in recent_styles[:1]:
            sc -= 10.0
        elif k in recent_styles[:2]:
            sc -= 5.0
        elif k in recent_styles:
            sc -= 2.5
        # Deterministic topic rotation so distinct topics spread cleanly across all 5 styles
        sc += (((seed_h >> (idx * 3)) + idx * 37) % 150) / 100.0
        scored.append((sc, k))

    scored.sort(key=lambda t: t[0], reverse=True)
    chosen_key = scored[0][1]
    return chosen_key, OPENING_HOOK_STYLES[chosen_key], recent_lines

VALID_ICONS = {
    "sparkles", "github", "git", "terminal", "code", "globe", "cpu", "shield",
    "check", "database", "trending_up", "dollar", "layers", "zap", "lock", "users", "play",
    "claude", "anthropic", "openai", "chatgpt", "meta", "instagram", "threads", "facebook",
    "google", "gmail", "calendar", "maps", "youtube", "nvidia", "microsoft", "aws", "docker",
    "n8n", "zapier", "notion", "slack", "telegram", "discord", "python", "typescript",
    "vercel", "render", "cloudflare", "netflix", "apple", "x", "supabase", "postgresql",
    "robot", "cursor", "playwright",
}

TW_REPLACEMENTS = [
    ("代碼", "程式碼"), ("代码", "程式碼"), ("編程", "寫程式"), ("编程", "寫程式"),
    ("創建", "建立"), ("创建", "建立"), ("自托管", "自架部署"), ("自託管", "自架部署"),
    ("教程", "教學"), ("地址", "網址"), ("模版", "模板"), ("贡献", "貢獻"),
    ("之后", "之後"), ("以后", "以後"), ("背后", "背後"), ("軟件", "軟體"), ("软件", "軟體"),
    ("服務器", "伺服器"), ("服务器", "伺服器"), ("數據庫", "資料庫"), ("数据库", "資料庫"),
    ("默認", "預設"), ("默认", "預設"), ("調用", "呼叫"), ("调用", "呼叫"),
    ("項目", "專案"), ("项目", "專案"), ("視頻", "影片"), ("视频", "影片"),
    ("信息", "資訊"), ("優化", "最佳化"), ("支持", "支援"), ("存儲", "儲存"),
    ("小夥伴", "大家"), ("小伙伴", "大家"), ("玩轉", "實戰掌握"), ("不在話下", "直接搞定"),
    ("黑鯨", "Blackwell"), ("平臺", "平台"), ("后臺", "後台"), ("後臺", "後台"),
    ("錶單", "表單"), ("主控臺", "主控台"), ("控製臺", "主控台"), ("控制台", "主控台"),
    ("隻能", "只能"), ("隻要", "只要"), ("隻是", "只是"), ("隻有", "只有"), ("下，方", "下方"),
    ("裡麵", "裡面"), ("後麵", "後面"), ("前麵", "前面"), ("上麵", "上面"), ("下麵", "下面"),
    ("外麵", "外面"), ("頁麵", "頁面"), ("畫麵", "畫面"), ("介麵", "介面"), ("桌麵", "桌面"),
    ("不準碰", "不准碰"), ("超出了，螢幕", "超出了螢幕"),
]

# Anti-marketing-slop & anti-cookie-cutter-cliché replacements
SLOP_REPLACEMENTS = [
    ("價值連城", "非常關鍵"),
    ("黑科技", "核心設計"),
    ("狂掃", "累積超過"),
    ("吊打", "明顯勝過"),
    ("輾壓", "大幅領先"),
    ("封神", "非常成熟"),
    ("核彈級", "重量級"),
    ("顛覆認知", "打破舊習慣"),
    ("保證不會卡關", "能避開常見卡關"),
    ("老朋友主角 Ricky", "實際工作情境"),
    ("老朋友主角 Gary", "實際工作情境"),
    ("第二層思考", "更深一層的關鍵"),
    ("你有沒有遇過這種崩潰瞬間？", ""),
    ("你有沒有遇過這種崩潰瞬間", ""),
    ("我們團隊有個完全不寫程式的營運夥伴，", ""),
    ("我們團隊有個完全不寫程式的營運夥伴", "不少非技術背景的朋友"),
    ("我們團隊裡一位完全不寫程式的營運夥伴", "不少非技術背景的朋友"),
]

EDITORIAL_SCENES = [
    "two minimalist flat-illustrated software engineers collaborating beside a glowing cyan monitor in a dark #0D1321 studio",
    "minimalist dark-matte isometric engineering desk with glowing electric cyan workflow cards floating cleanly on #0D1321 background",
    "clean architectural dark glass vault protecting glowing cyan compute cores on #090E1A studio stage",
    "minimalist precision balance scale weighing a glowing cyan AI module against dark navy-slate blocks on #090E1A background",
]

# Compound Mandarin words that MUST NEVER be split across two subtitle/TTS clauses
_NO_SPLIT_WORDS = (
    "現在", "正在", "已經", "實在", "存在", "潛在", "內在", "外在", "在於", "在線",
    "絕對", "面對", "針對", "比對", "相對", "對比", "對手", "對於", "對話", "對齊", "對照",
    "把關", "把握", "手把手", "將近", "即將", "或者", "或許", "參與", "與其",
    "從來", "從容", "自從", "關於", "至於", "屬於", "由於", "等於", "於是",
    "為了", "除了", "了解", "目的", "的確", "有的", "真的", "是的",
    "前後", "背後", "最後", "以後", "之後", "然後", "後來", "後台", "後端", "後續",
    "目前", "以前", "之前", "提前", "前端", "前提", "同時", "平時", "當時", "隨時", "即時", "定時", "時間", "時候",
    "哪裡", "這裡", "那裡", "裡面", "心裡", "馬上", "線上", "以上", "上手", "上線", "基本上", "實際上", "本質上", "畫面上", "事實上",
    "一下", "底下", "以下", "下來", "下去", "其中", "中間", "集中", "國內", "內建", "內部", "內容",
    "以外", "另外", "額外", "外掛", "外部", "外包", "而且", "但是", "不過", "因為", "所以", "如果", "只要", "透過",
    "上下文", "工作坊", "報名頁", "報名表", "瀏覽器", "終端機", "資料庫", "伺服器", "主控台", "自動化", "工作流",
    "手機", "網站", "網頁", "頁面", "畫面", "介面", "桌面", "螢幕", "表單", "按鈕", "視窗", "欄位",
    "設定", "檔案", "專案", "電腦", "名單", "權限", "指令", "腳本", "套件", "下方", "上方",
)

ARCHETYPE_BLUEPRINT_GUIDES: dict[str, dict[str, Any]] = {
    "agent_guide": {
        "label": "主流 AI Agent / MCP 工具第一手實測與非技術人上手指南（對標頻道 57萬觀看《Codex 新手教學》與 43萬《Grok Bot 新手教學》）",
        "default_chapters": [
            "為什麼選它",
            "介面與運作原理",
            "從零安裝跑通",
            "四個必學基本功",
            "進階外掛自動化",
            "跟 Claude Code 比較",
            "新手必避三個坑",
            "五步上手清單",
        ],
        "chapter_directives": [
            "第 1 章：嚴格依本集指定的【開場鉤子風格】直接切入核心亮點或真實痛點（禁止套用固定閒聊開場或硬扯 ChatGPT），交代完本集路線後自然帶出『那我們直接開始』。",
            "第 2 章：介面與底層運作白話導覽——用一個專屬於本集工具的生活化原創比喻，讓技術小白也聽懂它背後怎麼讀資料、改東西與自我修正。",
            "第 3 章：進入貫穿全片的單一真實工作案例（上半場）——從環境準備、基礎設定到跑通第一個馬上有感的日常任務。",
            "第 4 章：貫穿案例（下半場）——駕馭任何 Agent 必懂的四個基本功（工作資料夾邊界、上下文 Context 餵法、權限控管、規則檔如 CLAUDE.md 或 AGENTS.md）。",
            "第 5 章：進階自動化組合技——怎麼搭配 Skills、外掛或定時排程（Routines），把每天重複的瑣事交給它在背景自動完成。",
            "第 6 章：生態位橫向對比與費用拆解——直接拿它跟 Claude Code、Codex、Grok Bot 比一比：各自強在哪？Token 與訂閱成本怎麼算？我自己日常怎麼分工搭配？",
            "第 7 章：我自己實測踩過、新手最容易犯的三個誤區與安全防線（例如權限一次全開、Context 塞太雜導致降智、關鍵動作沒設人工確認）。",
            "第 8 章：從『執行助理』變成『隨身家教』的五步行動清單、詢問觀眾平常使用 AI 程度的留言互動提問，以及 AI 實戰營 Skool 社群與招牌收尾。",
        ],
    },
    "skill_workflow": {
        "label": "大神開源 Skill / Agentic Workflow 工作流深度拆解（對標頻道 52萬觀看《/grill-me 拆解》與 9.5萬《pstack 深度拆解》）",
        "default_chapters": [
            "為什麼這套會紅",
            "先逼問規格再動工",
            "任務拆分實戰",
            "並行施工不改壞",
            "自動驗收與復盤",
            "跟其他工作流比較",
            "照搬常見三個錯",
            "一般人的升級清單",
        ],
        "chapter_directives": [
            "第 1 章：嚴格依本集指定的【開場鉤子風格】開門見山切入這個專案為什麼爆紅或解決了哪個具體工程瓶頸，說清楚今天怎麼拆解並接『那我們直接開始』。",
            "第 2 章：規劃階段拆解——為什麼動手前一定要先讀懂現有脈絡、甚至讓 AI 反過來拷問你把規格逼出來？用白話講透背後的設計哲學。",
            "第 3 章：用一個貫穿全片的具體專案案例示範——怎麼把規格書拆成有前後依賴關係、每一步都能馬上驗證的小任務（避免 AI 自己亂排順序）。",
            "第 4 章：實作階段拆解——如何利用獨立工作區（Worktree）或子代理（Subagents）並行推進，同時守住測試防線，不會改東壞西。",
            "第 5 章：驗收與復盤閉環——當 AI 產出越來越快，人類審核變成最大瓶頸，怎麼讓 AI 附上驗證證據並自動復盤省下冤枉 Token？",
            "第 6 章：橫向對比與混搭建議——拿這套工作流跟 Claude Code 原生用法、Codex 或其他熱門 Skill 放一起比，告訴觀眾哪個環節最值得直接搬走。",
            "第 7 章：新手直接照抄大神工作流最常踩的三個誤區（一開始把流程搞太重、規格跟舊程式碼打架、還沒建立驗證就開全自動）。",
            "第 8 章：爬上『AI 信任階梯』的漸進式行動清單、邀請觀眾留言分享自己目前卡在哪一步，以及 AI 實戰營 Skool 社群與招牌收尾。",
        ],
    },
    "vibe_fundamentals": {
        "label": "給非技術人員的 Vibe Coding 工程基本功補課（對標頻道 28萬觀看《Github 教學》、25萬《資安教學》與《CI/CD 一支影片看懂》）",
        "default_chapters": [
            "非技術人常卡這關",
            "一句白話看懂原理",
            "沒做這步會怎樣",
            "手把手接進專案",
            "自動把關怎麼運作",
            "常見工具方案比較",
            "上線前三個防呆點",
            "完整觀念地圖復盤",
        ],
        "chapter_directives": [
            "第 1 章：嚴格依本集指定的【開場鉤子風格】直接切進這個技術觀念沒搞懂時會發生的真實上線狀況，承諾用最白話方式一支影片講透，最後自然帶出『那我們直接開始』。",
            "第 2 章：徹底拿掉工程師黑話！用一個專屬於本集主題的超直覺日常生活原創比喻，三分鐘內讓完全沒寫過程式的人秒懂這個機制到底在負責什麼。",
            "第 3 章：建立一個貫穿全片的原創接地氣產品案例，對比『沒加這塊基本功』時會發生什麼真實災難。",
            "第 4 章：實戰串接教學——示範你根本不用背複雜指令，只要懂觀念，怎麼用精準的幾句話指揮 Claude Code 或 Codex 幫你把設定一次建好。",
            "第 5 章：進階協作流程——當你繼續往上疊新功能時，這套機制怎麼在背後自動幫你檢查與運作，讓你放心迭代。",
            "第 6 章：主流工具與免費額度橫向比較——新手現在該選哪一套服務最省事？跟現有 AI 開發工具怎麼搭配最順手？",
            "第 7 章：Vibe Coding 正式給別人用之前，絕對不能漏掉的三個安全與防呆檢查（API 金鑰保護、權限隔離、出錯一鍵退回）。",
            "第 8 章：幫觀眾在腦中拼好完整的 AI 開發觀念地圖、詢問大家下一個想補課的主題留言互動，以及 AI 實戰營 Skool 社群與招牌收尾。",
        ],
    },
    "official_playbook": {
        "label": "頂級實驗室官方指南／工程主管長文實戰轉譯（對標頻道 36萬觀看《Stanford AI 課》與 18萬《想把 AI 用得好，你得再瘋一點》）",
        "default_chapters": [
            "同樣月費為何差這麼多",
            "官方指南核心洞察",
            "把目標往上推一層",
            "給足專業判斷標準",
            "從單次問答變系統",
            "放進日常工具實測",
            "實踐常見三個盲點",
            "拉高認知行動清單",
        ],
        "chapter_directives": [
            "第 1 章：嚴格依本集指定的【開場鉤子風格】直接拋出官方長文中最反直覺的核心洞察或數據落差，說明這支影片怎麼幫你轉譯成實戰步驟，最後接『那我們直接開始』。",
            "第 2 章：濃縮官方團隊看到的第一手數據與核心框架，解釋為什麼舊時代『一問一答』的習慣正在限制 AI 的真正實力。",
            "第 3 章：第一個核心方法轉譯——搭配具體職場例子（如做季報或產品改版），示範怎麼多問幾次『然後呢』把交給 AI 的目標往上推一層。",
            "第 4 章：第二個核心方法轉譯——怎麼把你腦中的領域經驗與好壞標準寫進上下文，讓 AI 不再交出充滿塑膠味的平庸產出。",
            "第 5 章：第三個核心方法轉譯——如何把單次成功的對話沉澱成可重複呼叫的 Skill 與多步驟自動流程。",
            "第 6 章：放進真實工具鏈比一比——這套官方心法在 Claude Code、Codex 跟日常對話視窗裡，具體下指令的方式有什麼不同？",
            "第 7 章：把理論放回現實工作時最容易踩的三個坑（目標大到無法驗收、缺少客觀檢查點、把需要人類拍板的決策全丟給模型）。",
            "第 8 章：總結 AI 時代『野心與認知決定上限』的實踐清單、邀請觀眾留言分享最有感的一招，以及 AI 實戰營 Skool 社群與招牌收尾。",
        ],
    },
}

_ZH_DIGIT_VAL = {"零": 0, "〇": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _zh_small_to_num_str(zh: str) -> str:
    """Converts common Chinese spelled-out numbers (`六十五點五` -> `65.5`, `兩百` -> `200`) for crisp display subtitles."""
    if "點" in zh:
        left, right = zh.split("點", 1)
        l_str = _zh_small_to_num_str(left)
        r_str = "".join(str(_ZH_DIGIT_VAL.get(c, c)) for c in right)
        return f"{l_str}.{r_str}" if l_str.isdigit() and r_str.isdigit() else zh
    total = 0
    cur = 0
    unit_map = {"千": 1000, "百": 100, "十": 10}
    for ch in zh:
        if ch in _ZH_DIGIT_VAL:
            cur = _ZH_DIGIT_VAL[ch]
        elif ch in unit_map:
            u = unit_map[ch]
            total += (cur if cur > 0 else 1) * u
            cur = 0
        else:
            return zh
    total += cur
    return str(total) if total > 0 or zh in ("零", "〇") else zh


def normalize_visual_numbers(text: str) -> str:
    """Ensures visual on-screen subtitles keep crisp @garychenai Arabic numerals (`65.5%`, `$200`, `15.3 倍`)."""
    s = str(text or "")
    s = re.sub(
        r"百分之([零〇一二兩三四五六七八九十百點]+)",
        lambda m: f"{_zh_small_to_num_str(m.group(1))}%",
        s,
    )
    s = re.sub(
        r"([一二兩三四五六七八九十百]+點[零一二三四五六七八九]+)\s*倍",
        lambda m: f"{_zh_small_to_num_str(m.group(1))} 倍",
        s,
    )
    s = re.sub(
        r"([一二兩三四五六七八九十百千]+)\s*(?:美金|美元)",
        lambda m: f"${_zh_small_to_num_str(m.group(1))} 美金" if _zh_small_to_num_str(m.group(1)).isdigit() else m.group(0),
        s,
    )
    return s


DEFAULT_AGY_MODELS: tuple[str, ...] = (
    "gemini-4-neon-high",
    "gemini-4-neon-medium",
    "gemini-4-neon-xhigh",
    "gemini-4-hydrogen-high",
    "claude-sonnet-5-5-medium",
    "claude-opus-5-5-low",
)


def resolve_agy_cli() -> str | None:
    env_bin = os.environ.get("GC_AGY_BIN", "").strip()
    if env_bin and Path(env_bin).exists():
        return env_bin
    for p in (Path.home() / ".local/bin/agy", Path("/usr/local/bin/agy"), Path("/opt/homebrew/bin/agy")):
        if p.exists():
            return str(p)
    cand = shutil.which("agy")
    if cand and Path(cand).exists():
        return cand
    return None


def resolve_agy_models(explicit_model: str | None = None) -> list[str]:
    if explicit_model and explicit_model.strip():
        return [explicit_model.strip(), *[m for m in DEFAULT_AGY_MODELS if m != explicit_model.strip()]]
    env_models = os.environ.get("GC_AGY_MODELS", "").strip()
    if env_models:
        parsed = [m.strip() for m in env_models.split(",") if m.strip()]
        if parsed:
            return parsed
    env_single = os.environ.get("GC_AGY_MODEL", "").strip()
    if env_single:
        return [env_single, *[m for m in DEFAULT_AGY_MODELS if m != env_single]]
    return list(DEFAULT_AGY_MODELS)


def read_agy_account_summary() -> dict[str, str]:
    info: dict[str, str] = {"email": "", "auth_method": "", "version": ""}
    tok_p = Path.home() / ".gemini/antigravity-cli/antigravity-oauth-token"
    if tok_p.exists():
        try:
            d = json.loads(tok_p.read_text(encoding="utf-8", errors="ignore"))
            info["email"] = str(d.get("id_token_email") or "")
            info["auth_method"] = str(d.get("auth_method") or "")
        except Exception:
            pass
    if not info["email"]:
        ga_p = Path.home() / ".gemini/google_accounts.json"
        if ga_p.exists():
            try:
                d = json.loads(ga_p.read_text(encoding="utf-8", errors="ignore"))
                info["email"] = str(d.get("active") or "")
            except Exception:
                pass
    return info


def load_gemini_api_key() -> tuple[str, str]:
    env_file = PROJECT_ROOT / ".env"
    file_vars: dict[str, str] = {}
    if env_file.exists():
        for raw_ln in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            ln = raw_ln.strip()
            if not ln or ln.startswith("#") or "=" not in ln:
                continue
            k, v = ln.split("=", 1)
            file_vars[k.strip()] = v.strip().strip("\"'")

    cfg_json = CONFIGS_DIR / "gemini.json"
    if cfg_json.exists():
        try:
            jd = json.loads(cfg_json.read_text(encoding="utf-8"))
            if jd.get("api_key"):
                file_vars.setdefault("GEMINI_API_KEY", str(jd["api_key"]).strip())
            if jd.get("model"):
                file_vars.setdefault("GC_GEMINI_MODEL", str(jd["model"]).strip())
        except Exception:
            pass

    key = (
        os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or file_vars.get("GEMINI_API_KEY")
        or file_vars.get("GOOGLE_API_KEY")
        or ""
    ).strip()
    if key == "your_gemini_api_key_here":
        key = ""
    model = (os.environ.get("GC_GEMINI_MODEL") or file_vars.get("GC_GEMINI_MODEL") or "agy:gemini-4-neon").strip()
    return key, model


def taiwanize_text(text: str) -> str:
    out = str(text or "")
    try:
        from opencc import OpenCC
        out = OpenCC("s2tw").convert(out)
    except Exception:
        pass
    for src_w, dst_w in TW_REPLACEMENTS:
        out = out.replace(src_w, dst_w)
    return out


def _clean_unmatched_quotes(s: str) -> str:
    for op, cl in (("「", "」"), ("『", "』"), ("（", "）")):
        if s.count(op) != s.count(cl):
            s = s.replace(op, "").replace(cl, "")
    return s


def scrub_slop_phrases(text: str) -> str:
    s = taiwanize_text(text).strip()
    for bad_w, calm_w in SLOP_REPLACEMENTS:
        s = s.replace(bad_w, calm_w)
    s = re.sub(r"^(?:歡迎回到我的頻道|歡迎來到\s*(?:Ricky(?:\s*Huang)?|Gary(?:\s*Chen)?)\s*的頻道)[，,！!。]*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"[，,。！!]*\s*(?:走起|衝吧|話不多說馬上開始)[！!。]*$", "", s)
    return _clean_unmatched_quotes(s).strip(" ，,")


def smart_trim(text: str, max_units: float = 9.5) -> str:
    """For UI card labels ONLY (never used on spoken/subtitle clauses!)."""
    s = re.sub(r"\s+", " ", taiwanize_text(text)).strip(" 、，。/｜|-")
    tokens = re.findall(r"[A-Za-z0-9$%+./_#-]+|\s+|.", s)
    out: list[str] = []
    used = 0.0
    for tok in tokens:
        if tok.isspace():
            if out and used + 0.35 <= max_units:
                out.append(" ")
                used += 0.35
            continue
        w = sum(0.55 if c.isascii() else 1.0 for c in tok)
        if used + w > max_units and out:
            break
        out.append(tok)
        used += w
    res = "".join(out).strip(" 、，。/｜|-")
    res = re.sub(r"([A-Za-z0-9])\s+[\u4e00-\u9fff]$", r"\1", res)
    return _clean_unmatched_quotes(res)


def clean_ai_prompt(raw_prompt: str, entity: str, idx: int) -> str:
    p = str(raw_prompt or "").strip()
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", p))
    if not p or has_cjk or len(p) < 24:
        base = EDITORIAL_SCENES[idx % len(EDITORIAL_SCENES)]
        return f"{base}, conceptual editorial metaphor for {entity}, strictly no text or letters"
    return p


def space_pad_english(text: str) -> str:
    t = normalize_visual_numbers(taiwanize_text(text))
    t = re.sub(r"(\d)\s*[，,]\s*(分鐘|小時|秒|個|顆|則|萬|億|倍|步|種|套)", r"\1 \2", t)
    t = re.sub(r"(把\s*[A-Za-z0-9_.\-]+)\s*[，,]\s*(?=[\u4e00-\u9fff])", r"\1 ", t)
    t = re.sub(r"([\u4e00-\u9fff])([A-Za-z0-9$%+])", r"\1 \2", t)
    t = re.sub(r"([A-Za-z0-9%])([\u4e00-\u9fff])", r"\1 \2", t)
    t = re.sub(r"(\d)\s*/\s*月", r"\1/月", t)
    t = re.sub(r"\$(\d[\d,]*)\s*(?:到|至|-|–)\s*\$?(\d[\d,]*)\s*月\b", r"$\1–$\2/月", t)
    t = re.sub(r"\s+", " ", t).strip()
    return _clean_unmatched_quotes(t).rstrip("。.！!；;、，,")


def _vis_units(s: str) -> float:
    return sum(0.54 if c.isascii() else 1.0 for c in s)


def _is_safe_split_boundary(s: str, idx: int) -> bool:
    """Never split inside an ASCII word, number (`$141.99`), or compound Mandarin word (`現在`, `絕對`, `背後`)."""
    if idx <= 2 or idx >= len(s) - 2:
        return False
    prev_c, next_c = s[idx - 1], s[idx]
    if prev_c.isascii() and next_c.isascii() and not prev_c.isspace() and not next_c.isspace():
        return False
    # Never split on the space inside multi-word English product names (`Playwright MCP`, `Claude Code`)
    if prev_c == " " and idx >= 2 and s[idx - 2].isalnum() and s[idx - 2].isascii() and next_c.isalnum() and next_c.isascii():
        return False
    if next_c == " " and idx + 1 < len(s) and prev_c.isalnum() and prev_c.isascii() and s[idx + 1].isalnum() and s[idx + 1].isascii():
        return False
    if prev_c in "$+-#/「『（" or next_c in "%xX萬億兆」』）":
        return False
    # Guard compound Mandarin words so `現在` never splits into `現` + `在`
    win_lo = max(0, idx - 3)
    win_hi = min(len(s), idx + 3)
    sub = s[win_lo:win_hi]
    rel_idx = idx - win_lo
    for w in _NO_SPLIT_WORDS:
        start = 0
        while True:
            pos = sub.find(w, start)
            if pos == -1:
                break
            if pos < rel_idx < pos + len(w):
                return False
            start = pos + 1
    return True


def _split_long_clause_lossless(s: str, target_max: float = 21.5) -> list[str]:
    """
    100% lossless recursive semantic splitter:
    Splits long clauses ONLY at natural Mandarin discourse boundaries without EVER chopping words in half!
    """
    s = _clean_unmatched_quotes(s.strip(" 、：:"))
    if not s:
        return []
    if _vis_units(s) <= target_max:
        return [s]

    mid = len(s) // 2
    lo = max(4, mid - 9)
    hi = min(len(s) - 4, mid + 10)

    # Tier 1: True multi-char discourse conjunctions & explicit list punctuation ONLY
    tier1_markers = (
        "：", "、",
        "也就是說", "換句話說", "舉例來說", "比方說", "反過來看", "反過來想",
        "但是", "不過", "而且", "因為", "所以", "只要", "如果", "透過",
        "不僅", "甚至", "同時", "接著", "進而", "導致", "否則", "或是", "或者",
    )
    for kw in tier1_markers:
        best_p = -1
        best_dist = 999
        start_search = lo
        while True:
            p = s.find(kw, start_search, hi + len(kw))
            if p == -1:
                break
            split_at = p + (1 if kw in ("：", "、") else 0)
            if _is_safe_split_boundary(s, split_at) and abs(split_at - mid) < best_dist:
                best_p = split_at
                best_dist = abs(split_at - mid)
            start_search = p + 1
        if best_p != -1:
            left = s[:best_p].strip(" 、：:")
            right = s[best_p:].strip(" 、：:")
            if left and right:
                return _split_long_clause_lossless(left, target_max) + _split_long_clause_lossless(right, target_max)

    # Tier 2: Natural post-phrase pause boundaries (`之後`, `的時候`, `來說`, `裡面`, `的`, `了`, or CJK-ASCII space)
    candidates: list[tuple[int, int]] = []
    post_phrases = ("之後", "以後", "的時候", "來說", "裡面", "上面", "下來", "起來", "出來", "完成")
    for ph in post_phrases:
        pos = s.find(ph, max(2, lo - 2), min(len(s), hi + 3))
        if pos != -1:
            split_at = pos + len(ph)
            if _is_safe_split_boundary(s, split_at):
                candidates.append((abs(split_at - mid) - 2, split_at))

    for idx in range(lo, hi + 1):
        if not _is_safe_split_boundary(s, idx):
            continue
        prev_c = s[idx - 1]
        if prev_c in ("的", "了", "後", "前", "時", "裡", "上", "下", " ") or s[idx] == " ":
            candidates.append((abs(idx - mid), idx))
    if candidates:
        _, split_at = min(candidates, key=lambda t: t[0])
        left = s[:split_at].strip()
        right = s[split_at:].strip()
        if left and right:
            return _split_long_clause_lossless(left, target_max) + _split_long_clause_lossless(right, target_max)

    # Tier 3: Nearest compound-safe character boundary to midpoint (still 100% lossless!)
    for delta in range(0, len(s) // 2):
        for cand in (mid + delta, mid - delta):
            if _is_safe_split_boundary(s, cand):
                return _split_long_clause_lossless(s[:cand].strip(), target_max) + _split_long_clause_lossless(s[cand:].strip(), target_max)

    return [s]


def split_into_clauses(text: str, target_max: float = 21.5) -> list[str]:
    cleaned_src = scrub_slop_phrases(text)
    cleaned_src = re.sub(r"第[一二三四五六七八1-8]幕講[^，。！？；]+[，。；]?", "", cleaned_src)
    # Protect commas inside numbers like $2,300 or 122,033 before splitting!
    protected = re.sub(r"(?<=\d),(?=\d{3}\b)", "__NUMCOMMA__", cleaned_src)
    raw_parts = re.split(r"[。！？；!?\n]+|，|,", protected)

    pieces: list[str] = []
    for p in raw_parts:
        restored = _clean_unmatched_quotes(p.replace("__NUMCOMMA__", ",").strip(" 、：:"))
        s = space_pad_english(restored)
        if not s:
            continue
        pieces.extend(_split_long_clause_lossless(s, target_max=target_max))

    merged: list[str] = []
    carry = ""
    for seg in pieces:
        if carry:
            joiner = " " if (carry[-1].isascii() and seg[0].isascii()) else ""
            cand = f"{carry}{joiner}{seg}"
            if _vis_units(cand) <= target_max + 2.5:
                seg = cand
                carry = ""
            else:
                merged.append(carry.rstrip("，"))
                carry = ""
        cjk_equiv = sum(0.5 if c.isascii() else 1.0 for c in seg if not c.isspace())
        if cjk_equiv <= 6.2:
            carry = seg + ("，" if not seg.endswith("的") else "")
        else:
            merged.append(seg)
    if carry:
        tail = carry.rstrip("，")
        if merged and _vis_units(f"{merged[-1]}，{tail}") <= target_max + 3.0:
            merged[-1] = f"{merged[-1]}，{tail}" if not merged[-1].endswith("的") else f"{merged[-1]}{tail}"
        else:
            merged.append(tail)
    return [_clean_unmatched_quotes(c) for c in merged if c][:10]


def _ensure_numeric_metric(val: str, fallback_metrics: list[str], idx: int, ctx: str = "") -> str:
    v = taiwanize_text(str(val or "")).strip()
    if re.fullmatch(r"[\d,.]+", v) and ctx:
        m_ctx = re.search(r"(\$[\d,.]+\s*[億兆萬BMT]?|[\d,.]+%|[\d,.]+x)", ctx)
        if m_ctx:
            v = m_ctx.group(1)
        elif any(k in ctx for k in ("率", "成長", "省", "快")):
            v = f"{v}%"
    if v and re.search(r"[\d$%+xX億萬★]", v) and v not in ("無", "None", "N/A"):
        return v[:16]
    if fallback_metrics:
        return fallback_metrics[idx % len(fallback_metrics)][:16]
    return "100% 實戰"


class RickyHuangScriptwriter:
    """
    V7 Ricky Huang (@rickyhuang) Authentic AI-Practical Master Scriptwriter (`14–16 Min` / `64 VisualBeats`):
      - 100% benchmarked against proven high-retention `.zh-TW.vtt` transcripts (Codex, /grill-me, Grok Bot, Claude Code).
      - Stage 3A (Master Episode Blueprint): Establishes a single relatable real-world case study, vivid everyday metaphor,
        horizontal ecosystem comparison (vs Claude Code / Codex / ChatGPT), and dynamic 8-chapter outline tailored to the topic's archetype.
      - Stage 3B (2 Parallel Coherent Halves): Expands Ch 1..4 and Ch 5..8 using the shared Blueprint so examples and narrative threads
        connect seamlessly from opening hook to closing Skool / comment CTA, with zero hardcoded Selenium/DOM boilerplate!
      - Stage 3C (3 Parallel Scene Compilers): Compiles all 64 beats into Remotion `VisualBeat` specs without touching visual templates.
    """

    def __init__(self, agy_model: str | None = None):
        self.agy_bin = resolve_agy_cli()
        self.api_key, cfg_model = load_gemini_api_key()
        self.agy_model = (agy_model or os.environ.get("GC_AGY_MODEL", "")).strip()
        self.agy_models = resolve_agy_models(agy_model)
        self.last_used_model: str = self.agy_models[0] if self.agy_models else "gemini-4-neon-high"
        self._agy_model_cooldowns: dict[str, float] = {}
        self.gemini_model = cfg_model if not cfg_model.startswith("agy:") else "gemini-2.5-pro"
        self.sandbox_dir = PROJECT_ROOT / ".runtime/agy_sandbox"
        self.sandbox_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _model_has_effort_suffix(model_name: str | None) -> bool:
        if not model_name:
            return False
        low = model_name.strip().lower()
        return low.endswith(("-low", "-medium", "-high", "-xhigh"))

    def _call_agy_cli(self, system_prompt: str, user_prompt: str, effort: str = "medium", timeout_s: int = 230) -> str:
        if not self.agy_bin:
            raise RuntimeError("`agy` CLI binary not found.")
        combined = (
            f"【系統角色與嚴格輸出規範】\n{system_prompt}\n"
            "⚠️ 重要：請直接輸出最終純 JSON 內容，絕對不要呼叫任何工具、不要讀寫任何檔案、不要加前後寒暄解釋！\n\n"
            f"【任務內容】\n{user_prompt}"
        )
        now_ts = time.time()
        models_to_try: list[str | None] = [m for m in self.agy_models if now_ts >= self._agy_model_cooldowns.get(m, 0.0)]
        if not models_to_try:
            models_to_try = list(self.agy_models)
        models_to_try.append(None)

        env = os.environ.copy()
        local_bin = str(Path.home() / ".local/bin")
        if local_bin not in env.get("PATH", ""):
            env["PATH"] = f"{local_bin}:{env.get('PATH', '/usr/local/bin:/usr/bin:/bin')}"

        last_err = ""
        for mdl in models_to_try:
            max_attempts = 1 if mdl else 2
            for _attempt in range(max_attempts):
                cmd = [
                    self.agy_bin,
                    "--disable-slash-commands",
                    "--print-timeout",
                    f"{timeout_s - 10}s",
                ]
                if mdl:
                    cmd.extend(["--model", mdl])
                if effort and not self._model_has_effort_suffix(mdl):
                    cmd.extend(["--effort", effort])
                cmd.extend(["-p", combined])
                t0 = time.time()
                try:
                    r = subprocess.run(
                        cmd,
                        cwd=str(self.sandbox_dir),
                        env=env,
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=timeout_s,
                    )
                    out = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", (r.stdout or "")).strip()
                    err = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", (r.stderr or "")).strip()
                    if r.returncode == 0 and len(out) >= 20:
                        self.last_used_model = mdl or "agy:default"
                        print(
                            f"  [agy-gemini-v7] pass ok ({time.time() - t0:.1f}s, model={mdl or 'default'}, chars={len(out)})",
                            flush=True,
                        )
                        return out
                    last_err = (err or out or f"rc={r.returncode}")[:240]
                    if mdl and any(k in last_err for k in ("RESOURCE_EXHAUSTED", "quota", "429", "not recognized")):
                        self._agy_model_cooldowns[mdl] = time.time() + 1200.0
                        break
                except Exception as exc:
                    last_err = str(exc)[:240]
                time.sleep(0.8)
        raise RuntimeError(f"agy CLI Gemini generation failed: {last_err}")

    def _call_llm_raw(
        self,
        system_prompt: str,
        user_prompt: str,
        effort: str = "medium",
        json_mode: bool = False,
    ) -> str:
        if self.agy_bin:
            return self._call_agy_cli(system_prompt, user_prompt, effort=effort, timeout_s=240)
        if self.api_key:
            from google import genai
            from google.genai import types
            client = genai.Client(api_key=self.api_key)
            cfg = types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.42,
                max_output_tokens=8192,
                response_mime_type="application/json" if json_mode else "text/plain",
            )
            resp = client.models.generate_content(model=self.gemini_model, contents=user_prompt, config=cfg)
            return str(resp.text or "").strip()
        raise RuntimeError("Neither local `agy` CLI nor `GEMINI_API_KEY` is available (local Ollama is disabled).")

    def _call_llm_json(self, system_prompt: str, user_prompt: str, effort: str = "medium") -> dict[str, Any]:
        for attempt in range(3):
            raw = self._call_llm_raw(
                system_prompt,
                user_prompt + "\n\n請嚴格只輸出一個合法的純 JSON 物件（以 `{` 開頭、`}` 結尾，字串內引用請一律直接融合進句子或用單詞，不要使用未跳脫雙引號，不要加 markdown 說明）！",
                effort=effort,
                json_mode=True,
            )
            try:
                return self._extract_json(raw)
            except Exception as exc:
                if attempt == 2:
                    raise exc
        raise ValueError("Unreachable")

    @staticmethod
    def _extract_json(raw: str) -> dict[str, Any]:
        raw = raw.strip()
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
        s, e = raw.find("{"), raw.rfind("}")
        chunk = raw[s : e + 1] if (s >= 0 and e > s) else raw
        if s >= 0 and e > s:
            try:
                return json.loads(chunk, strict=False)
            except json.JSONDecodeError:
                chunk_fixed = re.sub(r",\s*([}\]])", r"\1", chunk)
                chunk_fixed = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", chunk_fixed)
                try:
                    return json.loads(chunk_fixed, strict=False)
                except json.JSONDecodeError:
                    pass
        import json_repair
        repaired = json_repair.loads(chunk)
        if isinstance(repaired, dict) and repaired:
            return repaired
        raise ValueError("No valid JSON object in Gemini output")

    @staticmethod
    def _genre_system_prompt() -> str:
        return (
            "你是台灣頂尖 AI Agent、Claude Code 與 Vibe Coding 實戰 YouTube 頻道「Ricky Huang (@rickyhuang)」本人主筆。\n"
            "請維持 Ricky 克制、有邏輯、重第一手實證與白話拆解的口語靈魂：\n"
            "1. 【第一人稱真實實測人設】：你每天高頻率混用 Claude Code、Codex 與各種開源工具，語氣像剛自己動手跑完一輪實測、坐在麥克風前跟朋友誠懇平實地聊觀察，絕不裝腔作勢。\n"
            "2. 【嚴禁罐頭套話與行銷號誇張詞（最高鐵律！）】：\n"
            "   - 絕對禁止使用『我們團隊有個完全不寫程式的營運夥伴…』『你有沒有遇過這種崩潰瞬間？』『老實講剛推出時我覺得還好，確實有點東西』『買了特斯拉只拿來聽廣播』『幫大腦裝上雙手雙腳』『你還在…嗎』這類萬用罐頭開場或重複梗！\n"
            "   - 絕對禁止每集都硬扯『網頁版 ChatGPT 一問一答』當開場稻草人，只有在真的需要生態對比（如第 6 章）或主題直接相關時才能自然提及！\n"
            "   - 絕對禁止出現『價值連城』『黑科技』『狂掃』『吊打』『輾壓』『封神』『保證不卡關』『老朋友主角 Ricky』『老朋友主角 Gary』『第二層思考』『走起』！\n"
            "3. 【對非技術人極度友善的原創白話轉譯】：提到技術名詞（如 MCP、Context、Worktree、Webhook、PR、Subagent、權限）時，針對該集主題現寫一個新鮮貼切的生活比喻，絕不重複套用舊比喻，也不堆砌生硬學術縮寫！\n"
            "4. 【生態位橫向對比】：在第 6 章客觀比較主角跟同類主流工具（如 Claude Code、Codex 或既有工具鏈）的定位差異、成本與日常分工搭配。\n"
            "5. 【自然轉場與招牌收尾】：第 1 章交代完路線後自然帶出『那我們直接開始！』；第 8 章尾聲拋一個跟本集主題緊密相關的留言互動提問，最後自然帶出 Skool 的 AI 實戰營社群並以『記得幫我按讚、訂閱加分享，這是我持續創作下去的動力，我們下次見！』收尾。\n"
            "6. 【真人呼吸與情緒起伏節奏（拒絕死板念稿！）】：寫出真人在麥克風前聊天的長短句反差，自然運用 `？`、`！`、`。` 情緒標點與實測停頓，嚴禁把每一段寫成工整平淡的百科說明文，也不要反覆複讀同一組口頭禪！\n"
            "7. 【字幕數字鐵律】：台詞中所有金額、星標數、時間、倍數、版本與英文專有名詞，一律保留清晰阿拉伯數字與英文（如 `$20`、`28 萬顆星`、`30 分鐘`、`Claude Code`、`Codex`、`MCP`、`CLAUDE.md`），不要把數字硬寫成國字！口語內不要唸 http 網址，且盡量不要使用『』括號。"
        )

    def _plan_episode_blueprint(
        self,
        topic: TopicCandidate,
        src_digest: list[dict[str, Any]],
        sys_prompt: str,
        hook_key: str,
        hook_spec: dict[str, Any],
        recent_openings: list[str],
    ) -> dict[str, Any]:
        arch_key = getattr(topic, "archetype", "agent_guide") or "agent_guide"
        guide = ARCHETYPE_BLUEPRINT_GUIDES.get(arch_key, ARCHETYPE_BLUEPRINT_GUIDES["agent_guide"])
        directives_txt = "\n".join(guide["chapter_directives"])
        avoid_txt = (
            "\n".join(f"  - 「{ln}…」" for ln in recent_openings)
            if recent_openings
            else "  - （無，但嚴禁套用任何『不寫程式的營運夥伴』或『你有沒有遇過崩潰瞬間』罐頭句）"
        )
        seo_cfg = load_seo_defaults()
        yt_suggests: list[str] = []
        if seo_cfg.get("enable_youtube_suggest", True) and topic.primary_entity:
            yt_suggests = fetch_youtube_suggest(topic.primary_entity, max_items=6)
        suggest_block = (
            f"台灣 YouTube 即時搜尋聯想詞（可自然融入標題、長尾關鍵字與章節）：{', '.join(yt_suggests)}\n"
            if yt_suggests
            else ""
        )

        bp_prompt = (
            f"候選主題：{topic.title}\n"
            f"核心主角：{topic.primary_entity}\n"
            f"選題切角：{topic.hook_angle}\n"
            f"影片母題類型：{guide['label']}\n"
            f"本集指定開場鉤子風格：【{hook_spec['label']}】\n"
            f"  → 開場指令：{hook_spec['long_opening_instruction']}\n"
            f"前幾集已用過的開頭（本集必須在視角、情境與句型上完全區隔！）：\n{avoid_txt}\n"
            f"{suggest_block}"
            f"公開查證事實摘要：\n{json.dumps(src_digest[:5], ensure_ascii=False, indent=2)}\n\n"
            "在正式撰寫 15 分鐘逐字稿前，請先以總編＋YouTube SEO 策略師身分規劃全片【單一貫穿藍圖 JSON】，確保前半部與後半部首尾呼應、並同時拉滿搜尋流量與點擊率：\n"
            "1. `title`：100% 符合 @rickyhuang 實戰風格的自然 SEO 標題（**嚴格控制在 18～34 字內**，**核心搜尋主詞務必出現在前 12 字內**，不要用『8.1 萬星』之類數字前綴把主關鍵字推到後面，星標數字留給封面與摘要；直白具體、拒絕促銷口號）。\n"
            "2. `thumbnail_line1` / `thumbnail_line2`：封面兩行大字（每行 4～7 字），**必須跟 `title` 互補、不可重複照抄標題字眼**（標題搶搜尋詞、封面製造反差／痛點／具體數字鉤子）！\n"
            "3. `primary_keyword` 與 `secondary_keywords`：定義 1 個核心搜尋主詞（如 `Headroom`、`Playwright MCP`、`Supabase`）以及 6～10 個台灣觀眾真正會在 YouTube 搜尋的中英混合長尾詞（如 `Claude Code 省 Token`、`MCP 安裝教學`）。\n"
            "4. `opening_hook_plan`：嚴格按照本集指定的【開場鉤子風格】設計前 30 秒（第 1～2 段）的專屬切入點，**必須在前 30 秒自然唸出主關鍵字至少一次**，並直接扣緊本集查證到的具體畫面、數據、指令或事故（絕不可寫『團隊不寫程式的營運夥伴』或『網頁版 ChatGPT』萬用開場）！\n"
            "5. `core_case_study`：設計 **1 個專屬於本集工具的原創真實工作案例**（禁止重複寫『50 人線下講座』或『整理每週客戶報表』！請從該工具真實最擅長的場景發想，例如電商對帳、客服工單分類、SaaS 改版驗收、開源 PR 審查、跨平台資料同步、內部知識庫權限控管等，寫清楚具體輸入與產出，貫穿第 3～5 章不換題）！\n"
            "6. `core_metaphor`：設計 **1 個專屬於本集機制的新鮮生活比喻**（用於第 2 章，禁止重複『特斯拉聽廣播』或『大腦配雙手雙腳』）。\n"
            "7. `ecosystem_comparison`：明確定義主角跟主流開發工具（如 Claude Code、Codex 或既有工具鏈）的定位差異與分工搭配方式（用於第 6 章）。\n"
            "8. `youtube_description_summary`：140～180 字原片風格白話資訊欄摘要，**前 60 字內必須自然出現主關鍵字與具體痛點**（作為 YouTube 搜尋摺疊前摘要），並交代帶你看哪幾個重點與最後跟誰比較。\n"
            "9. `hashtags`：精選 **5 個**高搜尋量精準標籤（前 3 個最重要，會顯示在 YouTube 影片標題上方：第 1 個為主角工具、第 2 個為核心生態如 `#ClaudeCode`、第 3 個為大類詞如 `#AIAgent` 或 `#VibeCoding`）。\n"
            "10. `pinned_comment_question`：1 句 20～55 字、緊扣本集主題的留言區互動問題（影片發佈後自動置頂衝互動率）。\n"
            f"11. 參考以下 8 章脈絡規劃精煉直白的章節短標題（每章 `chapter_title` 5～12 字，**絕不可加『第1章』『01』等編號前綴**；且至少 3 章要自然帶入主角工具名或具體技術關鍵字如『{topic.primary_entity} 安裝設定』『跟 Claude Code 對比』以搶 Google 關鍵片段搜尋）：\n{directives_txt}\n\n"
            "輸出純 JSON：\n"
            "{\n"
            '  "title": "主詞前置、18-34字的自然 SEO 標題",\n'
            '  "primary_keyword": "核心搜尋主詞",\n'
            '  "secondary_keywords": ["長尾關鍵字1", "長尾關鍵字2", "長尾關鍵字3", "長尾關鍵字4", "長尾關鍵字5", "長尾關鍵字6"],\n'
            '  "thumbnail_line1": "封面第一行大字(4-7字，與標題互補不重複)",\n'
            '  "thumbnail_line2": "封面第二行大字(4-7字，與標題互補不重複)",\n'
            '  "opening_hook_plan": "本集前30秒專屬開場切入設計(50-90字，含主關鍵字、對應指定鉤子風格、零萬用套話)",\n'
            '  "youtube_description_summary": "140-180字原片風格白話資訊欄摘要(前60字內含主關鍵字與痛點)",\n'
            '  "hashtags": ["#主角工具", "#ClaudeCode", "#AIAgent", "#VibeCoding", "#AI教學"],\n'
            '  "pinned_comment_question": "緊扣本集主題的留言區互動提問？",\n'
            '  "core_case_study": "專屬於本集工具的原創工作情境描述(60-100字)",\n'
            '  "core_metaphor": "新鮮貼切的一句話白話生活比喻(30-60字)",\n'
            '  "ecosystem_comparison": "與主流工具鏈的差異與搭配方式(50-90字)",\n'
            '  "chapters_plan": [\n'
            '    {"index": 1, "chapter_title": "5-12字直白含關鍵字章節名(無編號前綴)", "focus": "本章具體講什麼(40-70字)"}\n'
            "  ]\n"
            "}"
        )
        try:
            bp = self._call_llm_json(sys_prompt, bp_prompt, effort="low")
            if isinstance(bp.get("chapters_plan"), list) and len(bp["chapters_plan"]) >= 6:
                if yt_suggests:
                    bp.setdefault("secondary_keywords", [])
                    bp["secondary_keywords"] = list(dict.fromkeys([*(bp.get("secondary_keywords") or []), *yt_suggests]))
                return bp
        except Exception as exc:
            print(f"  [agy-gemini-v7] blueprint fallback ({exc})", flush=True)

        return {
            "title": topic.title,
            "primary_keyword": topic.primary_entity,
            "secondary_keywords": yt_suggests or [f"{topic.primary_entity} 教學", f"{topic.primary_entity} 實測", "Claude Code", "AI Agent 教學"],
            "thumbnail_line1": smart_trim(topic.primary_entity, 7.0),
            "thumbnail_line2": "實戰完整拆解",
            "opening_hook_plan": f"直接從 {topic.primary_entity} 最核心的實測結果與公開查證數據切入，先亮出解決前後的具體差異。",
            "youtube_description_summary": topic.hook_angle,
            "hashtags": ["#AIAgent", "#ClaudeCode", "#Codex", "#VibeCoding", "#AI教學"],
            "pinned_comment_question": f"你平常在使用 {topic.primary_entity} 或 AI Agent 時，最常卡在哪一個環節？歡迎在下方留言分享！",
            "core_case_study": f"把真實產品開發與營運流程中最耗時重複的環節交給 {topic.primary_entity} 串接執行，從原始輸入一路驗證到最終產出。",
            "core_metaphor": f"把 {topic.primary_entity} 想像成專門負責這段流程的自動化中繼站，讓你不用每次手動盯著每個細節。",
            "ecosystem_comparison": f"日常寫程式與改本地專案交給 Claude Code 或 Codex，而針對 {topic.primary_entity} 最擅長的特定場景與外部工具串接則交給它專門負責，兩邊分工最省 Token。",
            "chapters_plan": [
                {"index": i + 1, "chapter_title": guide["default_chapters"][i], "focus": guide["chapter_directives"][i]}
                for i in range(8)
            ],
        }

    def generate_episode_script(
        self,
        topic: TopicCandidate,
        sources: list[CrawledSource],
        episode_id: str,
        num_chapters: int = 8,
        hook_style_override: str | None = None,
    ) -> EpisodeScript:
        num_chapters = 8
        beats_per_chap = 8  # 64 high-density Remotion beats (~14–16 minutes, ~7.5s/beat!)

        src_digest = [
            {
                "source_id": s.source_id,
                "type": s.source_type,
                "domain": s.domain,
                "title": s.title,
                "date": s.published_date,
                "metrics": s.metrics[:6],
                "facts": s.key_facts[:6],
                "commands": s.code_or_commands[:6],
                "prs": s.pr_or_issue_items[:5],
            }
            for s in sources[:8]
        ]
        all_real_metrics: list[str] = []
        all_screenshots: list[tuple[str, str]] = []
        all_live_videos: list[tuple[str, str]] = []
        for s in sources:
            for m in s.metrics:
                if re.search(r"[\d$%+xX億萬★]", m) and m not in all_real_metrics:
                    all_real_metrics.append(m)
            if s.live_video_path and (Path(s.live_video_path).exists() or str(s.live_video_path).startswith("/content/")):
                all_live_videos.append((s.source_id, s.live_video_path))
            if s.screenshot_path:
                all_screenshots.append((s.source_id, s.screenshot_path))
            for ex_p in s.extra_screenshots:
                all_screenshots.append((s.source_id, ex_p))

        sys_prompt = self._genre_system_prompt()
        arch_key = getattr(topic, "archetype", "agent_guide") or "agent_guide"
        guide = ARCHETYPE_BLUEPRINT_GUIDES.get(arch_key, ARCHETYPE_BLUEPRINT_GUIDES["agent_guide"])
        hook_key, hook_spec, recent_openings = select_opening_hook_style(
            topic, sources, episode_id=episode_id, hook_style_override=hook_style_override
        )
        print(
            f"  [opening-style] {episode_id}: hook={hook_key} ({hook_spec['label']}) | "
            f"long_beat01={hook_spec['long_ch1_layouts'][0]} | short_beat01={hook_spec['short_sequence'][0]}",
            flush=True,
        )
        blueprint = self._plan_episode_blueprint(
            topic,
            src_digest,
            sys_prompt,
            hook_key=hook_key,
            hook_spec=hook_spec,
            recent_openings=recent_openings,
        )

        raw_plan = list(blueprint.get("chapters_plan") or [])
        while len(raw_plan) < 8:
            idx = len(raw_plan)
            raw_plan.append(
                {
                    "index": idx + 1,
                    "chapter_title": guide["default_chapters"][idx],
                    "focus": guide["chapter_directives"][idx],
                }
            )
        raw_plan = raw_plan[:8]

        shared_spine = (
            f"【全片統一總編藍圖（前後半部必須 100% 連貫呼應！）】\n"
            f"- 定稿標題：{blueprint.get('title') or topic.title}\n"
            f"- 核心主角：{topic.primary_entity}\n"
            f"- 本集指定開場鉤子風格：【{hook_spec['label']}】\n"
            f"- 前 30 秒專屬開場規劃：{blueprint.get('opening_hook_plan') or hook_spec['long_opening_instruction']}\n"
            f"- 第 2 章原創白話生活比喻：{blueprint.get('core_metaphor')}\n"
            f"- 貫穿全片的原創真實工作案例：{blueprint.get('core_case_study')}\n"
            f"- 第 6 章生態位橫向對比：{blueprint.get('ecosystem_comparison')}\n"
            f"- 全片 8 章完整路線：\n"
            + "\n".join(f"  第 {i+1} 章《{c.get('chapter_title')}》：{c.get('focus')}" for i, c in enumerate(raw_plan))
        )

        def _write_part1() -> dict[str, Any]:
            pk_hint = str(blueprint.get("primary_keyword") or topic.primary_entity or "").strip()
            p1 = (
                f"{shared_spine}\n\n"
                f"公開查證資料：\n{json.dumps(src_digest[:6], ensure_ascii=False, indent=2)}\n\n"
                "請根據上方【全片統一總編藍圖】，撰寫本集 15 分鐘長片的 **前半部（第 1～4 章）** 逐字稿 JSON：\n"
                "- 每個章節必須包含 **8 段 (`paragraphs`) 層層推進、像真人在麥克風前自然分享的台灣口語逐字稿**（前半部共 **32 段**）！\n"
                "- **每段必填 88～115 個字**（混合短促反問／感嘆短句與白話拆解句，務必保留明確的 `？`、`！`、`。` 情緒標點，保留阿拉伯數字與英文專有名詞，不要用『』引號）！\n"
                f"- **第 1 章開場鐵律（必須跟上集完全不同！）**：{hook_spec['long_opening_instruction']}\n"
                f"  ⚠️ 第 1～2 段（前 30 秒）口播內必須自然唸出核心關鍵字「{pk_hint}」至少一次，以強化 YouTube 字幕與標題語意一致！\n"
                "  ⚠️ 絕對禁止寫『我們團隊有個完全不寫程式的營運夥伴…』『你有沒有遇過這種崩潰瞬間？』『老實講剛推出時我覺得還好』，也不要強行拿網頁版 ChatGPT 當第 1 段稻草人！第 1 章第 8 段交代完本集路線並自然接一句『那我們直接開始』。\n"
                "- 章節標題 `chapter_title` 嚴禁包含『第1章』『01』等編號前綴。\n"
                "- 第 2 章善用藍圖裡的【原創白話生活比喻】把底層運作講到非技術人員也秒懂；第 3、4 章進入【貫穿全片的原創真實工作案例】手把手推進！\n"
                "輸出純 JSON：\n"
                "{\n"
                '  "chapters": [\n'
                '    {"index": 1, "chapter_title": "不含編號前綴的章節名", "paragraphs": ["第1段92-115字...", "第2段...", "第3段...", "第4段...", "第5段...", "第6段...", "第7段...", "第8段..."]}\n'
                "  ]\n"
                "}"
            )
            return self._call_llm_json(sys_prompt, p1, effort="medium")

        def _write_part2() -> dict[str, Any]:
            p2 = (
                f"{shared_spine}\n\n"
                f"公開查證資料：\n{json.dumps(src_digest[:6], ensure_ascii=False, indent=2)}\n\n"
                "請無縫接續前半部的同一個【貫穿案例】與語氣，撰寫本集 **後半部（第 5～8 章）＋對應 10 幕推流 Shorts** JSON：\n"
                "- 第 5、6、7、8 章每章必須包含 **8 段 (`paragraphs`) 層層遞進、絕不與前半部重複的自然台灣口語逐字稿**（後半部共 **32 段**，每段 **88～115 個字**，務必善用短句反問 `？`、避坑強調 `！` 與句號 `。` 營造真人抑揚頓挫，保留阿拉伯數字與英文名詞，不要用『』引號）！\n"
                "- 章節標題 `chapter_title` 嚴禁包含『第5章』『05』等編號前綴。\n"
                "- 第 5 章延續同一個工作案例講進階自動化／並行分工與驗收；第 6 章具體對比 **Claude Code、Codex 與既有工具鏈** 的定位差異、費用與我自己的日常搭配方式；第 7 章拆解新手實戰最常踩的三個誤區與安全設定。\n"
                "- 第 8 章前 6 段整理一般人明天就能照著走的行動清單與真實心得；**第 7 段拋出一個跟本集主題相關的具體問題邀請觀眾留言互動**；**第 8 段自然帶出 AI 實戰營 Skool 社群與原片招牌收尾（『這是我持續創作下去的動力，我們下次見』）**！\n"
                f"- 同時附上 **10 幕對應推流 Shorts (`short_beats`)**，每幕 `narration` **26～35 字**（精準控制在 55 秒內）；**Shorts 第 1 幕規則**：{hook_spec['short_opening_instruction']} 第 10 幕引導點擊左下角關聯影片看完整 15 分鐘拆解！\n"
                "- 同時產出 `short_description`（60～110 字白話精華摘要，自然含主關鍵字）與 `short_hashtags`（3～4 個精準主題標籤）。\n"
                "輸出純 JSON：\n"
                "{\n"
                '  "chapters": [\n'
                '    {"index": 5, "chapter_title": "不含編號前綴的章節名", "paragraphs": ["第1段92-115字...", "第2段...", "第3段...", "第4段...", "第5段...", "第6段...", "第7段...", "第8段..."]}\n'
                "  ],\n"
                '  "short_title": "自然高張力短片標題(40字內) #Shorts",\n'
                '  "short_description": "60-110字含主關鍵字的 Shorts 精華摘要",\n'
                '  "short_hashtags": ["#主角工具", "#ClaudeCode", "#AIAgent"],\n'
                '  "short_hook_banner": "6字內頂部標籤",\n'
                '  "short_beats": [\n'
                '    {"narration": "26-35字自然口語", "headline": "10字內標題", "sub_caption": "18字內副標", "highlight_badge": "關鍵標籤", "nodes": [{"label": "8字內名詞", "sub": "16字內白話說明", "tag": "標籤", "icon": "claude"}]}\n'
                "  ]\n"
                "}"
            )
            return self._call_llm_json(sys_prompt, p2, effort="medium")

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut1 = pool.submit(_write_part1)
            fut2 = pool.submit(_write_part2)
            doc_p1 = fut1.result()
            doc_p2 = fut2.result()

        raw_chaps = list(doc_p1.get("chapters") or [])[:4] + list(doc_p2.get("chapters") or [])[:4]
        default_titles = guide["default_chapters"]
        while len(raw_chaps) < 8:
            idx = len(raw_chaps)
            raw_chaps.append(
                {
                    "index": idx + 1,
                    "chapter_title": str(raw_plan[idx].get("chapter_title") or default_titles[idx]),
                    "paragraphs": [],
                }
            )

        raw_pk = str(blueprint.get("primary_keyword") or topic.primary_entity or "").strip()
        summary_for_seo = scrub_slop_phrases(str(blueprint.get("youtube_description_summary") or topic.hook_angle))
        primary_kw = infer_primary_keyword(
            str(blueprint.get("title") or topic.title),
            primary_entity=raw_pk,
            summary=summary_for_seo,
            hashtags=blueprint.get("hashtags") or [],
        )
        raw_ch_titles = [
            clean_chapter_title(taiwanize_text(str(c.get("chapter_title") or raw_plan[i].get("chapter_title") or default_titles[i])))
            for i, c in enumerate(raw_chaps[:8])
        ]
        all_chapter_titles = [
            t[:18]
            for t in enrich_chapter_titles(raw_ch_titles, primary_keyword=primary_kw, summary=summary_for_seo)
        ]
        pipeline_bar_labels = [t[:10] for t in all_chapter_titles[1:6]]
        layout_grid = [list(hook_spec["long_ch1_layouts"]), *TUTORIAL_CHAPTER_LAYOUT_MAP[1:]]

        flat_items: list[dict[str, Any]] = []
        for ch_pos, c_obj in enumerate(raw_chaps[:8]):
            paras = [scrub_slop_phrases(str(p)) for p in (c_obj.get("paragraphs") or []) if len(scrub_slop_phrases(str(p))) >= 24]
            while len(paras) < beats_per_chap:
                s_ref = sources[(ch_pos + len(paras)) % max(1, len(sources))] if sources else None
                f_ref = s_ref.key_facts[len(paras) % len(s_ref.key_facts)] if (s_ref and s_ref.key_facts) else topic.why_now
                paras.append(
                    scrub_slop_phrases(
                        f"接著我們實際看一下官方文件與實測裡的關鍵細節，{f_ref}，你可以把它簡單理解成讓整套工作流穩定跑起來的重要基礎。"
                    )
                )
            paras = paras[:beats_per_chap]

            if ch_pos == 7:
                last_p = paras[-1]
                if "持續創作" not in last_p and "實戰營" not in last_p and "Skool" not in last_p:
                    paras[-1] = (
                        "感謝你看到這邊，如果現在鋪天蓋地的 AI 資訊讓你覺得有點 overwhelming，我有經營一個 AI 實戰營的 Skool 社群，"
                        "這支影片整理好的完整文章跟提示詞模板都會放在下方資訊欄，喜歡的話記得幫我按讚、訂閱加分享，這是我持續創作下去的動力，我們下次見"
                    )

            for b_i in range(beats_per_chap):
                flat_items.append(
                    {
                        "global_idx": len(flat_items),
                        "chapter_index": ch_pos + 1,
                        "chapter_title": all_chapter_titles[ch_pos],
                        "beat_in_chap": b_i,
                        "layout_type": layout_grid[ch_pos][b_i],
                        "paragraph": paras[b_i],
                    }
                )

        # Stage 3C: Parallel 3-Way Gemini Scene Choreographer across all 64 beats!
        def _compile_batch(batch_slice: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
            p_lines = [
                f"[{it['global_idx']}] 章節={it['chapter_title']} | 版型={it['layout_type']} | 台詞={it['paragraph']}"
                for it in batch_slice
            ]
            c_prompt = (
                "請將以下每一段定稿台詞編譯為高密度 Remotion 視覺分鏡卡片 JSON！\n"
                "⚠️ 排版鐵律：\n"
                "1. 每個 `nodes[j].label` 必須 **精簡在 4～8 個中文字以內**（絕對不可超過 8.5 字，避免折行）！\n"
                "2. `nodes` 必填 3～4 個與該段台詞完全對應的具體功能名詞、工具名稱（如 Claude Code、Codex、MCP）或實戰步驟，嚴禁填『重點一』等空話！\n"
                f"3. 可選 `icon`：{sorted(VALID_ICONS)}\n"
                f"4. 查證來源摘要：{json.dumps(src_digest[:5], ensure_ascii=False)}\n\n"
                + "\n".join(p_lines)
                + "\n\n輸出 JSON 格式：\n"
                "{\n"
                '  "compiled": [\n'
                '    {\n'
                '      "global_idx": 0,\n'
                '      "visual_title": "6-12字精準畫面主標",\n'
                '      "visual_subtitle": "10-20字白話副標",\n'
                '      "badge_text": "實戰重點或真實數據標籤",\n'
                '      "callout_title": "4-8字結論標籤",\n'
                '      "callout_body": "14-26字直白結論",\n'
                '      "code_lines": ["真實終端機指令或設定範例"],\n'
                '      "source_ids": ["S1"],\n'
                '      "nodes": [\n'
                '        {"label": "4-8字名詞", "sub": "10-18字白話說明", "tag": "短標籤", "metric": "真實數據或步驟標籤", "icon": "claude", "trend": "up"}\n'
                '      ]\n'
                '    }\n'
                '  ]\n'
                "}"
            )
            try:
                res = self._call_llm_json(sys_prompt, c_prompt, effort="low")
                return {int(x["global_idx"]): x for x in (res.get("compiled") or []) if isinstance(x, dict) and "global_idx" in x}
            except Exception as exc:
                print(f"  [agy-gemini-v7] batch compile fallback ({exc})", flush=True)
                return {}

        c1, c2 = 22, 43
        with ThreadPoolExecutor(max_workers=3) as pool:
            fa = pool.submit(_compile_batch, flat_items[:c1])
            fb = pool.submit(_compile_batch, flat_items[c1:c2])
            fc = pool.submit(_compile_batch, flat_items[c2:])
            compiled_map = {**fa.result(), **fb.result(), **fc.result()}

        valid_sids = {s.source_id for s in sources} or {"S1"}
        cam_presets = [
            [0.38, 0.30, 1.32],
            [0.54, 0.46, 1.35],
            [0.44, 0.58, 1.28],
            [0.34, 0.40, 1.34],
            [0.58, 0.32, 1.30],
        ]
        scr_cursor = 0
        vid_cursor = 0
        all_beats: list[VisualBeat] = []

        for item in flat_items:
            g_idx = item["global_idx"]
            c_idx = item["chapter_index"]
            c_title = item["chapter_title"]
            b_idx = item["beat_in_chap"]
            lt: BeatLayoutType = item["layout_type"]
            para = item["paragraph"]
            rb = compiled_map.get(g_idx, {})

            clauses = split_into_clauses(para, target_max=21.5)
            if len(clauses) < 2:
                clauses = _split_long_clause_lossless(space_pad_english(para), target_max=18.0)
                if len(clauses) < 2:
                    clauses = [clauses[0] if clauses else c_title, space_pad_english(c_title)]
            spoken_clauses = [to_spoken_tts_text(c) for c in clauses]
            spoken_para = reconstruct_expressive_spoken_text(spoken_clauses, clauses, spoken_paragraph=para)

            v_nodes: list[VisualNode] = []
            for n_i, nd in enumerate((rb.get("nodes") or [])[:4]):
                if isinstance(nd, dict) and nd.get("label"):
                    ic = str(nd.get("icon") or "sparkles").lower()
                    if ic not in VALID_ICONS:
                        ic = "claude" if "claude" in str(nd.get("label", "")).lower() else "robot"
                    tr = str(nd.get("trend") or "neutral").lower()
                    if tr not in ("up", "down", "neutral"):
                        tr = "neutral"
                    raw_tag = taiwanize_text(str(nd.get("tag") or "")).strip()
                    if raw_tag in ("無", "无", "None", "none", "N/A", "-"):
                        raw_tag = ""
                    raw_metric = _ensure_numeric_metric(
                        str(nd.get("metric") or raw_tag),
                        all_real_metrics,
                        g_idx + n_i,
                        ctx=f"{nd.get('label', '')} {nd.get('sub', '')}",
                    )
                    v_nodes.append(
                        VisualNode(
                            label=smart_trim(str(nd["label"]), 8.5),
                            sub=smart_trim(str(nd.get("sub") or clauses[min(n_i, len(clauses) - 1)]), 17.5),
                            tag=smart_trim(raw_tag, 8.5),
                            metric=raw_metric,
                            icon=ic,
                            trend=tr,  # type: ignore[arg-type]
                        )
                    )

            if lt == "agenda_four_steps":
                v_nodes = [
                    VisualNode(
                        label=smart_trim(all_chapter_titles[i + 1], 8.0),
                        sub=smart_trim(flat_items[(i + 1) * beats_per_chap]["paragraph"], 16.0),
                        tag=f"0{i+1}",
                        metric=f"0{i+1}",
                        icon=["layers", "users", "terminal", "robot"][i % 4],
                    )
                    for i in range(4)
                ]
            else:
                while len(v_nodes) < 3:
                    k = len(v_nodes)
                    src_k = sources[(c_idx + k) % max(1, len(sources))] if sources else None
                    cl_k = clauses[min(k, len(clauses) - 1)]
                    m_k = (
                        src_k.metrics[k % len(src_k.metrics)]
                        if (src_k and src_k.metrics)
                        else (all_real_metrics[k % len(all_real_metrics)] if all_real_metrics else f"Step 0{k+1}")
                    )
                    lbl_k = smart_trim(cl_k.split("，")[0], 8.0) or (src_k.domain if src_k else topic.primary_entity)
                    v_nodes.append(
                        VisualNode(
                            label=lbl_k,
                            sub=smart_trim(cl_k, 17.0),
                            tag=smart_trim(m_k, 8.5),
                            metric=_ensure_numeric_metric(m_k, all_real_metrics, k, ctx=cl_k),
                            icon=("claude" if k == 0 else "robot"),
                            trend="up" if k == 0 else "neutral",
                        )
                    )

            sids = [s for s in (rb.get("source_ids") or []) if s in valid_sids]
            scr_override = ""
            vid_override = ""
            cam_foc = cam_presets[g_idx % len(cam_presets)]
            if lt == "browser_ui_live_tour":
                if all_live_videos and vid_cursor < len(all_live_videos) * 2 and (scr_cursor % 2 == 0):
                    chosen_sid, chosen_vid = all_live_videos[vid_cursor % len(all_live_videos)]
                    vid_cursor += 1
                    sids = [chosen_sid]
                    vid_override = chosen_vid
                if all_screenshots:
                    chosen_sid, chosen_png = all_screenshots[scr_cursor % len(all_screenshots)]
                    scr_cursor += 1
                    if not vid_override:
                        sids = [chosen_sid]
                    scr_override = chosen_png
            elif not sids and sources:
                sids = [sources[(c_idx - 1 + b_idx) % len(sources)].source_id]

            if b_idx == 0:
                sfx = "whoosh"
            elif lt in ("claude_chat_dialog", "slash_command_prompt_bar", "code_editor_live_preview"):
                sfx = "typing"
            elif lt == "browser_ui_live_tour":
                sfx = "click"
            elif lt in ("before_after_workflow_card", "second_level_thinking_crowd"):
                sfx = "stamp"
            else:
                sfx = "thock"

            v_style = infer_expressive_voice_style(
                para,
                chapter_index=c_idx,
                beat_in_chap=b_idx,
                layout_type=lt,
                fallback_style="explainer",
            )

            code_lns = [str(x)[:64] for x in (rb.get("code_lines") or []) if str(x).strip()][:4]
            if not code_lns and sources and sources[0].code_or_commands:
                off = (g_idx * 2) % max(1, len(sources[0].code_or_commands))
                code_lns = (sources[0].code_or_commands[off:] + sources[0].code_or_commands[:off])[:3]

            raw_bt = taiwanize_text(str(rb.get("badge_text") or "")).strip()
            if "或" in raw_bt or not raw_bt:
                raw_bt = all_real_metrics[g_idx % len(all_real_metrics)] if all_real_metrics else "AI 實戰指南"

            c_pts: list[list[Any]] = []
            if lt in ("animated_growth_curve", "operating_leverage_chart"):
                c_pts = [
                    ["網頁問答", 22, "手動搬運"],
                    ["單次指令", 48, "反覆返工"],
                    ["基礎 Agent", 76, "單點執行"],
                    [smart_trim(topic.primary_entity, 8.0) or "完整工作流", 96, "自動閉環"],
                ]

            pipe_steps = pipeline_bar_labels if 2 <= c_idx <= 6 else []
            act_pipe = (c_idx - 2) if 2 <= c_idx <= 6 else -1

            all_beats.append(
                VisualBeat(
                    beat_id=f"beat_{len(all_beats) + 1:02d}",
                    chapter_index=c_idx,
                    total_chapters=num_chapters,
                    chapter_title=c_title,
                    layout_type=lt,
                    voice_style=v_style,  # type: ignore[arg-type]
                    clauses=clauses,
                    spoken_clauses=spoken_clauses,
                    spoken_paragraph=spoken_para,
                    visual_title=smart_trim(str(rb.get("visual_title") or c_title), 18.5),
                    visual_subtitle=taiwanize_text(str(rb.get("visual_subtitle") or ""))[:40],
                    badge_text=raw_bt[:18],
                    nodes=v_nodes,
                    callout_title=smart_trim(str(rb.get("callout_title") or "實戰關鍵觀念"), 10.0),
                    callout_body=taiwanize_text(str(rb.get("callout_body") or clauses[-1]))[:44],
                    code_lines=code_lns,
                    pipeline_steps=pipe_steps,
                    active_pipeline_idx=act_pipe,
                    chart_points=c_pts,
                    secondary_chart_points=[],
                    camera_focus=cam_foc,
                    screenshot_override=scr_override,
                    live_video_override=vid_override,
                    ai_image_prompt=clean_ai_prompt("", topic.primary_entity, len(all_beats)) if lt == "concept_hero_split_3d" else "",
                    source_ids=sids,
                    sfx_cue=sfx,  # type: ignore[arg-type]
                )
            )

        # Build 10-beat Pure-Remotion 9:16 Funnel Shorts (<58s crisp target!) matching this episode's opening hook style
        short_seq = list(hook_spec["short_sequence"])
        raw_sbeats = doc_p2.get("short_beats") or []
        short_beats: list[ShortBeatSpec] = []
        anchor_step = max(1, len(all_beats) // 9)

        for idx in range(10):
            sb = raw_sbeats[idx] if idx < len(raw_sbeats) and isinstance(raw_sbeats[idx], dict) else {}
            is_cta = (idx == 9)
            slt = "short_funnel_cta" if is_cta else short_seq[idx]
            ref_b = all_beats[min(len(all_beats) - 1, idx * anchor_step)]
            raw_narr = scrub_slop_phrases(str(sb.get("narration") or ""))
            s_clauses = split_into_clauses(raw_narr, target_max=18.5)
            if is_cta and sum(len(c) for c in s_clauses) < 18:
                s_clauses = [
                    "完整 15 分鐘實戰步驟跟提示詞都在長片裡",
                    "現在點擊左下角關聯影片看完整版",
                ]
            elif sum(len(c) for c in s_clauses) < 14:
                s_clauses = ref_b.clauses[:2]
            s_clauses = s_clauses[:3]

            snodes: list[VisualNode] = []
            for nd in (sb.get("nodes") or [])[:3]:
                if isinstance(nd, dict) and nd.get("label"):
                    ic = str(nd.get("icon") or "zap").lower()
                    raw_t = taiwanize_text(str(nd.get("tag") or "")).strip()
                    if raw_t in ("無", "无", "None", "-"):
                        raw_t = ""
                    snodes.append(
                        VisualNode(
                            label=smart_trim(str(nd["label"]), 8.5),
                            sub=smart_trim(str(nd.get("sub") or ""), 16.5),
                            tag=smart_trim(raw_t, 8.5),
                            metric=_ensure_numeric_metric(raw_t, all_real_metrics, idx, ctx=str(nd.get("sub") or "")),
                            icon=ic if ic in VALID_ICONS else "claude",
                        )
                    )
            if len(snodes) < 2:
                snodes = ref_b.nodes[:3]

            sids = [sources[0].source_id] if sources else ["S1"]
            if slt == "short_browser_zoom_proof" and all_screenshots:
                sids = [all_screenshots[0][0]]

            s_sfx = (
                "whoosh"
                if idx == 0
                else (
                    "typing"
                    if slt == "short_live_typing_card"
                    else ("click" if slt == "short_browser_zoom_proof" else ("stamp" if slt in ("short_versus_stamp", "short_second_level_crowd") else "thock"))
                )
            )
            s_vstyle = (
                "hook"
                if idx == 0
                else (
                    "warm"
                    if is_cta
                    else infer_expressive_voice_style(raw_narr, chapter_index=2, beat_in_chap=idx, layout_type=slt, fallback_style="excited")
                )
            )
            s_spoken_clauses = [to_spoken_tts_text(c) for c in s_clauses]
            s_spoken_para = reconstruct_expressive_spoken_text(s_spoken_clauses, s_clauses, spoken_paragraph=raw_narr)

            short_beats.append(
                ShortBeatSpec(
                    beat_id=f"sbeat_{len(short_beats) + 1:02d}",
                    layout_type=slt,
                    voice_style=s_vstyle,  # type: ignore[arg-type]
                    clauses=s_clauses,
                    spoken_clauses=s_spoken_clauses,
                    spoken_paragraph=s_spoken_para,
                    headline=smart_trim(str(sb.get("headline") or ("點擊左下角看完整版" if is_cta else ref_b.visual_title)), 11.5),
                    sub_caption=taiwanize_text(str(sb.get("sub_caption") or ref_b.visual_subtitle))[:24],
                    highlight_badge=taiwanize_text(str(sb.get("highlight_badge") or ("完整長片已上線" if is_cta else ref_b.badge_text)))[:16],
                    nodes=snodes,
                    code_lines=ref_b.code_lines[:3],
                    chart_points=[
                        ["聊天視窗", 22, "手動搬運"],
                        ["單次指令", 55, "反覆修改"],
                        [smart_trim(topic.primary_entity, 7.0) or "AI 工作流", 96, "自動完成"],
                    ],
                    source_ids=sids,
                    sfx_cue=s_sfx,  # type: ignore[arg-type]
                    is_cta=is_cta,
                )
            )

        seo_cfg = load_seo_defaults()
        brand = load_channel_brand()
        ep_category = topic.category if topic.category != "us_stocks" else "ai_agent"
        ep_title = optimize_long_title(
            scrub_slop_phrases(str(blueprint.get("title") or topic.title)),
            primary_keyword=primary_kw,
            max_chars=int(seo_cfg.get("target_title_max_chars", 38)),
        )
        tl1 = smart_trim(str(blueprint.get("thumbnail_line1") or topic.primary_entity), 8.5)
        tl2 = smart_trim(str(blueprint.get("thumbnail_line2") or "非技術人也能上手"), 8.5)
        if not tl1:
            tl1 = smart_trim(topic.primary_entity, 8.5)
        if not tl2 or tl2 == tl1:
            tl2 = "AI 實戰完整拆解"
        s_title = optimize_short_title(
            scrub_slop_phrases(str(doc_p2.get("short_title") or f"{ep_title[:22]}｜精華拆解 #Shorts")),
            long_title=ep_title,
            primary_keyword=primary_kw,
        )
        secondary_kws = [
            str(x).strip()
            for x in (blueprint.get("secondary_keywords") or [])
            if str(x).strip()
        ][:12]
        final_hashtags = select_seo_hashtags(
            primary_keyword=primary_kw,
            raw_hashtags=blueprint.get("hashtags") or [],
            category=ep_category,
            brand=brand,
            max_count=int(seo_cfg.get("max_hashtags", 5)),
        )
        final_seo_tags = build_seo_tags(
            title=ep_title,
            primary_keyword=primary_kw,
            secondary_keywords=secondary_kws,
            hashtags=[*final_hashtags, *(blueprint.get("hashtags") or [])],
            category=ep_category,
            summary=summary_for_seo,
            brand=brand,
            use_youtube_suggest=False,  # Suggestions already merged into secondary_keywords in blueprint
            max_tags=int(seo_cfg.get("target_tags_max", 24)),
        )
        raw_short_desc = scrub_slop_phrases(str(doc_p2.get("short_description") or ""))
        raw_short_hts = [str(h) for h in (doc_p2.get("short_hashtags") or []) if str(h).strip()]
        pinned_q = scrub_slop_phrases(str(blueprint.get("pinned_comment_question") or ""))

        ep_script = EpisodeScript(
            episode_id=episode_id,
            title=ep_title,
            thumbnail_line1=tl1,
            thumbnail_line2=tl2,
            category=ep_category,
            avatar_mode=False,
            primary_keyword=primary_kw,
            secondary_keywords=secondary_kws,
            seo_tags=final_seo_tags,
            youtube_description_summary=summary_for_seo,
            hashtags=final_hashtags,
            chapters=[f"{i + 1:02d} {t}" for i, t in enumerate(all_chapter_titles)],
            beats=all_beats,
            short_title=s_title,
            short_hook_banner=smart_trim(str(doc_p2.get("short_hook_banner") or tl1), 9.0),
            short_cta_target_title=ep_title,
            short_description=raw_short_desc,
            short_hashtags=raw_short_hts,
            pinned_comment_question=pinned_q,
            short_beats=short_beats,
        )
        if not ep_script.pinned_comment_question:
            ep_script = ep_script.model_copy(
                update={"pinned_comment_question": extract_pinned_comment_question(ep_script, primary_keyword=primary_kw)}
            )
        return ep_script


GarychenScriptwriter = RickyHuangScriptwriter
