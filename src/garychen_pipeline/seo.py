from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx

from .config import ChannelBrand, CrawledSource, EpisodeScript, load_channel_brand, load_seo_defaults

# Tracking query parameters that pollute YouTube descriptions
TRACKING_QUERY_KEYS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "ref",
    "ref_src",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "si",
    "spm",
    "igsh",
}

# Authoritative documentation domains ranked first for description citations
AUTHORITATIVE_DOMAINS = (
    "docs.anthropic.com",
    "anthropic.com",
    "openai.com",
    "platform.openai.com",
    "modelcontextprotocol.io",
    "developer.mozilla.org",
    "docs.stripe.com",
    "supabase.com",
    "playwright.dev",
    "docs.github.com",
    "developers.googleblog.com",
    "ai.google.dev",
    "vercel.com",
    "cloudflare.com",
    "cursor.com",
    "drawio.com",
    "usebruno.com",
)

# Known high-search AI / engineering entities for automatic extraction & tag enrichment
KNOWN_SEO_ENTITIES: tuple[tuple[str, str], ...] = (
    ("claude code", "Claude Code"),
    ("claude", "Claude"),
    ("codex", "Codex"),
    ("mcp", "MCP"),
    ("model context protocol", "Model Context Protocol"),
    ("playwright", "Playwright"),
    ("supabase", "Supabase"),
    ("headroom", "Headroom"),
    ("webhook", "Webhook"),
    ("api", "API"),
    ("stripe", "Stripe"),
    ("bruno", "Bruno"),
    ("postman", "Postman"),
    ("draw.io", "draw.io"),
    ("drawio", "draw.io"),
    ("next ai draw.io", "Next AI Draw.io"),
    ("next-ai-draw-io", "Next AI Draw.io"),
    ("context engineering", "Context Engineering"),
    ("token", "Token 優化"),
    ("vibe coding", "Vibe Coding"),
    ("ai agent", "AI Agent"),
    ("github", "GitHub"),
    ("cursor", "Cursor"),
    ("openai", "OpenAI"),
    ("anthropic", "Anthropic"),
    ("gemini", "Gemini"),
    ("spec workflow", "Spec Workflow"),
    ("資料庫", "資料庫教學"),
    ("架構圖", "AI 畫架構圖"),
    ("流程圖", "AI 畫流程圖"),
    ("資安", "AI 資安"),
    ("自動化", "AI 自動化"),
)

CATEGORY_BASE_TAGS: dict[str, list[str]] = {
    "ai_agent": [
        "AI Agent",
        "AI Agent 教學",
        "Claude Code",
        "Claude Code 教學",
        "AI 工具",
        "AI 工具推薦",
        "AI 自動化",
        "AI 工作流",
        "MCP 教學",
        "非技術人學 AI",
        "AI 教學",
    ],
    "vibe_coding": [
        "Vibe Coding",
        "Vibe Coding 教學",
        "Claude Code",
        "Claude Code 教學",
        "AI 寫程式",
        "AI 開發工作流",
        "AI Agent",
        "AI 工具",
        "AI 教學",
        "程式開發",
    ],
    "ai_fundamentals": [
        "Vibe Coding",
        "Vibe Coding 基本功",
        "非技術人員 AI 教學",
        "AI 寫程式",
        "Claude Code",
        "AI Agent",
        "AI 入門",
        "AI 工具",
        "AI 教學",
        "從零學 AI",
    ],
    "us_stocks": [
        "美股分析",
        "美股財報",
        "AI 概念股",
        "財報分析",
        "投資教學",
        "美股投資",
    ],
}

CATEGORY_PILLAR_HASHTAGS: dict[str, list[str]] = {
    "ai_agent": ["#AIAgent", "#ClaudeCode", "#AI教學", "#VibeCoding"],
    "vibe_coding": ["#ClaudeCode", "#VibeCoding", "#AIAgent", "#AI教學"],
    "ai_fundamentals": ["#VibeCoding", "#AI教學", "#AIAgent", "#ClaudeCode"],
    "us_stocks": ["#美股", "#財報分析", "#AI概念股", "#投資"],
}

# Generic chapter phrases that benefit from natural entity anchoring for Google Key Moments
ABSTRACT_CHAPTER_HINTS = (
    "為什麼",
    "開場",
    "實機成果",
    "底層",
    "原理",
    "運作",
    "爆紅",
    "安裝",
    "上手",
    "對比",
    "比較",
    "工具",
    "基本功",
)


def visual_title_units(text: str) -> float:
    """Estimate YouTube display width in CJK units (CJK=1.0, ASCII=0.55)."""
    return round(sum(0.55 if ord(ch) < 128 else 1.0 for ch in (text or "")), 2)


def normalize_cjk_ascii_spacing(text: str) -> str:
    """Insert clean single spaces between CJK and ASCII tokens without breaking URLs or hashtags."""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not s:
        return ""
    # Protect hashtags like #NextAIDrawio and #AI教學
    protected: list[str] = []

    def _stash(m: re.Match) -> str:
        protected.append(m.group(0))
        return f"__SEO_TOK_{len(protected) - 1}__"

    s = re.sub(r"(?:https?://\S+|#[^\s#]+|@[A-Za-z0-9_.-]+)", _stash, s)
    s = re.sub(r"([\u4e00-\u9fff])([A-Za-z0-9$])", r"\1 \2", s)
    s = re.sub(r"([A-Za-z0-9%])([\u4e00-\u9fff])", r"\1 \2", s)
    s = re.sub(r"\s+([，。！？：；、）】」])", r"\1", s)
    s = re.sub(r"([（【「])\s+", r"\1", s)
    for idx, tok in enumerate(protected):
        s = s.replace(f"__SEO_TOK_{idx}__", tok)
    return re.sub(r"\s{2,}", " ", s).strip()


