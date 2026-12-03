from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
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
    PROJECT_ROOT,
    ShortBeatLayoutType,
    ShortBeatSpec,
    TopicCandidate,
    VisualBeat,
    VisualNode,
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
    "short_squircles_hook",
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

# Anti-marketing-slop replacements to enforce Ricky Huang's grounded, calm builder voice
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
            "第 1 章：從社群討論度或團隊非技術夥伴的真實疑問切入，拿日常網頁版 ChatGPT『問一句答一句』當對照組，一秒講懂這個 Agent 能直接動手做事的差異，預告本集路線並說『那我們直接開始』。",
            "第 2 章：介面與底層運作白話導覽——用『大腦配上手腳（Tools / 外掛）』的生活比喻，讓技術小白也聽懂它背後怎麼讀資料、改東西、看結果自我修正。",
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
            "第 1 章：直接亮出原作者背景或這套開源專案的驚人實戰成果，點出一般人『丟一句模糊 Prompt 就叫 AI 開工、結果一直返工』的痛點，說清楚今天怎麼拆解並說『那我們直接開始』。",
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
            "第 1 章：描繪非技術人用 AI 寫產品最常撞牆的真實瞬間（AI 突然吐出陌生專業名詞、或 Demo 看起來能動一上線就出事），承諾用最白話方式一支影片講透，『那我們直接開始』。",
            "第 2 章：徹底拿掉工程師黑話！用一個超直覺日常生活比喻，三分鐘內讓完全沒寫過程式的人秒懂這個機制到底在負責什麼。",
            "第 3 章：建立一個貫穿全片的接地氣小產品案例（例如做一款內部報表或活動報名工具），對比『沒加這塊基本功』時會發生什麼真實災難。",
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
            "第 1 章：點出一個兩極現象——同樣的模型與月費，有人只拿來改信件，有人已經拿來重塑整個工作流；引出今天要拆解的官方長文／指南，『那我們直接開始』。",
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
    "gemini-4-carbon-high",
    "gemini-4-neon-high",
    "gemini-4-carbon-medium",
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
    model = (os.environ.get("GC_GEMINI_MODEL") or file_vars.get("GC_GEMINI_MODEL") or "agy:gemini-4-carbon").strip()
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
            "請維持 Ricky 在《Codex 新手教學》、《/grill-me 深度拆解》、《Grok Bot 新手教學》與《借我 40 分鐘搞懂 Claude Code》等實戰長片的口語靈魂：\n"
            "1. 【第一人稱真實實測人設】：你平常每天高頻率混用 Claude Code、Codex 與各種開源 Skill，團隊裡也有完全不寫程式的營運夥伴。語氣像剛自己實測了幾天、坐在麥克風前跟朋友誠懇平實地聊心得（如『我自己這幾天實際跑下來發現…』『我們團隊有個完全不寫程式的夥伴問我…』『老實講剛推出時我覺得還好，但這次更新確實有點東西』）。\n"
            "2. 【嚴禁行銷號誇張詞與假口頭禪】：絕對禁止出現『價值連城』『黑科技』『狂掃』『吊打』『輾壓』『封神』『保證不卡關』『老朋友主角 Ricky』『老朋友主角 Gary』『第二層思考』『走起』！Ricky 講話克制、有邏輯、重實證，絕不喊廉價口號。\n"
            "3. 【對非技術人極度友善的白話轉譯】：每當提到技術概念（如 MCP、Context、Worktree、PR、Subagent、API、權限），一定馬上接一句生活化比喻（例如『把 Codex 當 ChatGPT 用就像買了特斯拉只拿來聽廣播』『Tools 就是幫大腦裝上雙手雙腳』『你可以把它簡單理解成…』），絕不堆砌生硬學術縮寫！\n"
            "4. 【必做生態位橫向對比】：在介紹任何新工具或工作流時，一定會客觀告訴觀眾它跟 Claude Code、Codex 或一般網頁版 ChatGPT 差在哪裡、各自適合處理哪一段工作、怎麼搭配最省 Token 成本。\n"
            "5. 【原片招牌轉場與收尾】：第 1 章交代完路線後自然帶出『那我們直接開始！』；第 8 章尾聲會先拋一個具體問題請觀眾留言互動（如問大家目前用 AI 停留在聊天視窗還是已經開始跑 Agent 工作流？），最後自然提到 Skool 的 AI 實戰營社群（『如果鋪天蓋地的 AI 資訊讓你覺得有點 overwhelming，我的目標就是成為你最省時間的 AI 資訊來源』）並以『記得幫我按讚、訂閱加分享，這是我持續創作下去的動力，我們下次見！』收尾。\n"
            "6. 【真人呼吸與情緒起伏節奏（拒絕死板念稿！）】：必須寫出真人在麥克風前聊天的『長短句反差』與『情緒標點（？、！、。）』！適時穿插短促反問（如『但問題來了，為什麼會這樣？』『你有沒有遇過這種崩潰瞬間？』『對吧？』）、實測驚喜或避坑重音（如『結果一跑通，效率真的差太多！』『千萬不要一開始就把權限全開！』）以及自然口語轉折（『老實講』『說真的』『你想想看喔』），嚴禁每一段都寫成工整平淡的百科說明文！\n"
            "7. 【字幕數字鐵律】：台詞中所有金額、星標數、時間、倍數、版本與英文專有名詞，一律保留清晰阿拉伯數字與英文（如 `$20`、`28 萬顆星`、`30 分鐘`、`Claude Code`、`Codex`、`MCP`、`CLAUDE.md`），不要把數字硬寫成國字！口語內不要唸 http 網址，且盡量不要使用『』括號。"
        )

    def _plan_episode_blueprint(
        self,
        topic: TopicCandidate,
        src_digest: list[dict[str, Any]],
        sys_prompt: str,
    ) -> dict[str, Any]:
        arch_key = getattr(topic, "archetype", "agent_guide") or "agent_guide"
        guide = ARCHETYPE_BLUEPRINT_GUIDES.get(arch_key, ARCHETYPE_BLUEPRINT_GUIDES["agent_guide"])
        directives_txt = "\n".join(guide["chapter_directives"])

        bp_prompt = (
            f"候選主題：{topic.title}\n"
            f"核心主角：{topic.primary_entity}\n"
            f"選題切角：{topic.hook_angle}\n"
            f"影片母題類型：{guide['label']}\n"
            f"公開查證事實摘要：\n{json.dumps(src_digest[:5], ensure_ascii=False, indent=2)}\n\n"
            "在正式撰寫 15 分鐘逐字稿前，請先以總編身分規劃全片【單一貫穿藍圖 JSON】，確保前半部與後半部首尾呼應、一氣呵成：\n"
            "1. `title`：100% 符合 @rickyhuang 真實爆款風格的標題（18～30 字，如『XX 新手教學，非技術人員也能上手的 AI Agent 實戰指南』『XX 深度拆解！怎麼讓 AI 自動把事情做對？』『給非技術人員的 XX 教學，Vibe Coding 必學的基本功』，嚴禁寫『省下 $200 攻略』這類促銷廣告詞）！\n"
            "2. `core_case_study`：設計 **1 個貫穿第 3～5 章的接地氣真實生活／工作案例**（例如籌備一場小型線下講座、整理每週客戶訪談與競品報表、或開發一個團隊內部小工具，寫清楚具體輸入與產出，絕不換題）！\n"
            "3. `core_metaphor`：設計 **1 個讓技術小白一秒聽懂的日常生活比喻**（用於第 2 章講解底層原理）。\n"
            "4. `ecosystem_comparison`：明確定義主角跟 **Claude Code、Codex、一般網頁版 ChatGPT** 的定位差異與分工搭配方式（用於第 6 章）。\n"
            f"5. 參考以下 8 章脈絡規劃精煉直白的章節短標題（每章 `chapter_title` 4～8 字，像原片『為什麼選它』『四個基本功』『跟 Codex 比較』一樣直白，不要喊口號）：\n{directives_txt}\n\n"
            "輸出純 JSON：\n"
            "{\n"
            '  "title": "符合原頻道爆款語感的自然標題(18-30字)",\n'
            '  "thumbnail_line1": "封面第一行大字(4-7字)",\n'
            '  "thumbnail_line2": "封面第二行大字(4-7字)",\n'
            '  "youtube_description_summary": "130-170字原片風格白話資訊欄摘要(不喊口號，直接講清楚主角是什麼、帶你看哪幾個重點、最後跟誰比較)",\n'
            '  "hashtags": ["#AIAgent", "#ClaudeCode", "#AI教學", "..."],\n'
            '  "core_case_study": "貫穿全片的具體真實工作情境描述(60-100字)",\n'
            '  "core_metaphor": "一句話白話生活比喻(30-60字)",\n'
            '  "ecosystem_comparison": "與 Claude Code / Codex / ChatGPT 的差異與搭配方式(50-90字)",\n'
            '  "chapters_plan": [\n'
            '    {"index": 1, "chapter_title": "4-8字直白章節名", "focus": "本章具體講什麼(40-70字)"}\n'
            "  ]\n"
            "}"
        )
        try:
            bp = self._call_llm_json(sys_prompt, bp_prompt, effort="low")
            if isinstance(bp.get("chapters_plan"), list) and len(bp["chapters_plan"]) >= 6:
                return bp
        except Exception as exc:
            print(f"  [agy-gemini-v7] blueprint fallback ({exc})", flush=True)

        return {
            "title": topic.title,
            "thumbnail_line1": smart_trim(topic.primary_entity, 7.0),
            "thumbnail_line2": "非技術人也能上手",
            "youtube_description_summary": topic.hook_angle,
            "hashtags": ["#AIAgent", "#ClaudeCode", "#Codex", "#VibeCoding", "#AI教學"],
            "core_case_study": f"把團隊每週要花半天手動蒐集資料、整理表格並產出網頁簡報的例行專案，交給 {topic.primary_entity} 從頭到尾自動跑完並完成檢查。",
            "core_metaphor": f"如果一般聊天 AI 像只會給建議的顧問，那 {topic.primary_entity} 就是幫大腦裝上雙手雙腳、能直接進工作區幫你把活幹完的執行夥伴。",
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
            if s.live_video_path and Path(s.live_video_path).exists():
                all_live_videos.append((s.source_id, s.live_video_path))
            if s.screenshot_path:
                all_screenshots.append((s.source_id, s.screenshot_path))
            for ex_p in s.extra_screenshots:
                all_screenshots.append((s.source_id, ex_p))

        sys_prompt = self._genre_system_prompt()
        arch_key = getattr(topic, "archetype", "agent_guide") or "agent_guide"
        guide = ARCHETYPE_BLUEPRINT_GUIDES.get(arch_key, ARCHETYPE_BLUEPRINT_GUIDES["agent_guide"])
        blueprint = self._plan_episode_blueprint(topic, src_digest, sys_prompt)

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
            f"- 第 2 章白話生活比喻：{blueprint.get('core_metaphor')}\n"
            f"- 貫穿全片的單一真實工作案例：{blueprint.get('core_case_study')}\n"
            f"- 第 6 章生態位橫向對比（vs Claude Code / Codex / ChatGPT）：{blueprint.get('ecosystem_comparison')}\n"
            f"- 全片 8 章完整路線：\n"
            + "\n".join(f"  第 {i+1} 章《{c.get('chapter_title')}》：{c.get('focus')}" for i, c in enumerate(raw_plan))
        )

        def _write_part1() -> dict[str, Any]:
            p1 = (
                f"{shared_spine}\n\n"
                f"公開查證資料：\n{json.dumps(src_digest[:6], ensure_ascii=False, indent=2)}\n\n"
                "請根據上方【全片統一總編藍圖】，撰寫本集 15 分鐘長片的 **前半部（第 1～4 章）** 逐字稿 JSON：\n"
                "- 每個章節必須包含 **8 段 (`paragraphs`) 層層推進、像真人在麥克風前自然分享的台灣口語逐字稿**（前半部共 **32 段**）！\n"
                "- **每段必填 88～115 個字**（混合短促反問／感嘆短句與白話拆解句，務必保留明確的 `？`、`！`、`。` 情緒標點，保留阿拉伯數字與英文專有名詞，不要用『』引號，不要喊『價值連城』『黑科技』）！\n"
                "- 第 1 章第 1 段直接切入痛點或社群熱議現象，拿日常 ChatGPT 對照講懂差異，第 8 段交代完本集路線並自然接一句『那我們直接開始』。\n"
                "- 第 2 章善用藍圖裡的【白話生活比喻】把底層運作講到非技術人員也秒懂；第 3、4 章進入【貫穿全片的單一真實工作案例】手把手推進！\n"
                "輸出純 JSON：\n"
                "{\n"
                '  "chapters": [\n'
                '    {"index": 1, "chapter_title": "第1章標題", "paragraphs": ["第1段92-115字...", "第2段...", "第3段...", "第4段...", "第5段...", "第6段...", "第7段...", "第8段..."]}\n'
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
                "- 第 5 章延續同一個工作案例講進階自動化／並行分工與驗收；第 6 章具體對比 **Claude Code、Codex 與一般聊天工具** 的定位差異、費用與我自己的日常搭配方式；第 7 章拆解新手實戰最常踩的三個誤區與安全設定。\n"
                "- 第 8 章前 6 段整理一般人明天就能照著走的行動清單與真實心得；**第 7 段拋出一個具體問題邀請觀眾在下方留言互動**（例如問大家目前平常怎麼用 AI）；**第 8 段自然帶出 AI 實戰營 Skool 社群與原片招牌收尾（『這是我持續創作下去的動力，我們下次見』）**！\n"
                "- 同時附上 **10 幕對應推流 Shorts (`short_beats`)**，每幕 `narration` **26～35 字**（精準控制在 55 秒內），第 10 幕引導點擊左下角關聯影片看完整 15 分鐘拆解！\n"
                "輸出純 JSON：\n"
                "{\n"
                '  "chapters": [\n'
                '    {"index": 5, "chapter_title": "第5章標題", "paragraphs": ["第1段92-115字...", "第2段...", "第3段...", "第4段...", "第5段...", "第6段...", "第7段...", "第8段..."]}\n'
                "  ],\n"
                '  "short_title": "自然高張力短片標題 #Shorts",\n'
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

        all_chapter_titles = [
            taiwanize_text(str(c.get("chapter_title") or raw_plan[i].get("chapter_title") or default_titles[i]))[:14]
            for i, c in enumerate(raw_chaps[:8])
        ]
        pipeline_bar_labels = all_chapter_titles[1:6]
        layout_grid = TUTORIAL_CHAPTER_LAYOUT_MAP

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

        # Build 10-beat Pure-Remotion 9:16 Funnel Shorts (<58s crisp target!)
        short_seq = SHORT_TUTORIAL_SEQUENCE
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

        ep_title = scrub_slop_phrases(str(blueprint.get("title") or topic.title))
        tl1 = smart_trim(str(blueprint.get("thumbnail_line1") or topic.primary_entity), 8.5)
        tl2 = smart_trim(str(blueprint.get("thumbnail_line2") or "非技術人也能上手"), 8.5)
        if not tl1:
            tl1 = smart_trim(topic.primary_entity, 8.5)
        if not tl2 or tl2 == tl1:
            tl2 = "AI 實戰完整拆解"
        s_title = scrub_slop_phrases(str(doc_p2.get("short_title") or f"{ep_title[:22]}｜精華拆解 #Shorts"))
        if "#Shorts" not in s_title and "#shorts" not in s_title:
            s_title = f"{s_title} #Shorts"

        return EpisodeScript(
            episode_id=episode_id,
            title=ep_title,
            thumbnail_line1=tl1,
            thumbnail_line2=tl2,
            category=topic.category if topic.category != "us_stocks" else "ai_agent",
            avatar_mode=False,
            youtube_description_summary=scrub_slop_phrases(str(blueprint.get("youtube_description_summary") or topic.hook_angle)),
            hashtags=[
                "#RickyHuang" if str(h).lower() == "#garychen" else str(h)
                for h in (
                    blueprint.get("hashtags")
                    or ["#AIAgent", "#ClaudeCode", "#Codex", "#VibeCoding", "#AI教學", "#RickyHuang"]
                )[:6]
            ],
            chapters=[f"{i + 1:02d} {t}" for i, t in enumerate(all_chapter_titles)],
            beats=all_beats,
            short_title=s_title,
            short_hook_banner=smart_trim(str(doc_p2.get("short_hook_banner") or tl1), 9.0),
            short_cta_target_title=ep_title,
            short_beats=short_beats,
        )


GarychenScriptwriter = RickyHuangScriptwriter
