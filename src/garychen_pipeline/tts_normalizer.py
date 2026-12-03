from __future__ import annotations

import re

DIGITS_ZH = "零一二三四五六七八九"

# CosyVoice 3 (Qwen2-0.5B BPE) native spoken normalization map:
# - Preserves native English BPE tokens that CosyVoice 3 reads naturally (`ChatGPT`, `MCP`, `YAML`, `JSON`, `SQL`, `CLI`, `API`, `USB`)
#   instead of legacy F5-TTS single-letter space splitting (`Chat G P T`, `Yamo`, `Jason`) which caused BPE fragmentation & prompt bleed.
# - Keeps natural Taiwan Mandarin spoken expansions for tickers, financial ratios, units, and multi-word tech terms.
ACRONYM_SPOKEN_MAP = [
    (r"(?<=\d)\s*px\b", "像素"),
    (r"\bpx\b", "像素"),
    (r"\bn8n\b", "N eight N"),
    (r"\bnoVNC\b", "no VNC"),
    (r"\bmcpServers\b", "MCP Servers"),
    (r"\bref[_ ]id\b", "ref ID"),
    (r"\bCI/CD\b", "CI CD"),
    (r"\bNVLink\b", "NV Link"),
    (r"\bPRs\b", "PR"),
    (r"\bAPIs\b", "API"),
    (r"\bA2A\b", "A two A"),
    (r"\bLLMs\b", "大型語言模型"),
    (r"\bGPUs\b", "GPU"),
    (r"\bnpx\b", "NPX"),
    (r"\bnpm\b", "NPM"),
    (r"\bURL\b", "網址"),
    (r"\bNVDA\b", "Nvidia"),
    (r"\bNVIDIA\b", "Nvidia"),
    (r"\bMETA\b", "Meta"),
    (r"\bGOOGL\b", "Google"),
    (r"\bAMZN\b", "Amazon"),
    (r"\bMSFT\b", "Microsoft"),
    (r"\bTSMC\b", "台積電"),
    (r"\bSaaS\b", "SaaS軟體服務"),
    (r"\bEV/EBITDA\b", "企業價值倍數"),
    (r"\bDCF\b", "DCF現金流折現"),
    (r"\bForward\s*PE\b", "預估本益比"),
    (r"\bP/E\b", "本益比"),
    (r"\bPE\b", "本益比"),
    (r"\bEPS\b", "EPS每股盈餘"),
    (r"\bCapEx\b", "資本支出"),
    (r"\bFCF\b", "自由現金流"),
    (r"\bOCF\b", "營運現金流"),
    (r"\bYoY\b", "年增"),
    (r"\bQoQ\b", "季增"),
    (r"\bNode\.js\b", "Node JS"),
    (r"\bNext\.js\b", "Next JS"),
    (r"\bVue\.js\b", "Vue JS"),
]

# CosyVoice 3 native CMU ARPAbet & Pinyin pronunciation inpainting rules (applied ONLY right before CosyVoice3 synthesis
# so syllable-rate counters and Whisper DP alignment operate on clean human text).
COSY3_INPAINT_RULES: list[tuple[str, str]] = [
    (r"(?<![A-Za-z0-9])Claude(?:點|点)MD(?![A-Za-z0-9])", "[K][L][AO1][D]点[EH1][M] [D][IY1]"),
    (r"(?<![A-Za-z0-9])Agents(?:點|点)MD(?![A-Za-z0-9])", "Agents点[EH1][M] [D][IY1]"),
    (r"(?<![A-Za-z0-9])Skill(?:點|点)MD(?![A-Za-z0-9])", "Skill点[EH1][M] [D][IY1]"),
    (r"(?<![A-Za-z0-9])Readme(?:點|点)MD(?![A-Za-z0-9])", "Readme点[EH1][M] [D][IY1]"),
    (r"(?:點|点)MD(?![A-Za-z0-9])", "点[EH1][M] [D][IY1]"),
    (r"(?<![A-Za-z0-9])NPX(?![A-Za-z0-9])", "[EH1][N]-[P][IY1]-[EH1][K][S]"),
    (r"(?<![A-Za-z0-9])NPM(?![A-Za-z0-9])", "[EH1][N]-[P][IY1]-[EH1][M]"),
    (r"(?<![A-Za-z0-9])ref\s+ID(?![A-Za-z0-9])", "ref [AY1][D][IY1]"),
    (r"(?<![A-Za-z0-9])no\s+VNC(?![A-Za-z0-9])", "no [V][IY1]-[EH1][N]-[S][IY1]"),
    (r"(?<![A-Za-z0-9])CI\s+CD(?![A-Za-z0-9])", "[S][IY1]-[AY1] [S][IY1]-[D][IY1]"),
    # Disambiguate Mandarin polyphones & high-confusion words before simplified glyph mapping
    (r"無障礙", "[w][ú]障碍"),
    (r"无障碍", "[w][ú]障碍"),
    (r"隱私", "[y][ǐn][s][ī]"),
    (r"隐私", "[y][ǐn][s][ī]"),
    (r"乾淨", "[g][ān][j][ìng]"),
    (r"干净", "[g][ān][j][ìng]"),
]