def clean_source_url(url: str) -> str:
    """Strip UTM / referral tracking params while preserving functional query strings."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        if not parsed.scheme or not parsed.netloc:
            return raw
        cleaned_qs = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=False)
            if k.lower() not in TRACKING_QUERY_KEYS and not k.lower().startswith("utm_")
        ]
        netloc = parsed.netloc
        # Normalize uppercase hostnames like APILayer.com -> apilayer.com
        if "@" not in netloc:
            netloc = netloc.lower()
        path = parsed.path or ""
        if path == "/" and not cleaned_qs:
            path = ""
        return urlunparse((parsed.scheme.lower(), netloc, path, "", urlencode(cleaned_qs), ""))
    except Exception:
        return raw


def _extract_github_stars(src: CrawledSource) -> int | None:
    """Return star count if this is a GitHub repository source, else None."""
    dom = (src.domain or "").lower()
    url_l = (src.url or "").lower()
    if "github.com" not in dom and "github.com" not in url_l:
        return None
    if "docs.github.com" in dom:
        return None
    blobs = [src.title or "", *(src.metrics or [])]
    for b in blobs:
        m = re.search(r"([\d,]+)\s*(?:★|stars?\b)", b, re.IGNORECASE)
        if m:
            try:
                return int(m.group(1).replace(",", ""))
            except ValueError:
                pass
    return None


def _is_noisy_github_mirror(src: CrawledSource) -> bool:
    blob = f"{src.title} {src.url}".lower()
    if "https-github.com-" in blob or "http-github.com-" in blob:
        return True
    if "github.com" in blob and any(k in blob for k in ("-mirror", "-backup", "-copy-of-")):
        return True
    return False


def filter_authoritative_sources(
    sources: list[CrawledSource],
    max_links: int = 4,
    min_github_stars: int = 50,
    context_text: str = "",
) -> list[CrawledSource]:
    """
    Filter & rank crawled sources for clean YouTube descriptions:
      - Drops low-star (< min_github_stars) GitHub noise & mirror repos
      - Strips UTM/referral tracking params
      - Deduplicates identical domains/paths (e.g. docs.x.ai and docs.x.ai/docs)
      - Prioritizes sources mentioned in the episode summary & authoritative official docs/repos
    """
    ctx_low = (context_text or "").lower()
    candidates: list[tuple[float, CrawledSource]] = []

    for idx, src in enumerate(sources):
        clean_u = clean_source_url(src.url)
        if not clean_u.startswith(("http://", "https://")):
            continue
        if _is_noisy_github_mirror(src):
            continue

        stars = _extract_github_stars(src)
        if stars is not None and stars < min_github_stars:
            continue

        dom = (urlparse(clean_u).netloc or src.domain or "").lower().removeprefix("www.")
        title_l = (src.title or "").lower()

        score = 50.0 - idx * 1.5
        if stars is not None:
            if stars >= 10000:
                score += 28.0
            elif stars >= 1000:
                score += 18.0
            else:
                score += 6.0
        if any(dom == ad or dom.endswith("." + ad) for ad in AUTHORITATIVE_DOMAINS):
            score += 24.0
        if "官方網站" in (src.title or "") or dom.startswith("docs.") or "/docs" in clean_u.lower():
            score += 12.0
        # Boost sources whose brand/domain stem appears in the episode title or summary
        dom_norm = re.sub(r"[^a-z0-9]+", "", dom)
        ctx_norm = re.sub(r"[^a-z0-9]+", "", ctx_low)
        dom_stem = dom.split(".")[0] if dom else ""
        dom_stem_norm = re.sub(r"[^a-z0-9]+", "", dom_stem)
        if len(dom_stem_norm) >= 4 and dom_stem_norm not in ("docs", "github", "www") and (dom_stem in ctx_low or dom_stem_norm in ctx_norm):
            score += 24.0
        if "官方網站" in (src.title or "") and dom_stem_norm and dom_stem_norm in ctx_norm:
            score += 18.0
        if any(tok in ctx_low for tok in re.findall(r"[a-z][a-z0-9.-]{3,}", title_l)[:3]):
            score += 8.0
        # Slight penalty for generic directory/aggregator sites when specific docs exist
        if "apilayer.com" in dom:
            score -= 18.0

        cleaned_src = src.model_copy(update={"url": clean_u, "domain": dom})
        candidates.append((score, cleaned_src))

    candidates.sort(key=lambda x: x[0], reverse=True)

    selected: list[CrawledSource] = []
    seen_urls: set[str] = set()
    seen_doc_hosts: set[str] = set()
    for _, src in candidates:
        u_key = src.url.rstrip("/").lower()
        if u_key in seen_urls:
            continue
        parsed = urlparse(src.url)
        host = parsed.netloc.lower().removeprefix("www.")
        # Avoid listing both docs.foo.ai and docs.foo.ai/docs
        if host != "github.com":
            if host in seen_doc_hosts and parsed.path.rstrip("/") in ("", "/docs", "/introduction"):
                continue
            seen_doc_hosts.add(host)
        seen_urls.add(u_key)
        selected.append(src)
        if len(selected) >= max_links:
            break
    return selected


def clean_chapter_title(raw: str) -> str:
    """Strip duplicate LLM chapter prefixes like `05 第5章 ` or `第 3 章：`."""
    s = (raw or "").strip()
    # Repeatedly strip leading numeric indices and `第X章` markers
    for _ in range(3):
        prev = s
        s = re.sub(r"^(?:\d{1,2}\s*[.、:：\-]?\s*)", "", s).strip()
        s = re.sub(r"^第\s*[0-9一二三四五六七八九十]+\s*章\s*[:：\-]?\s*", "", s).strip()
        s = re.sub(r"^Chapter\s*\d+\s*[:：\-]?\s*", "", s, flags=re.IGNORECASE).strip()
        if s == prev:
            break
    s = s.replace("『", "").replace("』", "").strip(" ：:-")
    return normalize_cjk_ascii_spacing(s)


def infer_primary_keyword(
    title: str,
    primary_entity: str = "",
    summary: str = "",
    hashtags: list[str] | None = None,
) -> str:
    """Infer the primary searchable keyword/entity for an episode."""
    ent = normalize_cjk_ascii_spacing(primary_entity).strip()
    if ent and len(ent) >= 2:
        return ent

    t = normalize_cjk_ascii_spacing(title)
    # Check compound phrase like `API 與 Webhook`
    m_pair = re.search(r"\b([A-Za-z][A-Za-z0-9.+-]{1,16}\s*[與和&/]\s*[A-Za-z][A-Za-z0-9.+-]{1,16})\b", t)
    if m_pair:
        return normalize_cjk_ascii_spacing(m_pair.group(1))

    # Pick the LEFTMOST non-generic English product/phrase (1-4 words) in the title
    skip_generic = {"ai", "ai agent", "vibe coding", "json", "token", "tokens", "shorts", "vs"}
    for m in re.finditer(r"\b([A-Za-z][A-Za-z0-9.+-]*(?:\s+[A-Za-z][A-Za-z0-9.+-]*){0,3})\b", t):
        cand = m.group(1).strip()
        if len(cand) >= 2 and cand.lower() not in skip_generic:
            return cand

    # Fallback to first non-generic hashtag
    for ht in hashtags or []:
        clean = str(ht).lstrip("#").strip()
        if clean.lower() not in ("ai", "ai教學", "aiagent", "vibecoding", "rickyhuang", "shorts"):
            return clean

    # Fallback to first clause of title
    head = re.split(r"[，,：:！？!?｜|]", t)[0].strip()
    return head[:16] if head else "AI Agent"


def optimize_long_title(title: str, primary_keyword: str, max_chars: int = 38) -> str:
    """
    Polish long video title for YouTube Search & mobile readability:
      - Clean CJK/ASCII spacing
      - Front-load primary keyword when a leading star-count prefix pushes it back & exceeds target length
      - Never corrupt valid concise titles
    """
    t = normalize_cjk_ascii_spacing(title)
    if not t:
        return t

    pk = normalize_cjk_ascii_spacing(primary_keyword)
    # If title starts with `8.1 萬星 ...` and exceeds target length, remove leading star hype so primary keyword leads
    if len(t) > max_chars or visual_title_units(t) > 29.0:
        m_star = re.match(r"^(?:\d+(?:\.\d+)?\s*[萬千]?\s*星(?:爆紅的?)?\s+)(.+)$", t)
        if m_star:
            candidate = m_star.group(1).strip()
            if len(candidate) >= 14 and (not pk or pk.lower() in candidate.lower()):
                t = candidate

    return t[:100].strip()


def optimize_short_title(short_title: str, long_title: str, primary_keyword: str) -> str:
    """Normalize Shorts title spacing, safe word-boundary length (<= 66 chars), and `#Shorts` suffix."""
    raw = (short_title or "").strip()
    if not raw:
        raw = f"{long_title[:24]}｜重點實測 #Shorts"
    has_shorts = bool(re.search(r"#shorts\b", raw, re.IGNORECASE))
    core = re.sub(r"\s*#shorts\b", "", raw, flags=re.IGNORECASE).strip()
    core = normalize_cjk_ascii_spacing(core)
    # Only trim if genuinely long (> 58 chars), and NEVER chop mid-ASCII-word
    if len(core) > 58:
        cut = core[:58]
        if core[58:59].isalnum():
            cut = re.sub(r"[A-Za-z0-9.+-]+$", "", cut)
        core = cut.rstrip(" ，,：:-")
    return f"{core} #Shorts" if (has_shorts or "#shorts" not in core.lower()) else core


def _short_keyword_anchor(primary_keyword: str) -> str:
    pk = normalize_cjk_ascii_spacing(primary_keyword).replace(" & ", "/").replace(" 與 ", "/")
    if len(pk) <= 18:
        return pk
    # Trim on word boundary only
    parts = pk.split()
    acc = ""
    for p in parts:
        cand = f"{acc} {p}".strip()
        if len(cand) > 18 and acc:
            break
        acc = cand
    return acc or pk[:18]


def _trim_complete_sentence(text: str, max_chars: int = 155) -> str:
    """Extract 1–2 complete sentences cleanly without ever chopping mid-word or mid-clause."""
    s = normalize_cjk_ascii_spacing(text)
    if len(s) <= max_chars:
        return s
    sents = [x.strip() for x in re.split(r"(?<=[。！？!?])", s) if x.strip()]
    if not sents:
        return s[:max_chars]
    out = sents[0]
    if len(out) <= max_chars:
        if len(sents) > 1 and len(out) + len(sents[1]) <= max_chars + 25:
            return out + sents[1]
        return out
    # First sentence alone exceeds max_chars -> trim at last Chinese comma/semicolon boundary
    clauses = [x.strip() for x in re.split(r"(?<=[，、；：])", out) if x.strip()]
    acc = ""
    for cl in clauses:
        if acc and len(acc) + len(cl) > max_chars:
            break
        acc += cl
    return (acc.rstrip("，、；：") + "。") if acc else out


def enrich_chapter_titles(
    chapter_titles: list[str],
    primary_keyword: str,
    summary: str = "",
) -> list[str]:
    """
    Clean chapter titles (strip `第X章` noise) and naturally anchor `primary_keyword`
    into 2–3 key chapters when abstract, boosting Google Key Moments indexing.
    """
    cleaned = [clean_chapter_title(c) for c in chapter_titles]
    pk = _short_keyword_anchor(primary_keyword)
    if not pk or not cleaned:
        return cleaned

    pk_tokens = [tok.lower() for tok in re.split(r"[\s與和/&]+", pk) if len(tok) >= 2]

    def _has_keyword(ch: str) -> bool:
        low = ch.lower()
        return any(tok in low for tok in pk_tokens) or any(
            k in low for k in ("claude", "codex", "mcp", "supabase", "api", "webhook", "headroom", "draw", "playwright", "token")
        )

    kw_hits = sum(1 for c in cleaned if _has_keyword(c))

    # 1. Anchor Chapter 1 (0:00) if purely abstract and short enough
    if cleaned and not _has_keyword(cleaned[0]):
        c0 = cleaned[0]
        if any(h in c0 for h in ("為什麼", "爆紅", "開場", "實機成果", "路線", "是什麼", "發貨", "翻車")):
            short_c0 = c0.replace("實機成果與路線", "實機成果").replace("為什麼會爆紅", "為什麼爆紅")
            cand = normalize_cjk_ascii_spacing(f"{pk}：{short_c0}" if "發貨" in short_c0 else f"{pk} {short_c0}")
            if visual_title_units(cand) <= 18.5:
                cleaned[0] = cand
                kw_hits += 1

    # 2. Ensure at least 2–3 chapters carry concrete searchable keywords (prefer principle/setup/comparison)
    if kw_hits < 2:
        for i in range(1, len(cleaned)):
            if _has_keyword(cleaned[i]):
                continue
            ci = cleaned[i]
            if any(h in ci for h in ("安裝", "設定", "接法", "實戰", "原理", "運作", "對比", "比較", "點餐", "外送")):
                if any(h in ci for h in ("對比", "比較")) and "claude code" in summary.lower() and "claude" not in pk.lower() and "/" not in pk:
                    cand = "跟 Claude Code 原生對比" if "原生" in ci else f"{pk} 工具比較與分工"
                elif any(h in ci for h in ("對比", "比較")):
                    cand = f"{pk} 工具比較與分工"
                else:
                    cand = normalize_cjk_ascii_spacing(f"{pk} {ci}")
                if visual_title_units(cand) <= 19.0:
                    cleaned[i] = cand
                    kw_hits += 1
                    if kw_hits >= 3:
                        break

    return cleaned


def fetch_youtube_suggest(
    query: str,
    hl: str = "zh-TW",
    gl: str = "TW",
    timeout_s: float = 2.5,
    max_items: int = 8,
) -> list[str]:
    """Fetch live Taiwanese YouTube Search autocomplete phrases (graceful empty fallback offline)."""
    q = (query or "").strip()
    if not q:
        return []
    try:
        r = httpx.get(
            "https://suggestqueries.google.com/complete/search",
            params={"client": "firefox", "ds": "yt", "hl": hl, "gl": gl, "q": q},
            timeout=timeout_s,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list) and len(data) >= 2 and isinstance(data[1], list):
                out: list[str] = []
                for item in data[1]:
                    s = str(item).strip()
                    if s and len(s) <= 40 and s not in out:
                        out.append(s)
                    if len(out) >= max_items:
                        break
                return out
    except Exception:
        pass
    return []


def _yt_tag_payload_len(tags: list[str]) -> int:
    """Approximate YouTube's internal 500-char tag byte/char accounting (quotes multi-word tags + commas)."""
    if not tags:
        return 0
    total = 0
    for i, t in enumerate(tags):
        if i > 0:
            total += 1
        total += len(t) + (2 if " " in t else 0)
    return total


