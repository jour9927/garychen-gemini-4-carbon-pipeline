from __future__ import annotations

import datetime as dt
import json
import re
from typing import Literal
from urllib.parse import urlparse

import httpx

from .config import REF_CHANNEL_DIR, TopicCandidate

AICategory = Literal["ai_agent", "vibe_coding", "ai_fundamentals"]
AIArchetype = Literal["agent_guide", "skill_workflow", "vibe_fundamentals", "official_playbook"]

# Generic SDKs, listicles, or noisy repos that @garychenai avoids in favor of concrete workflows/tools
SKIP_REPO_NAMES = {
    "langchain",
    "llama_index",
    "llamaindex",
    "autogen",
    "dify",
    "crewai",
    "metagpt",
    "autogpt",
    "auto-gpt",
    "babyagi",
    "semantic-kernel",
    "haystack",
    "open-webui",
    "ollama",
    "lobechat",
    "lobe-chat",
    "nextchat",
    "chatgpt-next-web",
    "anything-llm",
    "ragflow",
}

SKIP_NAME_PATTERNS = (
    "awesome",
    "cookbook",
    "cheatsheet",
    "interview",
    "roadmap",
    "free-programming",
    "courses",
    "papers",
    "list",
    "benchmark",
)

# Concepts & specific tools already covered across @garychenai's 77 AI videos
COVERED_CONCEPT_ALIASES: tuple[tuple[str, ...], ...] = (
    ("meta muse", "muse.ai"),
    ("ci/cd", "github actions"),
    ("grok bot", "grokbot"),
    ("pstack", "poteto"),
    ("matt pocock", "grill-me", "implement-spec"),
    ("impeccable",),
    ("openclaw",),
    ("zeabur",),
    ("typeless",),
    ("claude.md",),
    ("graph engineering",),
    ("loop engineering",),
    ("harness engineering",),
    ("model routing",),
    ("chatgpt pet",),
    ("voice mode",),
)