# Endings indicating a subtitle line was wrapped mid-phrase for visual width (do NOT inject a comma pause!)
_INCOMPLETE_CLAUSE_ENDINGS = (
    "的", "在", "對", "把", "跟", "與", "和", "用", "搭", "搭配", "讓", "給", "將", "從",
    "向", "像", "是", "成", "到", "進", "接進", "接上", "連上", "開上", "裝上", "貼上", "掛上", "放上", "連到", "放進", "寫進",
    "打開", "開啟", "透過", "藉由", "或", "或是", "或者", "還是", "以及", "還有", "加上",
    "整套", "各種", "每個", "一個", "一套", "一行", "這行", "那行", "最想讓", "問問看到",
    "改搭", "改用", "呼叫", "啟動", "執行", "跑通", "實測", "結合", "圍繞", "針對",
    "超過", "低於", "高達", "突破", "將近", "線下", "線上", "一路", "網頁版", "桌面版", "手機版",
    "貼給", "交給", "丟給", "傳給", "帶你", "幫你", "陪你", "請你", "自動", "手動", "直接",
    "有點", "一點", "非常", "特別", "平常", "目前", "讀完", "偷看", "抓", "開", "只讓", "跑在",
    "當成", "寫成", "設成", "切成", "分成",
    "實測了", "推出了", "發布了", "打開了", "安裝了", "整合了", "解決了", "省下了", "建立了",
    "加入了", "換成了", "變成了", "突破了", "整理了", "超出了",
)

_CONTINUATION_CLAUSE_STARTS = (
    "的", "地", "得", "版", "版本", "加 ", "加上",
    "裝進", "放進", "寫進", "接進", "跑起來", "動起來", "建起來",
    "看", "來看", "講座", "活動", "聊到", "講到", "談到", "只能",
    "讓它", "讓他", "讓你", "讓 AI", "讓AI", "直接動手",
    "拿來", "已經突破", "已經累積", "已經開始",
)

# Nouns/particles that attach directly after an English technical token without a comma break (e.g. `Console` + `錯誤`, `Hacker News` + `上`)
_POST_ASCII_CONTINUATION_STARTS = (
    "錯誤", "報錯", "紀錄", "設定", "檔案", "介面", "服務", "專案", "工具", "外掛", "視窗",
    "這三個", "這兩個", "這個", "這種", "這類", "這套",
    "裡", "上", "下", "後", "前", "時", "內", "外", "中",
    "跟", "與", "和", "或", "還是", "給", "用", "的",
)

# 2-char Mandarin compound words that must heal seamlessly without comma if split across legacy clauses
_SPLIT_COMPOUND_PAIRS = {
    "手機", "網站", "網頁", "頁面", "畫面", "介面", "桌面", "螢幕", "表單", "按鈕",
    "視窗", "欄位", "設定", "檔案", "專案", "電腦", "名單", "權限", "指令", "腳本",
    "套件", "下方", "上方", "裡面", "後面", "前面", "現在", "已經", "只能", "只要",
}

_SUBORDINATE_CLAUSE_STARTS = (
    "如果", "只要", "不管", "無論", "雖然", "因為", "除了", "每當", "每次", "當你", "當我", "一旦",
)
_SUBORDINATE_CLAUSE_ENDINGS = (
    "時", "時候", "之後", "以後", "之前", "以前", "的話", "情況下", "寬度下", "概念後", "專案後", "目前",
)
_CORRELATIVE_NEXT_STARTS = (
    "就", "才", "都", "也", "還", "還是", "卻", "而是", "這", "那", "它", "你", "我們", "系統",
)

_OPENCC_T2S = None


def replace_cjk_blanks(text: str) -> str:
    """
    Matches CosyVoice official `frontend_utils.replace_blank`:
    Removes ASCII spaces adjacent to CJK/fullwidth characters while preserving spaces between ASCII/phoneme tokens.
    Prevents Qwen2 BPE (`CosyVoice-BlankEN`) from fusing `' '` with the leading UTF-8 byte of a Chinese character!
    """
    s = re.sub(r"[ \t]+", " ", str(text or "")).strip()
    if not s:
        return ""
    out: list[str] = []
    n = len(s)
    for i, c in enumerate(s):
        if c == " ":
            if 0 < i < n - 1 and s[i - 1].isascii() and s[i + 1].isascii() and s[i - 1] != " " and s[i + 1] != " ":
                out.append(" ")
        else:
            out.append(c)
    return "".join(out)