SIMPLIFIED_REJECT_MARKERS = (
    "怎么",
    "视频",
    "软件",
    "教程",
    "免费",
    "代码",
    "图像",
    "电脑",
    "服务器",
    "数据库",
    "网络",
    "项目",
    "实战",
)
UNRELATED_SUGGEST_BRANDS = ("whatsapp", "wechat", "line messaging", "telegram bot", "discord", "minecraft", "roblox", "3d")


def _is_relevant_tw_suggestion(sug: str, primary_keyword: str, blob_low: str) -> bool:
    low = (sug or "").strip().lower()
    if not low or len(low) > 32:
        return False
    if any(m in low for m in SIMPLIFIED_REJECT_MARKERS):
        return False
    for ub in UNRELATED_SUGGEST_BRANDS:
        if ub in low and ub not in blob_low:
            return False
    # Must match a distinctive (non-generic) token from primary_keyword
    distinct = [
        tok.lower()
        for tok in re.split(r"[\s與和/&]+", primary_keyword)
        if len(tok) >= 3 and tok.lower() not in ("ai", "next", "the", "app", "api", "for")
    ]
    if not distinct:
        distinct = [tok.lower() for tok in re.split(r"[\s與和/&]+", primary_keyword) if len(tok) >= 2]
    return any(tok in low for tok in distinct)