# High-CTR evergreen gaps aligned with @garychenai's 250K–570K view pillars
# (Follow-ups to his viral Github 284K, Security 250K, Deploy 57K, and CI/CD 77K episodes)
CURATED_GAP_POOL: list[dict] = [
    {
        "topic_id": "playwright_mcp_agent_guide",
        "title": "Playwright MCP 新手教學，讓 Claude Code 與 Codex 直接幫你操作瀏覽器與驗收網頁！",
        "primary_entity": "Playwright MCP",
        "category": "ai_agent",
        "archetype": "agent_guide",
        "hook_angle": (
            "以前請 Claude Code 或 Codex 寫完網頁或處理線上表單，最後還是得自己打開瀏覽器一步一步點、截圖貼回去給它改；"
            "接上微軟官方開源的 Playwright MCP 之後，你的 AI Agent 直接長出眼睛跟雙手，自己開網頁、看結構、點按鈕、抓錯誤一次搞定。"
        ),
        "why_now": "微軟官方開源 Playwright MCP 成為 Claude Code 與 Codex 串接真實瀏覽器最穩定的標準外掛",
        "score": 95.8,
        "seed_queries": ["microsoft/playwright-mcp", "playwright mcp claude code", "modelcontextprotocol servers"],
        "seed_urls": ["https://github.com/microsoft/playwright-mcp", "https://modelcontextprotocol.io"],
    },
    {
        "topic_id": "vibe_coding_supabase_db",
        "title": "給非技術人員的資料庫教學，Vibe Coding 做出真實產品必學的基本功",
        "primary_entity": "Supabase",
        "category": "ai_fundamentals",
        "archetype": "vibe_fundamentals",
        "hook_angle": (
            "很多人用 AI 寫出漂亮的前端網頁，結果網頁一重新整理，填好的會員資料跟訂單全部消失；"
            "想從玩具 Demo 跨到真正能上線收費的產品，你不需要去背厚厚的 SQL 教科書，只要先搞懂資料庫這塊最關鍵的拼圖。"
        ),
        "why_now": "繼 GitHub、部署、資安與 CI/CD 之後，非技術人 Vibe Coding 最常卡關的最後一哩路就是資料儲存與權限隔離",
        "score": 94.6,
        "seed_queries": ["supabase/supabase", "supabase mcp claude code", "postgres row level security"],
        "seed_urls": ["https://github.com/supabase/supabase", "https://supabase.com/docs"],
    },
    {
        "topic_id": "mcp_practical_starter",
        "title": "MCP 實戰教學，非技術人員也能讓 AI Agent 安全串接 Notion、GitHub 與本地檔案！",
        "primary_entity": "MCP",
        "category": "ai_agent",
        "archetype": "agent_guide",
        "hook_angle": (
            "為什麼別人的 Claude Code 跟 Codex 可以直接讀 Notion 筆記、查資料庫、自動發訊息，你的卻只能困在單一資料夾裡？"
            "關鍵就在於 MCP 這個像 USB-C 轉接頭一樣的標準協定，學會這套設定，你不用寫半行串接程式碼就能打通所有日常工具。"
        ),
        "why_now": "Anthropic、OpenAI 與 Google 全面支援 Model Context Protocol，成為個人 AI 工作流必備基礎設施",
        "score": 94.2,
        "seed_queries": ["modelcontextprotocol/servers", "model context protocol tutorial", "mcp claude code"],
        "seed_urls": ["https://github.com/modelcontextprotocol/servers", "https://modelcontextprotocol.io/introduction"],
    },
    {
        "topic_id": "vibe_coding_api_webhook",
        "title": "給非技術人員的 API 與 Webhook 教學，一支影片看懂 AI 怎麼跟外部服務溝通",
        "primary_entity": "API & Webhook",
        "category": "ai_fundamentals",
        "archetype": "vibe_fundamentals",
        "hook_angle": (
            "用 AI 做產品或自動化工作流時，AI 常叫你去申請一組 API Key，或是設一個 Webhook 網址，對非技術背景的人來說當場就卡住了；"
            "今天我們用餐廳點餐跟外送通知的白話例子，帶你一次把 API 跟 Webhook 徹底看懂。"
        ),
        "why_now": "Vibe Coding 串接金流、名單表單、Slack/Telegram 通知與外部模型時必懂的核心基礎觀念",
        "score": 93.4,
        "seed_queries": ["webhook api fundamentals developer guide", "stripe webhook docs"],
        "seed_urls": ["https://docs.github.com/en/webhooks/about-webhooks"],
    },
]


def _format_stars_zh(stars: int) -> str:
    if stars >= 10000:
        wan = stars / 10000.0
        return f"{wan:.1f} 萬".replace(".0 ", " ")
    if stars >= 1000:
        return f"{stars:,}"
    return str(stars)


def _clean_display_name(raw_name: str) -> str:
    s = raw_name.strip()
    if s.lower() in ("mcp", "rag", "cli", "sdk"):
        return s.upper()
    if s == s.lower():
        parts = [p.upper() if p in ("ai", "mcp", "cli", "ui", "pr", "qa", "rag", "llm") else p.capitalize() for p in re.split(r"[-_]+", s) if p]
        return " ".join(parts)
    return s