def count_spoken_syllable_units(text: str) -> float:
    """
    Counts spoken syllable-equivalent units (1.0 per CJK character + syllable estimate for English tokens)
    used to benchmark and align speaking rate against reference corpus (~5.95 units/s wall-clock).
    """
    # Strip any [ARPAbet] / [pinyin] inpainting brackets before counting syllables
    s = re.sub(r"\[[A-Za-z0-9à-üÀ-Ü]+\]", "a", str(text or ""))
    cjk = len(re.findall(r"[\u4e00-\u9fff]", s))
    eng_words = re.findall(r"[A-Za-z0-9]+", s)
    eng_syl = sum(
        float(len(w)) if (w.isupper() and len(w) <= 4) else max(1.0, round(len(w) / 3.0, 1))
        for w in eng_words
    )
    return round(cjk + eng_syl, 2)


def to_qwen3_tts_glyphs(text: str) -> str:
    """
    Converts Traditional Chinese character codepoints to Simplified glyphs (`OpenCC('t2s')`) ONLY for Qwen3-TTS
    fallback tokenization, while protecting common Taiwan Mandarin polyphone collisions (`隻`, `裡麵`, `不準`).
    """
    global _OPENCC_T2S
    s = (
        str(text or "")
        .replace("隻能", "只能")
        .replace("隻要", "只要")
        .replace("隻是", "只是")
        .replace("隻有", "只有")
        .replace("裡麵", "裡面")
        .replace("不準碰", "不准碰")
        .replace("接著", "接着")
        .replace("跟著", "跟着")
        .replace("照著", "照着")
        .replace("盯著", "盯着")
        .replace("帶著", "带着")
        .replace("拿著", "拿着")
        .replace("看著", "看着")
        .replace("試著", "试着")
    )
    try:
        from opencc import OpenCC
        if _OPENCC_T2S is None:
            _OPENCC_T2S = OpenCC("t2s")
        s = _OPENCC_T2S.convert(s)
    except Exception:
        pass
    return replace_cjk_blanks(s)


def to_cosyvoice3_tts_text(text: str, apply_inpainting: bool = True) -> str:
    """
    Prepares spoken text specifically for `Fun-CosyVoice3-0.5B-2512`:
      1. Fixes s2tw artifacts (`隻能`, `裡麵`, `不準碰`).
      2. Applies CosyVoice 3 native CMU ARPAbet & Pinyin pronunciation inpainting (`CLAUDE.md`, `NPX`, `隱私`, `乾淨`, `無障礙`)
         BEFORE `t2s` so polyphones never collapse into ambiguous simplified homographs (`乾/幹 -> 干`).
      3. Maps remaining Traditional glyphs to single-token Simplified codepoints so Qwen2 BPE never emits multi-byte fragments (`鈕`, `夾`).
      4. Strips all CJK-adjacent blanks (`replace_cjk_blanks`).
    """
    s = (
        str(text or "")
        .replace("隻能", "只能")
        .replace("隻要", "只要")
        .replace("隻是", "只是")
        .replace("隻有", "只有")
        .replace("裡麵", "裡面")
        .replace("後麵", "後面")
        .replace("畫麵", "畫面")
        .replace("頁麵", "頁面")
        .replace("不準碰", "不准碰")
    )
    if apply_inpainting:
        for pat, repl in COSY3_INPAINT_RULES:
            s = re.sub(pat, repl, s, flags=re.IGNORECASE if "[A-Za-z" in pat else 0)
    s = to_qwen3_tts_glyphs(s)
    return replace_cjk_blanks(s)


def join_spoken_clauses_naturally(spoken_clauses: list[str], display_clauses: list[str] | None = None) -> str:
    """
    Joins per-subtitle spoken clauses into a natural paragraph for TTS synthesis:
    - Preserves real breath commas (`，`) at true clause boundaries.
    - Omits artificial commas when a single grammatical phrase or compound word was wrapped across two subtitle lines.
    """
    cleaned = [str(c or "").strip().strip("，,") for c in spoken_clauses if str(c or "").strip()]
    if not cleaned:
        return ""
    if len(cleaned) == 1:
        return replace_cjk_blanks(cleaned[0])

    disp_clean = (
        [str(c or "").strip() for c in display_clauses]
        if display_clauses and len(display_clauses) == len(spoken_clauses)
        else cleaned
    )

    out = cleaned[0]
    for i in range(1, len(cleaned)):
        prev_s = cleaned[i - 1]
        next_s = cleaned[i]
        prev_d = disp_clean[i - 1].rstrip("，, ")
        next_d = disp_clean[i].lstrip("，, ")

        boundary_pair = (prev_d[-1:] + next_d[:1]) if (prev_d and next_d) else ""
        prev_ends_ascii = bool(prev_d and prev_d[-1].isascii() and prev_d[-1].isalnum())
        next_starts_ascii = bool(next_d and next_d[0].isascii() and next_d[0].isalnum())
        de_nominal_end = prev_d.endswith(("它們的", "他們的", "這樣做的")) and next_d.startswith(("它是", "他們是", "這就是"))
        ascii_phrase_cont = (
            prev_ends_ascii
            and next_starts_ascii
            and next_d.startswith(("MCP", "CLI", "Code", "Servers", "latest", "@playwright"))
        )

        wrapped_mid_phrase = (
            not de_nominal_end
            and (
                boundary_pair in _SPLIT_COMPOUND_PAIRS
                or prev_s.endswith(_INCOMPLETE_CLAUSE_ENDINGS)
                or prev_d.endswith(_INCOMPLETE_CLAUSE_ENDINGS)
                or next_s.startswith(_CONTINUATION_CLAUSE_STARTS)
                or next_d.startswith(_CONTINUATION_CLAUSE_STARTS)
                or (prev_ends_ascii and next_d.startswith(_POST_ASCII_CONTINUATION_STARTS))
                or bool(re.search(r"(?:^|[，、\s])(?:把|用|搭|跟|讓|在|將|對|開|抓)\s*[A-Za-z0-9_.\-]+$", prev_d))
                or ascii_phrase_cont
            )
        )

        if wrapped_mid_phrase:
            need_space = (out[-1].isascii() and out[-1].isalnum()) and (next_s[0].isascii() and next_s[0].isalnum())
            out = f"{out} {next_s}" if need_space else f"{out}{next_s}"
        else:
            if out[-1] in "。！？!?":
                out = f"{out}{next_s}"
            else:
                out = f"{out}，{next_s}"
    return replace_cjk_blanks(out)