def build_seo_tags(
    title: str,
    primary_keyword: str,
    secondary_keywords: list[str] | None = None,
    hashtags: list[str] | None = None,
    category: str = "ai_agent",
    summary: str = "",
    brand: ChannelBrand | None = None,
    use_youtube_suggest: bool = False,
    max_tags: int = 24,
    max_payload_chars: int = 465,
) -> list[str]:
    """
    Build 16–24 high-intent bilingual YouTube tags within YouTube's 500-char ceiling:
      1. Primary keyword + Taiwanese search-intent modifiers (教學 / 實測 / 入門 / 怎麼用)
      2. LLM-supplied secondary keywords
      3. Optional live YouTube zh-TW autocomplete long-tail queries (filtered for TW Traditional & topic relevance)
      4. Extracted tool/domain entities present in title & summary
      5. Cleaned hashtags & category pillar search terms
      6. Brand anchor & current-year freshness tag
    """
    brand = brand or load_channel_brand()
    pk = normalize_cjk_ascii_spacing(primary_keyword).replace(" & ", " 與 ").strip()
    blob_low = f"{title} {summary}".lower()

    raw_pool: list[str] = []

    if pk:
        raw_pool.extend(
            [
                pk,
                f"{pk} 教學",
                f"{pk} 實測" if ("實測" in blob_low or "拆解" in blob_low) else f"{pk} 新手教學",
                f"{pk} 怎麼用",
                f"{pk} 入門",
            ]
        )
        # Split compound primary keyword like `API 與 Webhook` into individual searchable entities too
        if " 與 " in pk or "/" in pk:
            for part in re.split(r"\s*[與和/&]\s*", pk):
                part = part.strip()
                if len(part) >= 2:
                    raw_pool.extend([part, f"{part} 教學"])

    for kw in secondary_keywords or []:
        c = normalize_cjk_ascii_spacing(str(kw).lstrip("#")).strip()
        if c:
            raw_pool.append(c)

    if use_youtube_suggest and pk:
        for q in (pk, f"{pk} 教學"):
            for sug in fetch_youtube_suggest(q, max_items=6):
                if _is_relevant_tw_suggestion(sug, pk, blob_low):
                    raw_pool.append(sug)

    for needle, canonical in KNOWN_SEO_ENTITIES:
        if needle in blob_low:
            raw_pool.append(canonical)

    for ht in hashtags or []:
        clean_h = str(ht).lstrip("#").strip()
        if clean_h and clean_h.lower() not in ("garychen", "shorts"):
            raw_pool.append(clean_h)

    raw_pool.extend(CATEGORY_BASE_TAGS.get(category, CATEGORY_BASE_TAGS["ai_agent"]))

    year_str = str(dt.datetime.now().year)
    raw_pool.extend([brand.name, f"AI 教學 {year_str}"])

    deduped: list[str] = []
    seen_norm: set[str] = set()
    for item in raw_pool:
        clean = re.sub(r"[#<>\"'`]", "", str(item)).strip()
        clean = re.sub(r"\s+", " ", clean)
        if not clean or len(clean) < 2 or len(clean) > 42:
            continue
        norm_key = re.sub(r"\s+", "", clean).lower()
        if norm_key in seen_norm:
            continue
        candidate_list = [*deduped, clean]
        if len(candidate_list) > max_tags or _yt_tag_payload_len(candidate_list) > max_payload_chars:
            continue
        seen_norm.add(norm_key)
        deduped.append(clean)

    return deduped


def _to_hashtag(term: str) -> str:
    clean = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", (term or "").lstrip("#"))
    return f"#{clean}" if clean else ""


def select_seo_hashtags(
    primary_keyword: str,
    raw_hashtags: list[str] | None,
    category: str = "ai_agent",
    brand: ChannelBrand | None = None,
    max_count: int = 5,
) -> list[str]:
    """
    Select exactly `max_count` (default 5, matching @garychenai sweet spot) hashtags:
      - Slots 1–3 (displayed above YouTube video title): Topic primary + core ecosystem + broad pillar
      - Slot 4: Supporting pillar / search intent
      - Slot 5: Channel brand anchor (`#RickyHuang`) for cross-video discovery
    """
    brand = brand or load_channel_brand()
    brand_ht = brand.hashtag if brand.hashtag.startswith("#") else f"#{brand.hashtag}"

    ordered: list[str] = []
    seen: set[str] = set()

    def _add(ht_raw: str) -> None:
        ht = _to_hashtag(ht_raw)
        if not ht or len(ht) < 3:
            return
        low = ht.lower()
        if low in ("#garychen", "#shorts"):
            return
        if low in seen:
            return
        seen.add(low)
        ordered.append(ht)

    # Slot 1: primary keyword hashtag
    if primary_keyword:
        pk_parts = [p.strip() for p in re.split(r"\s*[與和/&]\s*", primary_keyword) if p.strip()]
        if pk_parts:
            _add(pk_parts[0])
            if len(pk_parts) > 1:
                _add(pk_parts[1])

    # Next: LLM / existing episode hashtags (excluding brand tag so brand goes in final slot)
    for h in raw_hashtags or []:
        if _to_hashtag(str(h)).lower() != brand_ht.lower():
            _add(str(h))

    # Fill with category pillars
    for ph in CATEGORY_PILLAR_HASHTAGS.get(category, CATEGORY_PILLAR_HASHTAGS["ai_agent"]):
        _add(ph)

    # Reserve last slot for brand hashtag so top-3 above-title slots stay 100% search-focused
    top_n = max(1, max_count - 1)
    final = ordered[:top_n]
    if brand_ht and brand_ht.lower() not in {x.lower() for x in final}:
        final.append(brand_ht)
    return final[:max_count]