class UnattendedTopicScout:
    """
    V7 @garychenai AI-Practical Topic Scout:
      - 100% focused on @garychenai's high-traffic AI practical tracks (`ai_agent`, `vibe_coding`, `ai_fundamentals`).
      - Discovers across @garychenai's 4 proven viral archetypes:
          1. `agent_guide`: Hands-on AI Agent / MCP tool guides accessible to non-technical & technical builders
          2. `skill_workflow`: Viral open-source Claude Code / Codex Skills & Agentic Workflow teardowns
          3. `official_playbook`: Official Anthropic / OpenAI / Google engineering blog & architecture playbooks
          4. `vibe_fundamentals`: Essential engineering building blocks translated into plain language for Vibe Coders
      - Deduplicates against all 84 existing videos in `reference_channel/` (`all_tabs.jsonl` + `.info.json`).
    """

    def __init__(self):
        self.existing_titles = self._load_existing_channel_titles()

    def _load_existing_channel_titles(self) -> list[str]:
        titles: list[str] = []
        seen: set[str] = set()
        jsonl = REF_CHANNEL_DIR / "all_tabs.jsonl"
        if jsonl.exists():
            for line in jsonl.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.strip().startswith("{"):
                    try:
                        d = json.loads(line)
                        t = str(d.get("title") or "").strip()
                        if t and t not in seen:
                            seen.add(t)
                            titles.append(t)
                    except Exception:
                        pass
        vids_dir = REF_CHANNEL_DIR / "videos"
        if vids_dir.exists():
            for info_p in sorted(vids_dir.glob("*/*.info.json")):
                try:
                    d = json.loads(info_p.read_text(encoding="utf-8", errors="ignore"))
                    t = str(d.get("title") or "").strip()
                    if t and t not in seen:
                        seen.add(t)
                        titles.append(t)
                except Exception:
                    pass
        return titles

    def _is_duplicate(self, entity: str, text_blob: str = "") -> bool:
        e_low = entity.lower().strip()
        blob_low = f"{e_low} {text_blob.lower()}".strip()
        for alias_group in COVERED_CONCEPT_ALIASES:
            if any(a in blob_low for a in alias_group):
                return True
        norm_ent = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", e_low)
        if len(norm_ent) >= 4 and norm_ent not in ("mcp", "claude", "codex", "agent", "skill", "skills", "github"):
            for t in self.existing_titles:
                t_norm = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", t.lower())
                if norm_ent in t_norm:
                    return True
        return False

    @staticmethod
    def _classify_custom_topic(topic_text: str, category_override: str | None = None) -> tuple[AICategory, AIArchetype]:
        low = topic_text.lower()
        if category_override in ("ai_agent", "vibe_coding", "ai_fundamentals"):
            cat: AICategory = category_override  # type: ignore[assignment]
        elif any(k in low for k in ("非技術", "基本功", "是什麼", "從零搞懂", "資料庫", "資安", "部署", "api", "webhook", "ci/cd", "git", "rag")):
            cat = "ai_fundamentals"
        elif any(k in low for k in ("skill", "workflow", "寫程式", "vibe coding", "spec", "tdd", "pr", "prompt", "claude.md", "agents.md", "cursor")):
            cat = "vibe_coding"
        else:
            cat = "ai_agent"

        if any(k in low for k in ("非技術", "基本功", "一支影片看懂", "從零搞懂", "資料庫", "api", "webhook", "ci/cd", "資安", "部署")):
            arch: AIArchetype = "vibe_fundamentals"
        elif any(k in low for k in ("官方", "報告", "長文", "課程", "playbook", "stanford", "研究", "演講", "訪談")):
            arch = "official_playbook"
        elif any(k in low for k in ("skill", "工作流", "workflow", "spec", "拆解", "/")) and not any(k in low for k in ("新手教學", "入門指南")):
            arch = "skill_workflow"
        else:
            arch = "agent_guide"

        return cat, arch

    def _build_github_candidate(self, item: dict, default_cat: AICategory, default_arch: AIArchetype) -> TopicCandidate | None:
        name = str(item.get("name") or "").strip()
        full_name = str(item.get("full_name") or "").strip()
        if not name or not full_name:
            return None
        low_name = name.lower()
        desc = str(item.get("description") or "").strip()
        blob = f"{full_name} {desc}".lower()

        if low_name in SKIP_REPO_NAMES or any(p in low_name for p in SKIP_NAME_PATTERNS):
            return None
        if any(p in blob for p in ("awesome list", "curated list", "free courses", "interview questions", "leetcode")):
            return None
        if self._is_duplicate(name, full_name):
            return None

        pushed = str(item.get("pushed_at") or item.get("updated_at") or "")[:10]
        if pushed and pushed[:4].isdigit() and int(pushed[:4]) < 2025:
            return None

        stars = int(item.get("stargazers_count") or 0)
        if stars < 1200:
            return None

        disp = _clean_display_name(name)
        stars_zh = _format_stars_zh(stars)
        is_token_ctx = any(k in blob for k in ("compress", "fewer tokens", "token", "context window", "memory"))
        is_mcp = ("mcp" in low_name or "modelcontextprotocol" in full_name.lower()) and not is_token_ctx
        is_skill = any(k in blob for k in ("claude code", "codex", "skill", "slash command", "spec", "subagent", "rules"))
        is_browser = any(k in blob for k in ("browser", "playwright", "dom", "web automation", "cdp"))

        if is_token_ctx:
            cat: AICategory = "vibe_coding"
            arch: AIArchetype = "skill_workflow"
            title = f"{stars_zh}星爆紅的 {disp} 深度拆解！怎麼幫 Claude Code 與 AI Agent 大幅省下 Token 成本？"
            hook = (
                f"有用過 Claude Code 或 Codex 跑大專案的朋友一定很有感，工具回傳的 Log 跟檔案動不動就把 Context 塞爆、額度一下就見底；"
                f"最近 GitHub 衝上 {stars:,} 顆星的 {full_name} 專門在解決這個痛點（{desc[:90]}），今天帶大家實測拆解它背後的運作方式與設定步驟。"
            )
        elif is_skill and default_arch == "skill_workflow":
            cat = "vibe_coding"
            arch = "skill_workflow"
            title = f"{stars_zh}星爆紅的 {disp} 深度拆解！怎麼把大神的 AI 工作流搬進你的專案？"
            hook = (
                f"最近在開發者社群裡，{full_name} 這個開源工作流專案討論度非常高，在 GitHub 上已經累積超過 {stars:,} 顆星（{desc[:80]}）。"
                f"很多人好奇它到底跟我們自己寫提示詞差在哪裡，今天我就實際裝起來跑過一輪，用最白話的方式拆解它的設計邏輯，以及一般人怎麼直接拿來提效。"
            )
        elif is_mcp:
            cat = "ai_agent"
            arch = "agent_guide"
            title = f"{disp} 實戰教學，讓 Claude Code 與 Codex 自動串接外部工具的新手指南"
            hook = (
                f"如果你平常已經在用 Claude Code 或 Codex，一定遇過它沒辦法直接碰瀏覽器或外部系統的瓶頸；"
                f"透過 GitHub 超過 {stars:,} 顆星的 {full_name}（{desc[:80]}），不用自己寫複雜串接程式，就能幫你的 AI Agent 直接裝上雙手雙腳。"
            )
        elif is_browser:
            cat = "ai_agent"
            arch = "agent_guide"
            title = f"{disp} 新手教學，非技術人員也能上手的瀏覽器 AI Agent 實戰指南"
            hook = (
                f"我們每天在電腦前有大量工作都卡在網頁表單、跨站查資料與後台整理，一般聊天視窗根本幫不上忙；"
                f"這支影片帶你實測 GitHub 累積 {stars:,} 顆星的開源瀏覽器代理 {disp}，看看怎麼讓 AI 直接在你的電腦裡動手把雜事做完，以及它跟 Claude Code 怎麼搭配。"
            )
        else:
            cat = default_cat
            arch = default_arch
            title = f"{disp} 深度拆解！{stars_zh}星開源專案怎麼幫你全自動完成 AI 工作流？"
            hook = (
                f"最近 GitHub 上累積 {stars:,} 顆星的 {full_name} 引起不少討論（{desc[:90]}）；"
                f"這支影片我用最白話的方式帶你看懂它的核心架構、實際跑一個真實工作案例，再分析它跟 Claude Code、Codex 各自適合怎麼搭配。"
            )

        recency_bonus = 2.2 if pushed >= "2026-01-01" else 0.8
        arch_bonus = 2.0 if (is_mcp or is_skill) else 0.0
        score = min(99.2, 78.0 + min(16.5, stars / 6500.0) + recency_bonus + arch_bonus)

        return TopicCandidate(
            topic_id=f"gh_{re.sub(r'[^a-z0-9]+', '_', low_name).strip('_')[:20]}",
            title=title,
            primary_entity=disp,
            category=cat,
            archetype=arch,
            hook_angle=hook,
            why_now=f"GitHub 突破 {stars:,} Stars（近期更新 {pushed}）：{desc[:110]}",
            score=round(score, 2),
            seed_queries=[full_name, f"{name} claude code workflow", f"{name} guide"],
            seed_urls=[str(item.get("html_url") or f"https://github.com/{full_name}")],
            tickers=[],
        )

    def _discover_hn_official_playbooks(self, client: httpx.Client) -> list[TopicCandidate]:
        out: list[TopicCandidate] = []
        trusted_domains = (
            "anthropic.com",
            "openai.com",
            "simonwillison.net",
            "developers.googleblog.com",
            "blog.cloudflare.com",
            "modelcontextprotocol.io",
            "cursor.com",
            "vercel.com",
        )
        try:
            cutoff_ts = int((dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=240)).timestamp())
            r = client.get(
                "https://hn.algolia.com/api/v1/search",
                params={
                    "query": "Claude Code OR MCP OR AI Agent workflow OR Anthropic engineering",
                    "tags": "story",
                    "numericFilters": f"points>120,created_at_i>{cutoff_ts}",
                    "hitsPerPage": 12,
                },
            )
            if r.status_code != 200:
                return out
            for hit in r.json().get("hits", []):
                ext_url = str(hit.get("url") or "").strip()
                raw_title = str(hit.get("title") or "").strip()
                if not ext_url or not raw_title:
                    continue
                dom = urlparse(ext_url).netloc.lower().replace("www.", "")
                if not any(td in dom for td in trusted_domains):
                    continue
                if any(bad in raw_title.lower() for bad in ("lawsuit", "senate", "funding", "valuation", "fired", "board")):
                    continue
                if self._is_duplicate(raw_title[:24], raw_title):
                    continue
                pts = int(hit.get("points") or 0)
                org_label = (
                    "Anthropic 官方工程團隊"
                    if "anthropic" in dom
                    else ("OpenAI 官方團隊" if "openai" in dom else ("Google 開發者團隊" if "google" in dom else "AI 圈大神"))
                )
                ent_match = re.findall(r"[A-Za-z][A-Za-z0-9_.-]{2,}", raw_title)
                entity = ent_match[0] if ent_match else org_label
                out.append(
                    TopicCandidate(
                        topic_id=f"playbook_{hit.get('objectID', 'hn')}",
                        title=f"{org_label}最新實戰指南解析：怎麼讓 AI Agent 穩定完成複雜工作？",
                        primary_entity=entity,
                        category="ai_agent",
                        archetype="official_playbook",
                        hook_angle=(
                            f"最近 {org_label} 發布了一篇在開發者社群破 {pts} 讚的深度實戰文章（{raw_title}），"
                            f"點出了大多數人用不好 AI Agent 的真正盲點；這支影片幫大家濃縮成最白話的行動步驟，直接套進你日常的工作流裡。"
                        ),
                        why_now=f"官方工程長文於社群引發熱議（{pts} HN Points）：{raw_title[:100]}",
                        score=round(min(97.5, 84.0 + min(12.0, pts / 60.0)), 2),
                        seed_queries=[raw_title[:50], f"{entity} agent workflow"],
                        seed_urls=[ext_url],
                        tickers=[],
                    )
                )
                if len(out) >= 2:
                    break
        except Exception:
            pass
        return out

    def discover_candidates(self, category_filter: str | None = None, limit: int = 5) -> list[TopicCandidate]:
        if category_filter == "us_stocks":
            category_filter = None  # Strictly focused on AI practical tracks

        candidates: list[TopicCandidate] = []
        client = httpx.Client(timeout=9.0, follow_redirects=True, headers={"User-Agent": "RickyHuangAIScout/7.0"})
        try:
            gh_queries: list[tuple[str, AICategory, AIArchetype]] = [
                ("mcp server playwright OR browser OR notion stars:>1500", "ai_agent", "agent_guide"),
                ("claude code skill OR agent workflow spec stars:>1200", "vibe_coding", "skill_workflow"),
                ("browser agent automation stars:>3000", "ai_agent", "agent_guide"),
                ("context engineering OR coding agent workflow stars:>1500", "vibe_coding", "skill_workflow"),
            ]
            for q, cat, arch in gh_queries:
                if category_filter and category_filter != cat:
                    continue
                try:
                    r = client.get(
                        "https://api.github.com/search/repositories",
                        params={"q": q, "sort": "stars", "order": "desc", "per_page": 6},
                    )
                    if r.status_code == 200:
                        for item in r.json().get("items", []):
                            cand = self._build_github_candidate(item, default_cat=cat, default_arch=arch)
                            if cand and (not category_filter or cand.category == category_filter):
                                candidates.append(cand)
                except Exception:
                    continue

            if not category_filter or category_filter == "ai_agent":
                candidates.extend(self._discover_hn_official_playbooks(client))
        finally:
            client.close()

        # Blend in @garychenai's proven high-CTR non-tech / practical gap topics
        for gap in CURATED_GAP_POOL:
            if category_filter and gap["category"] != category_filter:
                continue
            if not self._is_duplicate(gap["primary_entity"], gap["title"]):
                candidates.append(TopicCandidate(**gap))

        uniq: dict[str, TopicCandidate] = {}
        seen_entities: set[str] = set()
        for c in sorted(candidates, key=lambda x: x.score, reverse=True):
            ent_key = c.primary_entity.lower().strip()
            if c.topic_id not in uniq and ent_key not in seen_entities:
                uniq[c.topic_id] = c
                seen_entities.add(ent_key)
        return list(uniq.values())[:limit]

    def pick_unattended(
        self,
        custom_topic: str | None = None,
        category: str | None = None,
        seed_urls: list[str] | None = None,
    ) -> TopicCandidate:
        if custom_topic:
            cat, arch = self._classify_custom_topic(custom_topic, category_override=category)
            eng_words = [
                w for w in re.findall(r"[A-Za-z][A-Za-z0-9_./-]{1,}", custom_topic)
                if w.lower() not in ("ai", "agent", "agents", "vs", "the", "for", "and")
            ]
            entity = eng_words[0] if eng_words else custom_topic[:10].strip()
            if entity.lower() == "ai" and len(eng_words) > 1:
                entity = eng_words[1]
            queries = [entity, f"{entity} workflow guide", custom_topic[:28]]
            return TopicCandidate(
                topic_id=re.sub(r"[^a-zA-Z0-9]+", "_", (entity or "ai_topic").lower()).strip("_")[:22] or "ai_practical_ep",
                title=custom_topic.strip(),
                primary_entity=entity,
                category=cat,
                archetype=arch,
                hook_angle=custom_topic.strip(),
                why_now="第一線 AI Agent 實戰測試、工作流拆解與非技術人白話指南",
                score=100.0,
                seed_queries=queries,
                seed_urls=seed_urls or [],
                tickers=[],
            )
        discovered = self.discover_candidates(category_filter=category, limit=5)
        return discovered[0]