def _int_to_zh(n: int) -> str:
    if n == 0:
        return "零"
    if n < 0:
        return "負" + _int_to_zh(-n)
    if n >= 100_000_000:
        yi, rem = divmod(n, 100_000_000)
        if rem == 0:
            return f"{_int_to_zh(yi)}億"
        if rem < 10_000_000:
            return f"{_int_to_zh(yi)}億零{_int_to_zh(rem)}"
        return f"{_int_to_zh(yi)}億{_int_to_zh(rem)}"
    if n >= 10_000:
        wan, rem = divmod(n, 100_000 // 10)
        if rem == 0:
            return f"{_int_to_zh(wan)}萬"
        if wan >= 10 and rem % 1000 != 0:
            approx_q = round(rem / 1000)
            if approx_q == 10:
                return f"{_int_to_zh(wan + 1)}萬"
            if approx_q > 0:
                q_word = "兩" if approx_q == 2 else DIGITS_ZH[approx_q]
                return f"{_int_to_zh(wan)}萬{q_word}千"
            return f"{_int_to_zh(wan)}萬"
        if rem < 1000:
            return f"{_int_to_zh(wan)}萬零{_int_to_zh(rem)}"
        return f"{_int_to_zh(wan)}萬{_int_to_zh(rem)}"
    if n >= 1000:
        q, rem = divmod(n, 1000)
        q_word = "兩" if q == 2 else DIGITS_ZH[q]
        if rem == 0:
            return f"{q_word}千"
        if rem < 100:
            return f"{q_word}千零{_int_to_zh(rem)}"
        return f"{q_word}千{_int_to_zh(rem)}"
    if n >= 100:
        b, rem = divmod(n, 100)
        b_word = "兩" if b == 2 else DIGITS_ZH[b]
        if rem == 0:
            return f"{b_word}百"
        if rem < 10:
            return f"{b_word}百零{DIGITS_ZH[rem]}"
        sh, ge = divmod(rem, 10)
        return f"{b_word}百{DIGITS_ZH[sh]}十" + (DIGITS_ZH[ge] if ge else "")
    if n >= 10:
        sh, ge = divmod(n, 10)
        prefix = "十" if sh == 1 else f"{DIGITS_ZH[sh]}十"
        return prefix + (DIGITS_ZH[ge] if ge else "")
    if n == 2:
        return "兩"
    return DIGITS_ZH[n]


def _num_str_to_zh(num_s: str) -> str:
    clean = num_s.replace(",", "").strip()
    if "." in clean:
        left, right = clean.split(".", 1)
        left_zh = _int_to_zh(int(left)) if left.isdigit() else left
        right_zh = "".join(DIGITS_ZH[int(ch)] for ch in right[:2] if ch.isdigit())
        return f"{left_zh}點{right_zh}" if right_zh else left_zh
    if clean.isdigit():
        val = int(clean)
        if 2015 <= val <= 2035:
            return "".join(DIGITS_ZH[int(c)] for c in clean)
        return _int_to_zh(val)
    return num_s


def _semver_to_zh(ver_body: str, has_trailing_ban: bool) -> str:
    parts = [p for p in ver_body.split(".") if p != ""]
    zh_parts: list[str] = []
    for idx, p in enumerate(parts):
        if idx == 0 and p.isdigit():
            val = int(p)
            zh_parts.append("零" if val == 0 else _int_to_zh(val))
        else:
            zh_parts.append("".join(DIGITS_ZH[int(c)] for c in p if c.isdigit()) or p)
    joined = "點".join(zh_parts)
    return joined if has_trailing_ban else f"{joined}版"


def to_spoken_tts_text(display_text: str) -> str:
    """
    Transforms display subtitle text (containing $, %, commas, versions, CLI commands, .md files, and English terms)
    into smooth, CosyVoice 3-compatible Taiwan Mandarin + native BPE English spoken text with ZERO CJK-adjacent spaces.
    """
    s = str(display_text or "").strip()
    if not s:
        return ""

    # 0. Fix stray commas splitting numbers/words & OpenCC s2tw artifacts
    s = (
        s.replace("下，方", "下方")
        .replace("手，機", "手機")
        .replace("網，站", "網站")
        .replace("超出了，螢幕", "超出了螢幕")
        .replace("隻能", "只能")
        .replace("隻要", "只要")
        .replace("隻是", "只是")
        .replace("隻有", "只有")
        .replace("裡麵", "裡面")
        .replace("後麵", "後面")
        .replace("畫麵", "畫面")
        .replace("頁麵", "頁面")
        .replace("不準碰", "不准碰")
    )
    s = re.sub(r"(\d)\s*[，,]\s*(分鐘|小時|秒|個|顆|則|萬|億|倍|步|種|套)", r"\1\2", s)

    # 1. Strip raw URLs, scoped npm packages, .md filenames, & CLI flags cleanly for CosyVoice 3 BPE
    s = re.sub(r"https?://\S+", "官方網站", s)
    s = re.sub(r"@playwright/mcp(?:@latest)?", " Playwright MCP latest ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bCLAUDE\.md\b", " Claude點MD ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bAGENTS\.md\b", " Agents點MD ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bREADME\.md\b", " Readme點MD ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bSKILL\.md\b", " Skill點MD ", s, flags=re.IGNORECASE)
    s = re.sub(
        r"\b([A-Za-z][A-Za-z0-9_-]*)\.md\b",
        lambda m: f" {m.group(1).capitalize() if m.group(1).isupper() and len(m.group(1)) > 3 else m.group(1)}點MD ",
        s,
    )
    s = re.sub(r"`[^`]+`", "這行指令", s)
    s = re.sub(r"\b(?:curl|pip|npm|npx|docker|git)\s+-[a-zA-Z]+\s+\S+.*", "終端機安裝指令", s)
    # Split multi-letter hyphenated package slugs (`design-extract` -> `design extract`), while keeping `USB-C`, `GPT-4` intact!
    s = re.sub(r"(?<=[A-Za-z]{2})-(?=[A-Za-z]{2})", " ", s)

    # 2. Arrows & ranges (e.g. $20-$200/月, 24%→30%)
    s = re.sub(
        r"(每月|每個月)([^\n，。]{0,6}?)\$(\d[\d,]*(?:\.\d+)?)\s*[-–~至到]\s*\$?(\d[\d,]*(?:\.\d+)?)\s*(?:/\s*月|每月|月)?",
        lambda m: f"{m.group(1)}{m.group(2)}{_num_str_to_zh(m.group(3))}到{_num_str_to_zh(m.group(4))}美金",
        s,
    )
    s = re.sub(
        r"\$(\d[\d,]*(?:\.\d+)?)\s*[-–~至到]\s*\$?(\d[\d,]*(?:\.\d+)?)\s*(/\s*月)",
        lambda m: f"每月{_num_str_to_zh(m.group(1))}到{_num_str_to_zh(m.group(2))}美金",
        s,
    )
    s = re.sub(
        r"\$(\d[\d,]*(?:\.\d+)?)\s*[-–~至到]\s*\$?(\d[\d,]*(?:\.\d+)?)",
        lambda m: f"{_num_str_to_zh(m.group(1))}到{_num_str_to_zh(m.group(2))}美金",
        s,
    )
    s = re.sub(
        r"(\d+(?:\.\d+)?)%\s*[→\->]+\s*(\d+(?:\.\d+)?)%",
        lambda m: f"百分之{_num_str_to_zh(m.group(1))}變到百分之{_num_str_to_zh(m.group(2))}",
        s,
    )

    # 3. Dollar amounts with Chinese units ($1,158 億 -> 一千一百五十八億美金, $0 -> 零元免費)
    s = re.sub(r"\$0(?:\b|/月)", "零元免費", s)
    s = re.sub(
        r"\$(\d[\d,]*(?:\.\d+)?)\s*(億|萬|兆)",
        lambda m: f"{_num_str_to_zh(m.group(1))}{m.group(2)}美金",
        s,
    )
    s = re.sub(
        r"\$(\d[\d,]*(?:\.\d+)?)\s*B\b",
        lambda m: f"{_num_str_to_zh(m.group(1))}十億美金",
        s,
    )
    s = re.sub(
        r"\$(\d[\d,]*(?:\.\d+)?)",
        lambda m: f"{_num_str_to_zh(m.group(1))}美金",
        s,
    )

    # 4. Percentages (+94%, -10%, 37.6%) — avoid double verb after 年增/上漲/下跌
    s = re.sub(r"(年增|季增|成長|上漲|增加|提升|飆升|高達)\s*\+", r"\1", s)
    s = re.sub(r"(年減|季減|下跌|下滑|減少|縮水)\s*-", r"\1", s)
    s = re.sub(
        r"\+(\d+(?:\.\d+)?)%",
        lambda m: f"成長百分之{_num_str_to_zh(m.group(1))}",
        s,
    )
    s = re.sub(
        r"-(\d+(?:\.\d+)?)%",
        lambda m: f"下滑百分之{_num_str_to_zh(m.group(1))}",
        s,
    )
    s = re.sub(
        r"(\d+(?:\.\d+)?)%",
        lambda m: f"百分之{_num_str_to_zh(m.group(1))}",
        s,
    )

    # 5. Multipliers (28x, 18x -> 二十八倍) & K/M star counts (212K -> 二十一萬)
    s = re.sub(
        r"\b(\d+(?:\.\d+)?)[xX]\b",
        lambda m: f"{_num_str_to_zh(m.group(1))}倍",
        s,
    )
    s = re.sub(
        r"\b(\d+(?:\.\d+)?)[kK]\+?\s*(?:Stars|stars|顆星)?",
        lambda m: _int_to_zh(int(float(m.group(1)) * 1000)),
        s,
    )

    # 5b. Trillion / Billion suffixes without $ (3.422T -> 三點四二兆美金)
    s = re.sub(
        r"\b(\d+(?:\.\d+)?)\s*T\b",
        lambda m: f"{_num_str_to_zh(m.group(1))}兆美金",
        s,
    )

    # 6. Version numbers (v0.0.86 版本 -> 零點零點八六版本, v2.49.5 -> 兩點四九點五版)
    s = re.sub(
        r"\b[vV](\d+(?:\.\d+)+)",
        lambda m: _semver_to_zh(m.group(1), bool(re.match(r"\s*版", m.string[m.end():]))),
        s,
    )
    s = re.sub(
        r"\b(\d+\.\d+\.\d+)",
        lambda m: _semver_to_zh(m.group(1), bool(re.match(r"\s*版", m.string[m.end():]))),
        s,
    )

    # 7. Brand & technical pronunciations (without F5 single-letter fragmentation)
    for pat, repl in ACRONYM_SPOKEN_MAP:
        ic = re.IGNORECASE if pat in (r"\bnpx\b", r"\bnpm\b", r"\bref[_ ]id\b", r"\bnoVNC\b", r"\bmcpServers\b") else 0
        s = re.sub(pat, f" {repl} ", s, flags=ic)

    # 8. Standalone numbers (211,995 -> 二十一萬兩千, 400 -> 四百)
    s = re.sub(
        r"\d[\d,]*(?:\.\d+)?",
        lambda m: _num_str_to_zh(m.group(0)),
        s,
    )

    # 9. Clean up symbols, preserve expressive prosody punctuation (？ ！ 。 ，), & remove CJK-adjacent spaces
    s = s.replace("★", "顆星").replace("/", "、").replace("｜", "，").replace("|", "，")
    s = s.replace("?", "？").replace("!", "！").replace(";", "。").replace("；", "。")
    s = re.sub(r"\.{3,}|…+", "，", s)
    s = re.sub(r"—+|--+", "，", s)
    s = re.sub(r"美金\s*(?:美元|美金)", "美金", s)
    s = re.sub(r"免費\s*免費", "免費", s)
    s = re.sub(r"[#@*_~<>[\]{}()]", " ", s)
    s = re.sub(r"\s*([，。！？、])\s*", r"\1", s)
    s = re.sub(r"([，。！？、]){2,}", lambda m: m.group(0)[0], s)
    return replace_cjk_blanks(s)


_DISCOURSE_SENTENCE_BREAK_STARTS = (
    "所以", "但是", "不過", "反過來看", "反過來想", "換句話說", "也就是說",
    "接下來", "另外", "除此之外", "最後", "老實講", "說真的", "問題來了", "重點來了",
    "結果", "感謝你看到這邊", "記得幫我",
)

_QUESTION_ENDINGS = ("嗎", "呢", "對吧", "是吧", "對不對", "好不好", "怎麼辦", "哪裡", "幾次", "多少錢")
_QUESTION_KEYWORDS = ("怎麼樣才能", "到底差在哪", "到底會不會", "會不會重複", "還需不需要", "需不需要裝", "是不是常常", "你有沒有", "有沒有遇過", "會發生什麼")
_INDIRECT_WHY_PREFIXES = ("明白為什麼", "知道為什麼", "懂為什麼", "理解為什麼", "解釋為什麼", "說明為什麼", "這就是為什麼", "這也是為什麼", "看懂為什麼")
_EXCLAMATION_KEYWORDS = (
    "千萬不要", "千萬別", "絕對不要", "真的非常", "真的超", "完全不用", "完全不一樣",
    "那我們直接開始", "馬上跑起來", "直接搞定", "非常驚人", "超有感", "我們下次見",
)


def _is_direct_question_clause(body: str) -> bool:
    if body.endswith(_QUESTION_ENDINGS) or any(k in body for k in _QUESTION_KEYWORDS):
        return True
    if body.startswith("還是") and any(w in body for w in ("已經", "停留", "繼續", "改用", "直接")):
        return True
    if "為什麼" in body and not any(p in body for p in _INDIRECT_WHY_PREFIXES):
        return True
    return False


def _is_subordinate_or_incomplete(body: str, next_body: str) -> bool:
    """Prevents injecting artificial mid-sentence periods (`。`) inside conditional or subordinate clauses."""
    if body.startswith(_SUBORDINATE_CLAUSE_STARTS) or body.endswith(_SUBORDINATE_CLAUSE_ENDINGS):
        return True
    if body.endswith(_INCOMPLETE_CLAUSE_ENDINGS):
        return True
    if next_body and next_body.startswith(_CORRELATIVE_NEXT_STARTS):
        return True
    return False


def inject_conversational_prosody(text: str) -> str:
    """
    Restores natural Mandarin sentence resets (`。`), rising rhetorical questions (`？`),
    and emphatic punches (`！`) at genuine semantic boundaries without chopping subordinate clauses mid-thought.
    """
    s = replace_cjk_blanks(text)
    if not s:
        return ""

    parts = re.split(r"([，,。！？!?])", s)
    clauses: list[tuple[str, str]] = []
    i = 0
    while i < len(parts):
        body = parts[i].strip()
        delim = parts[i + 1] if i + 1 < len(parts) else ""
        i += 2
        if not body:
            continue
        clauses.append((body, delim))

    if not clauses:
        return s

    rebuilt: list[str] = []
    acc_len = 0
    in_conditional = False
    for idx, (body, delim) in enumerate(clauses):
        next_body = clauses[idx + 1][0] if idx + 1 < len(clauses) else ""
        is_last = idx == len(clauses) - 1
        acc_len += len(body)
        if body.startswith(_SUBORDINATE_CLAUSE_STARTS):
            in_conditional = True

        # Preserve explicit author ? or ! first
        if delim in ("？", "?"):
            punct = "？"
            acc_len = 0
            in_conditional = False
        elif delim in ("！", "!"):
            punct = "！"
            acc_len = 0
            in_conditional = False
        elif delim == "。":
            punct = "。"
            acc_len = 0
            in_conditional = False
        else:
            is_q = _is_direct_question_clause(body) or ("還是" in body and next_body.startswith("還是"))
            is_ex = any(k in body for k in _EXCLAMATION_KEYWORDS)
            next_is_turn = next_body.startswith(_DISCOURSE_SENTENCE_BREAK_STARTS) or (
                next_body.startswith("但") and acc_len >= 24
            )
            subordinate_hold = in_conditional or _is_subordinate_or_incomplete(body, next_body)

            if is_q and not body.startswith(("不管是", "無論是")):
                punct = "？"
                acc_len = 0
                in_conditional = False
            elif is_ex and (is_last or next_is_turn or (acc_len >= 24 and not subordinate_hold)):
                punct = "！"
                acc_len = 0
                in_conditional = False
            elif is_last:
                punct = "！" if any(body.endswith(w) for w in ("直接開始", "下次見", "跑起來", "非常耗神", "更有感")) else "。"
                acc_len = 0
                in_conditional = False
            elif next_is_turn and acc_len >= 22 and not subordinate_hold:
                punct = "。"
                acc_len = 0
                in_conditional = False
            elif acc_len >= 68 and not subordinate_hold:
                punct = "。"
                acc_len = 0
                in_conditional = False
            else:
                punct = "，"
                if not body.startswith(_SUBORDINATE_CLAUSE_STARTS) and any(k in body for k in ("就能", "就會", "才不會", "才會", "必須", "一定要", "千萬")):
                    in_conditional = False
        rebuilt.append(f"{body}{punct}")

    return replace_cjk_blanks("".join(rebuilt))


def reconstruct_expressive_spoken_text(
    spoken_clauses: list[str],
    display_clauses: list[str] | None = None,
    spoken_paragraph: str = "",
) -> str:
    """
    Builds prosody-rich spoken text for CosyVoice 3:
    - Uses raw `spoken_paragraph` (preserving author `？`, `！`, `。`) when available.
    - Otherwise repairs wrapped `clauses` without mid-word commas, then restores sentence prosody.
    """
    if spoken_paragraph and str(spoken_paragraph).strip():
        norm_p = to_spoken_tts_text(spoken_paragraph)
        return inject_conversational_prosody(norm_p)
    joined = join_spoken_clauses_naturally(spoken_clauses, display_clauses)
    return inject_conversational_prosody(joined)


def _split_chunk_by_commas(ch: str, max_chars: int, min_chars: int) -> list[str]:
    if len(ch) <= max_chars or ("，" not in ch and "、" not in ch):
        return [ch if ch[-1] in "。！？" else (ch + "。")]
    end_p = ch[-1] if ch[-1] in "。！？" else "。"
    core = ch[:-1] if ch[-1] in "。！？" else ch
    # Find comma `，` closest to character midpoint where both halves are >= min_chars (or >= 12 fallback)
    comma_positions = [m.start() for m in re.finditer(r"，", core)]
    if not comma_positions:
        comma_positions = [m.start() for m in re.finditer(r"、", core)]
    mid = len(core) // 2
    valid = [p for p in comma_positions if p >= min_chars and (len(core) - p - 1) >= min_chars]
    if not valid:
        valid = [p for p in comma_positions if p >= 10 and (len(core) - p - 1) >= 10]
    if not valid:
        return [core + end_p]
    best_p = min(valid, key=lambda p: abs(p - mid))
    left = core[:best_p].strip() + "。"
    right = core[best_p + 1 :].strip() + end_p
    return _split_chunk_by_commas(left, max_chars, min_chars) + _split_chunk_by_commas(right, max_chars, min_chars)


def split_expressive_sentences(text: str, max_chars: int = 64, min_chars: int = 16) -> list[str]:
    """
    Splits a beat's spoken text into natural CosyVoice 3 sentence chunks (`16–64` chars, strictly inside CosyVoice 3's
    `token_max_n=80` window and `>= 0.5 * prompt_len` lower bound, with zero mid-sentence `。！？` stop triggers).
    """
    s = inject_conversational_prosody(text)
    if not s:
        return []
    raw_chunks = [m.group(0).strip() for m in re.finditer(r"[^。！？!?]+[。！？!?]?", s) if m.group(0).strip()]

    refined: list[str] = []
    for ch in raw_chunks:
        refined.extend(_split_chunk_by_commas(ch, max_chars=max_chars, min_chars=min_chars))

    # Merge short fragments (< min_chars) into adjacent sentence WITHOUT leaving internal `。！？` stop punctuation!
    merged: list[str] = []
    for seg in refined:
        if merged and len(seg) < min_chars:
            prev = merged[-1]
            if prev.endswith("？") and len(prev) >= min_chars:
                merged.append(seg)
            else:
                final_p = "！" if ("！" in prev[-1:] or seg.endswith("！")) else ("？" if seg.endswith("？") else "。")
                prev_core = prev[:-1] if prev[-1] in "。！？" else prev
                seg_core = seg[:-1] if seg[-1] in "。！？" else seg
                merged[-1] = f"{prev_core}，{seg_core}{final_p}"
        else:
            merged.append(seg)
    if len(merged) >= 2 and len(merged[0]) < min_chars:
        first = merged.pop(0)
        next_s = merged[0]
        final_p = "！" if (first.endswith("！") and next_s[-1:] == "。") else (next_s[-1] if next_s[-1] in "。！？" else "。")
        first_core = first[:-1] if first[-1] in "。！？" else first
        next_core = next_s[:-1] if next_s[-1] in "。！？" else next_s
        merged[0] = f"{first_core}，{next_core}{final_p}"

    # Final safety scrub: guarantee zero internal sentence-stop punctuation (`。！？`) inside any single chunk
    clean_out: list[str] = []
    for x in merged:
        x = replace_cjk_blanks(x)
        if not x:
            continue
        end_p = x[-1] if x[-1] in "。！？" else "。"
        body = re.sub(r"[。！？!?]+", "，", x[:-1] if x[-1] in "。！？" else x).strip("， ")
        if body:
            clean_out.append(f"{body}{end_p}")
    return clean_out


def infer_expressive_voice_style(
    text: str,
    chapter_index: int = 2,
    beat_in_chap: int = 1,
    layout_type: str = "",
    fallback_style: str = "explainer",
) -> str:
    """
    Routes each beat or sentence to one of 7 real-human ICL emotional styles
    (`hook`, `question`, `warning`, `excited`, `explainer`, `warm`, `stocks`).
    """
    t = str(text or "")
    if "？" in t or "?" in t or _is_direct_question_clause(t):
        return "question"
    if chapter_index == 1 and beat_in_chap in (0, 7):
        return "hook"
    if chapter_index == 8 or any(k in t for k in ("感謝你看到這邊", "持續創作下去的動力", "我們下次見", "簡單理解成", "生活比喻", "隨身家教")):
        return "warm"
    if (
        chapter_index == 7
        or layout_type in ("before_after_workflow_card", "second_level_thinking_crowd", "app_squircles_strikethrough")
        or any(k in t for k in ("千萬不要", "千萬別", "最大的卡點", "誤區", "踩過", "耗神", "災難", "小心", "實際上我們不是"))
    ):
        return "warning"
    if (
        layout_type in ("animated_growth_curve", "slash_command_prompt_bar", "swarm_subagents_grid")
        or any(k in t for k in ("現在不用了", "直接幫你", "一行指令", "馬上跑起來", "自動幫你", "大幅省下", "一鍵", "直接開始"))
    ):
        return "excited"
    if (
        chapter_index == 6
        or layout_type in ("stocks_kpi_asymmetric", "stocks_four_pillars", "stocks_valuation_scenarios", "operating_leverage_chart")
        or any(k in t for k in ("月費", "訂閱成本", "顆星", "橫向比較", "財報", "毛利率", "現金流"))
    ):
        return "stocks"
    if beat_in_chap == 0:
        return "hook"
    return fallback_style if fallback_style in ("hook", "question", "warning", "excited", "explainer", "warm", "stocks") else "explainer"