def extract_pinned_comment_question(script: EpisodeScript, primary_keyword: str = "") -> str:
    """Return script's engagement question or extract the audience question from Chapter 8."""
    if script.pinned_comment_question and len(script.pinned_comment_question.strip()) >= 12:
        return script.pinned_comment_question.strip()

    # Look at the last 3 beats (Ch 8 beat 6-8) for the audience interaction question
    tail_beats = script.beats[-3:] if script.beats else []
    for b in reversed(tail_beats):
        blob = " ".join(b.clauses or [])
        if "？" in blob:
            for sent in re.split(r"[。！]", blob):
                sent = sent.strip()
                if "？" in sent and any(k in sent for k in ("留言", "你", "大家", "遇過", "平常", "最想", "打算", "卡")):
                    q_part = sent[: sent.find("？") + 1].strip(" ，,、")
                    if 10 <= len(q_part) <= 90:
                        return q_part

    pk = primary_keyword or infer_primary_keyword(script.title, summary=script.youtube_description_summary)
    return f"你平常在用 {pk} 或 AI 工作流時，最常卡在哪一個步驟？歡迎在下方留言跟我分享，我會挑大家最常問的做下一集實戰拆解！"


def build_long_engagement_comment(
    script: EpisodeScript,
    brand: ChannelBrand | None = None,
    primary_keyword: str = "",
) -> str:
    brand = brand or load_channel_brand()
    q = extract_pinned_comment_question(script, primary_keyword=primary_keyword)
    return (
        f"💬 {q}\n\n"
        f"📚 本集完整筆記與提示詞模板都整理在我的 Skool 社群：{brand.skool_cta}"
    )


def build_long_description(
    script: EpisodeScript,
    chapter_lines: list[str],
    sources: list[CrawledSource],
    brand: ChannelBrand | None = None,
    seo_cfg: dict[str, Any] | None = None,
) -> str:
    """
    Build SEO-optimized YouTube long-video description:
      - `seo_first` (default for new-channel cold start): above-the-fold keyword summary first, Skool CTA immediately below
      - `skool_first`: matches mature @garychenai layout (Skool line 1 -> `--` -> summary)
      - Clean keyword-enriched timestamps (`0:00` start)
      - Authoritative, UTM-free, high-signal citations only (<= 4 links)
      - Accurate clickable channel URL (`brand.url` = `@rickyhuang-g9l`), never wrong `@rickyhuang` mention
      - Exactly 5 ordered hashtags (top 3 display above title)
    """
    brand = brand or load_channel_brand()
    seo_cfg = seo_cfg or load_seo_defaults()

    is_stocks = script.category == "us_stocks"
    lead_mode = str(seo_cfg.get("description_lead_mode", "seo_first")).strip().lower()
    summary_txt = normalize_cjk_ascii_spacing(script.youtube_description_summary)

    if is_stocks:
        top_block = [summary_txt]
    elif lead_mode == "skool_first":
        top_block = [
            f"加入我的 Skool，查看完整文章還有提示詞模板：{brand.skool_cta}",
            "--",
            summary_txt,
        ]
    else:
        top_block = [
            summary_txt,
            "",
            f"📚 加入我的 Skool 社群，領取本集完整文章與提示詞模板：{brand.skool_cta}",
        ]

    clean_sources = filter_authoritative_sources(
        sources,
        max_links=int(seo_cfg.get("max_source_links", 4)),
        min_github_stars=int(seo_cfg.get("min_github_stars_for_desc", 50)),
        context_text=f"{script.title} {summary_txt}",
    )
    src_lines = [f"- {s.title}：{s.url}" for s in clean_sources]

    pk = script.primary_keyword or infer_primary_keyword(
        script.title, summary=summary_txt, hashtags=script.hashtags
    )
    hashtags = select_seo_hashtags(
        primary_keyword=pk,
        raw_hashtags=script.hashtags,
        category=script.category,
        brand=brand,
        max_count=int(seo_cfg.get("max_hashtags", 5)),
    )

    footer_block = (
        [
            f"📢 追蹤 {brand.first_name} 聊美股：{brand.url}",
            "👍 覺得有幫助請按讚、訂閱、開小鈴鐺！",
            "",
            "⚠️ 免責聲明：本頻道內容僅供參考，不構成投資建議。投資有風險，請自行判斷。",
        ]
        if is_stocks
        else [
            f"📢 追蹤 {brand.name} 頻道：{brand.url}",
            "👍 覺得有幫助請按讚、訂閱、開小鈴鐺！",
        ]
    )

    blocks: list[str] = [
        *top_block,
        "",
        "📌 時間戳",
        *chapter_lines,
    ]
    if src_lines:
        blocks.extend(
            [
                "",
                "🔗 本集官方資源與查證來源",
                *src_lines,
            ]
        )
    blocks.extend(
        [
            "",
            *footer_block,
            "",
            " ".join(hashtags),
        ]
    )
    return "\n".join(blocks).strip()


def build_short_metadata(
    script: EpisodeScript,
    long_url: str,
    long_title: str,
    long_tags: list[str],
    brand: ChannelBrand | None = None,
) -> dict[str, Any]:
    """Build rich, search-friendly YouTube Shorts title, description, hashtags, and tags."""
    brand = brand or load_channel_brand()
    pk = script.primary_keyword or infer_primary_keyword(
        script.title, summary=script.youtube_description_summary, hashtags=script.hashtags
    )
    short_title = optimize_short_title(script.short_title, long_title=long_title, primary_keyword=pk)

    # Concise topic summary for Shorts description (1–2 complete sentences, never chopped mid-word)
    raw_short_desc = normalize_cjk_ascii_spacing(script.short_description)
    if not raw_short_desc or "👇 點擊左下角" in raw_short_desc:
        raw_short_desc = _trim_complete_sentence(script.youtube_description_summary, max_chars=155) or long_title

    base_hts = select_seo_hashtags(
        primary_keyword=pk,
        raw_hashtags=script.short_hashtags or script.hashtags,
        category=script.category,
        brand=brand,
        max_count=4,
    )
    short_hts = ["#Shorts", *[h for h in base_hts if h.lower() != "#shorts"]][:5]

    desc_lines = [
        f"{raw_short_desc}",
        "",
        "👇 點擊左下角「關聯影片」看完整 15 分鐘實戰教學！",
    ]
    if long_url:
        desc_lines.append(f"📺 完整長片：《{long_title}》\n{long_url}")
    desc_lines.extend(
        [
            f"📚 完整筆記與提示詞模板：{brand.skool_cta}",
            "",
            " ".join(short_hts),
        ]
    )
    short_desc = "\n".join(desc_lines).strip()

    # Build Shorts tags safely under YouTube's 500-char limit
    short_tags: list[str] = []
    seen: set[str] = set()
    for t in [*long_tags, "Shorts", "YouTube Shorts", "AI 短片"]:
        norm = re.sub(r"\s+", "", t).lower()
        if norm in seen:
            continue
        cand = [*short_tags, t]
        if len(cand) > 25 or _yt_tag_payload_len(cand) > 470:
            continue
        seen.add(norm)
        short_tags.append(t)

    return {
        "short_title": short_title,
        "short_description": short_desc,
        "short_hashtags": short_hts,
        "short_tags": short_tags,
    }


def parse_vtt_beat_timestamps(ep_dir: Path, script: EpisodeScript) -> list[str]:
    """
    Reconstruct accurate `0:00 ...` chapter lines from existing `youtube_publish_pack.md`
    (preserving exact mastered audio timestamps) or `long_subtitles.vtt` when refreshing metadata.
    """
    pk = script.primary_keyword or infer_primary_keyword(
        script.title, summary=script.youtube_description_summary, hashtags=script.hashtags
    )
    raw_titles = [
        clean_chapter_title(c)
        for c in (script.chapters or [])
    ]
    if not raw_titles and script.beats:
        seen_c: dict[int, str] = {}
        for b in script.beats:
            if b.chapter_index not in seen_c:
                seen_c[b.chapter_index] = clean_chapter_title(b.chapter_title)
        raw_titles = [t for _, t in sorted(seen_c.items())]

    enriched_titles = enrich_chapter_titles(raw_titles, primary_keyword=pk, summary=script.youtube_description_summary)

    # Extract timestamps from existing publish pack if present
    ts_list: list[str] = []
    pub_md = ep_dir / "youtube_publish_pack.md"
    if pub_md.is_file():
        txt = pub_md.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r"(?m)^(\d{1,2}:\d{2}(?::\d{2})?)\s+(.+)$", txt):
            ts_list.append(m.group(1))

    if len(ts_list) >= len(enriched_titles) and enriched_titles:
        ts_list[0] = "0:00"
        return [f"{ts_list[i]} {enriched_titles[i]}" for i in range(len(enriched_titles))]

    # Fallback: estimate chapter timestamps evenly from VTT total duration
    total_sec = 840.0
    vtt_p = ep_dir / "long_subtitles.vtt"
    if vtt_p.is_file():
        matches = re.findall(r"-->\s*(\d{2}):(\d{2}):(\d{2})\.\d+", vtt_p.read_text(encoding="utf-8", errors="ignore"))
        if matches:
            h, m, s = map(int, matches[-1])
            total_sec = max(60.0, h * 3600 + m * 60 + s)
    n = max(1, len(enriched_titles))
    out: list[str] = []
    for i, ct in enumerate(enriched_titles):
        sec = 0 if i == 0 else int(round(total_sec * (i / n)))
        mm, ss = divmod(sec, 60)
        hh, mm = divmod(mm, 60)
        ts = f"{hh}:{mm:02d}:{ss:02d}" if hh > 0 else f"{mm}:{ss:02d}"
        out.append(f"{ts} {ct}")
    return out


def refresh_episode_seo_pack(
    ep_dir: Path,
    use_youtube_suggest: bool | None = None,
    write_files: bool = True,
) -> dict[str, Any]:
    """
    Upgrade an episode directory's SEO metadata (works on both newly generated and legacy episodes):
      - Polishes long title, primary_keyword, secondary_keywords, seo_tags, hashtags, chapters, short metadata
      - Rewrites `episode_script.json`, `youtube_publish_pack.md`, and `run_summary.json` (when `write_files=True`)
      - Returns full resolved metadata dict + SEO audit scorecard
    """
    ep_dir = Path(ep_dir).resolve()
    script_p = ep_dir / "episode_script.json"
    if not script_p.is_file():
        raise FileNotFoundError(f"Missing episode_script.json in {ep_dir}")

    script = EpisodeScript.model_validate_json(script_p.read_text(encoding="utf-8"))
    sources_p = ep_dir / "crawled_sources.json"
    sources: list[CrawledSource] = []
    if sources_p.is_file():
        sources = [CrawledSource.model_validate(x) for x in json.loads(sources_p.read_text(encoding="utf-8"))]

    brand = load_channel_brand()
    seo_cfg = load_seo_defaults()
    do_suggest = bool(seo_cfg.get("enable_youtube_suggest", True)) if use_youtube_suggest is None else use_youtube_suggest

    topic_entity = ""
    topic_p = ep_dir / "topic.json"
    if topic_p.is_file():
        try:
            topic_entity = str(json.loads(topic_p.read_text(encoding="utf-8")).get("primary_entity") or "").strip()
        except Exception:
            pass

    pk = script.primary_keyword or infer_primary_keyword(
        script.title, primary_entity=topic_entity, summary=script.youtube_description_summary, hashtags=script.hashtags
    )
    pk = normalize_cjk_ascii_spacing(pk).replace(" & ", " 與 ")
    long_title = optimize_long_title(
        script.title,
        primary_keyword=pk,
        max_chars=int(seo_cfg.get("target_title_max_chars", 38)),
    )
    hashtags = select_seo_hashtags(
        primary_keyword=pk,
        raw_hashtags=script.hashtags,
        category=script.category,
        brand=brand,
        max_count=int(seo_cfg.get("max_hashtags", 5)),
    )
    tags = build_seo_tags(
        title=long_title,
        primary_keyword=pk,
        secondary_keywords=script.secondary_keywords,
        hashtags=[*hashtags, *(script.hashtags or [])],
        category=script.category,
        summary=script.youtube_description_summary,
        brand=brand,
        use_youtube_suggest=do_suggest,
        max_tags=int(seo_cfg.get("target_tags_max", 24)),
    )

    chapter_lines = parse_vtt_beat_timestamps(ep_dir, script)
    enriched_ch_names = [re.sub(r"^\d{1,2}:\d{2}(?::\d{2})?\s+", "", ln).strip() for ln in chapter_lines]

    pinned_q = extract_pinned_comment_question(script, primary_keyword=pk)

    # Check if already uploaded so short description can embed real long_url
    long_url = ""
    rep_p = ep_dir / "youtube_upload_report.json"
    if rep_p.is_file():
        try:
            rep_d = json.loads(rep_p.read_text(encoding="utf-8"))
            long_url = str((rep_d.get("long") or {}).get("url") or "")
        except Exception:
            pass

    updated_script = script.model_copy(
        update={
            "title": long_title,
            "primary_keyword": pk,
            "seo_tags": tags,
            "hashtags": hashtags,
            "chapters": [f"{i + 1:02d} {t}" for i, t in enumerate(enriched_ch_names)],
            "pinned_comment_question": pinned_q,
        }
    )

    long_desc = build_long_description(
        script=updated_script,
        chapter_lines=chapter_lines,
        sources=sources,
        brand=brand,
        seo_cfg=seo_cfg,
    )
    short_meta = build_short_metadata(
        script=updated_script,
        long_url=long_url,
        long_title=long_title,
        long_tags=tags,
        brand=brand,
    )
    updated_script = updated_script.model_copy(
        update={
            "short_title": short_meta["short_title"],
            "short_description": short_meta["short_description"],
            "short_hashtags": short_meta["short_hashtags"],
            "short_cta_target_title": long_title,
        }
    )

    playlist_name = (seo_cfg.get("playlists") or {}).get(updated_script.category, "")
    category_id = str(seo_cfg.get("category_id", "27"))

    if write_files:
        script_p.write_text(updated_script.model_dump_json(indent=2), encoding="utf-8")

        md_lines = [
            f"# {long_title}",
            "",
            "## 🎯 SEO 關鍵字與上傳參數",
            f"- **主關鍵字**：`{pk}`",
            f"- **YouTube 分類**：`categoryId={category_id}`（Education）",
            f"- **建議播放清單**：`{playlist_name}`",
            f"- **YouTube Tags ({len(tags)} 個 / {_yt_tag_payload_len(tags)} 字元)**：`{', '.join(tags)}`",
            "",
            "## 📺 長片 YouTube 資訊欄 (直接複製貼上)",
            "```text",
            long_desc,
            "```",
            "",
            "## 💬 長片置頂互動留言",
            "```text",
            build_long_engagement_comment(updated_script, brand=brand, primary_keyword=pk),
            "```",
            "",
            "## 📱 對應推流 Shorts 標題、資訊欄與關聯設定",
            f"- **Shorts 標題**：`{short_meta['short_title']}`",
            f"- **關聯影片 (Related Video)**：請於 YouTube Studio 將本支 Shorts 的「關聯影片」綁定長片《{long_title}》",
            "```text",
            short_meta["short_description"],
            "```",
            "",
        ]
        (ep_dir / "youtube_publish_pack.md").write_text("\n".join(md_lines), encoding="utf-8")

        summary_p = ep_dir / "run_summary.json"
        if summary_p.is_file():
            try:
                cur_s = json.loads(summary_p.read_text(encoding="utf-8"))
                cur_s["long_title"] = long_title
                cur_s["short_title"] = short_meta["short_title"]
                cur_s["primary_keyword"] = pk
                cur_s["seo_category_id"] = category_id
                cur_s["seo_tags_count"] = len(tags)
                cur_s["seo_playlist"] = playlist_name
                tmp_s = summary_p.with_suffix(".json.tmp")
                tmp_s.write_text(json.dumps(cur_s, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp_s.replace(summary_p)
            except Exception:
                pass

    audit = audit_episode_seo(
        ep_dir=ep_dir,
        script=updated_script,
        long_desc=long_desc,
        short_desc=short_meta["short_description"],
        tags=tags,
    )

    return {
        "episode_id": updated_script.episode_id,
        "category": updated_script.category,
        "category_id": category_id,
        "playlist_name": playlist_name,
        "primary_keyword": pk,
        "long_title": long_title,
        "long_description": long_desc,
        "long_tags": tags,
        "hashtags": hashtags,
        "chapter_lines": chapter_lines,
        "long_engagement_comment": build_long_engagement_comment(updated_script, brand=brand, primary_keyword=pk),
        **short_meta,
        "seo_audit": audit,
    }


def _token_overlap_ratio(a: str, b: str) -> float:
    toks_a = set(re.findall(r"[A-Za-z0-9.+-]{2,}|[\u4e00-\u9fff]{2}", (a or "").lower()))
    toks_b = set(re.findall(r"[A-Za-z0-9.+-]{2,}|[\u4e00-\u9fff]{2}", (b or "").lower()))
    if not toks_a or not toks_b:
        return 0.0
    return len(toks_a & toks_b) / max(1, min(len(toks_a), len(toks_b)))


def audit_episode_seo(
    ep_dir: Path,
    script: EpisodeScript | None = None,
    long_desc: str | None = None,
    short_desc: str | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """
    Quantitative 0–100 YouTube SEO Audit Scorecard for an episode directory.
    Used by `qa_v4_forensic.py`, `upload_to_youtube.py`, and unit tests.
    """
    ep_dir = Path(ep_dir).resolve()
    if script is None:
        script_p = ep_dir / "episode_script.json"
        if not script_p.is_file():
            return {"score": 0, "grade": "F", "error": f"Missing {script_p}"}
        script = EpisodeScript.model_validate_json(script_p.read_text(encoding="utf-8"))

    if long_desc is None:
        pub_p = ep_dir / "youtube_publish_pack.md"
        if pub_p.is_file():
            txt = pub_p.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"## 📺.*?```text\s*\n(.*?)\n```", txt, re.DOTALL)
            if not m:
                m = re.search(r"```text\s*\n(.*?)\n```", txt, re.DOTALL)
            long_desc = m.group(1).strip() if m else ""
        else:
            long_desc = ""

    if short_desc is None:
        short_desc = script.short_description or ""
        if not short_desc and (ep_dir / "youtube_publish_pack.md").is_file():
            txt = (ep_dir / "youtube_publish_pack.md").read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"## 📱.*?```text\s*\n(.*?)\n```", txt, re.DOTALL)
            if m:
                short_desc = m.group(1).strip()

    pk = script.primary_keyword or infer_primary_keyword(
        script.title, summary=script.youtube_description_summary, hashtags=script.hashtags
    )
    pk_tokens = [tok.lower() for tok in re.split(r"[\s與和/&]+", pk) if len(tok) >= 2]

    if tags is None:
        tags = list(script.seo_tags or [])

    checks: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []

    def _rec(name: str, passed: bool, weight: int, detail: str) -> None:
        checks[name] = {"ok": passed, "weight": weight, "detail": detail}
        if not passed:
            warnings.append(f"{name}: {detail}")

    # 1. Title length & visual width (10 pts)
    t_len = len(script.title)
    t_vis = visual_title_units(script.title)
    _rec(
        "title_length",
        16 <= t_len <= 42 and t_vis <= 31.0,
        10,
        f"len={t_len} chars, visual={t_vis} CJK units",
    )

    # 2. Primary keyword front-loaded in title (10 pts)
    t_low = script.title.lower()
    pk_pos = min((t_low.find(tok) for tok in pk_tokens if tok in t_low), default=-1)
    _rec(
        "title_keyword_frontload",
        0 <= pk_pos <= 16,
        10,
        f"pk='{pk}' starts at idx={pk_pos}",
    )

    # 3. Title vs Thumbnail complementarity (8 pts)
    thumb_txt = f"{script.thumbnail_line1} {script.thumbnail_line2}".strip()
    overlap = round(_token_overlap_ratio(script.title, thumb_txt), 2)
    _rec(
        "title_thumbnail_complement",
        overlap < 0.72,
        8,
        f"overlap={overlap} (thumb='{thumb_txt}')",
    )

    # 4. Opening 30s transcript mentions primary keyword (8 pts)
    open_txt = " ".join(" ".join(b.clauses) for b in (script.beats[:2] if script.beats else [])).lower()
    open_hit = any(tok in open_txt for tok in pk_tokens) if pk_tokens else True
    _rec(
        "opening_30s_keyword",
        open_hit,
        8,
        f"pk='{pk}' in beat_01..02={open_hit}",
    )

    # 5. Above-the-fold description (first 160 chars) contains primary keyword (10 pts)
    fold = (long_desc or "")[:160].lower()
    fold_hit = any(tok in fold for tok in pk_tokens) if pk_tokens else bool(fold)
    _rec(
        "description_above_fold",
        fold_hit and not fold.startswith("加入我的 skool"),
        10,
        f"pk_in_first_160={fold_hit}, starts_with_skool={fold.startswith('加入我的 skool')}",
    )

    # 6. Chapters valid (`0:00` start, >=6, no `第X章` dup, >=2 keyword-bearing) (10 pts)
    chap_matches = re.findall(r"(?m)^(\d{1,2}:\d{2}(?::\d{2})?)\s+(.+)$", long_desc or "")
    has_zero = bool(chap_matches and chap_matches[0][0] in ("0:00", "00:00"))
    no_dup_prefix = not any(re.search(r"第\s*\d+\s*章", title_c) for _, title_c in chap_matches)
    kw_chaps = sum(
        1
        for _, tc in chap_matches
        if any(tok in tc.lower() for tok in [*pk_tokens, "claude", "codex", "mcp", "api", "webhook", "supabase", "token"])
    )
    _rec(
        "chapters_seo",
        has_zero and len(chap_matches) >= 6 and no_dup_prefix and kw_chaps >= 2,
        10,
        f"count={len(chap_matches)}, zero_start={has_zero}, clean_prefix={no_dup_prefix}, kw_chaps={kw_chaps}",
    )

    # 7. Hashtags optimal (3–5, no #GaryChen) (8 pts)
    desc_hts = re.findall(r"#[^\s#]+", long_desc or "")
    ht_ok = 3 <= len(desc_hts) <= 5 and all(h.lower() != "#garychen" for h in desc_hts)
    _rec("hashtags_optimal", ht_ok, 8, f"count={len(desc_hts)}, tags={desc_hts}")

    # 8. YouTube Tags coverage & safety (10 pts)
    tag_chars = _yt_tag_payload_len(tags)
    _rec(
        "youtube_tags",
        14 <= len(tags) <= 25 and tag_chars <= 490,
        10,
        f"count={len(tags)}, yt_chars={tag_chars}/500",
    )

    # 9. External links clean (no UTM, no low-star spam, <= 5 non-channel/skool links) (8 pts)
    all_urls = re.findall(r"https?://\S+", long_desc or "")
    ext_urls = [u for u in all_urls if "skool.com" not in u.lower() and "youtube.com/@rickyhuang" not in u.lower()]
    has_utm = any("utm_" in u.lower() for u in all_urls)
    has_low_star = bool(re.search(r"\([1-4]?\d\s*★\)", long_desc or ""))
    has_mirror = any("https-github.com-" in u.lower() for u in all_urls)
    _rec(
        "sources_clean",
        (not has_utm) and (not has_low_star) and (not has_mirror) and len(ext_urls) <= 5,
        8,
        f"ext_links={len(ext_urls)}, utm={has_utm}, low_star={has_low_star}, mirror={has_mirror}",
    )

    # 10. Accurate channel handle (no wrong `@rickyhuang` without `-g9l`) (6 pts)
    wrong_handle = bool(re.search(r"@rickyhuang(?!-g9l)\b", long_desc or "", re.IGNORECASE))
    _rec("channel_handle_accurate", not wrong_handle, 6, f"wrong_handle_found={wrong_handle}")

    # 11. CC subtitles present (6 pts)
    long_vtt_ok = (ep_dir / "long_subtitles.vtt").is_file() and (ep_dir / "long_subtitles.vtt").stat().st_size > 100
    short_vtt_ok = (ep_dir / "short_subtitles.vtt").is_file() and (ep_dir / "short_subtitles.vtt").stat().st_size > 50
    _rec("captions_vtt", long_vtt_ok and short_vtt_ok, 6, f"long_vtt={long_vtt_ok}, short_vtt={short_vtt_ok}")

    # 12. Shorts SEO completeness (6 pts)
    sh_title_ok = "#shorts" in (script.short_title or "").lower() and len(script.short_title or "") <= 68
    sh_desc_ok = len(short_desc or "") >= 70 and "#shorts" in (short_desc or "").lower()
    _rec(
        "shorts_seo",
        sh_title_ok and sh_desc_ok,
        6,
        f"short_title_len={len(script.short_title or '')}, short_desc_len={len(short_desc or '')}",
    )

    score = sum(v["weight"] for v in checks.values() if v["ok"])
    grade = "A+" if score >= 95 else ("A" if score >= 88 else ("B" if score >= 75 else ("C" if score >= 60 else "D")))
    return {
        "episode_id": script.episode_id,
        "primary_keyword": pk,
        "score": score,
        "grade": grade,
        "checks": checks,
        "warnings": warnings,
    }
