from __future__ import annotations

import datetime as dt
import html
import os
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse
import xml.etree.ElementTree as ET

import httpx
from bs4 import BeautifulSoup

from .config import CrawledSource

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_6) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
}

SEC_HEADERS = {
    "User-Agent": "RickyHuangResearchPipeline/4.0 (contact@rickyhuang.ai)",
    "Accept": "application/json",
}

SEC_CIK_MAP = {
    "NVDA": ("0001045810", "NVIDIA Corp."),
    "META": ("0001326801", "Meta Platforms, Inc."),
    "GOOGL": ("0001652044", "Alphabet Inc."),
    "AMZN": ("0001018724", "Amazon.com, Inc."),
    "MSFT": ("0000789019", "Microsoft Corp."),
    "AAPL": ("0000320193", "Apple Inc."),
    "TSLA": ("0001318605", "Tesla, Inc."),
    "AMD": ("0000002488", "Advanced Micro Devices, Inc."),
    "TSM": ("0001046179", "Taiwan Semiconductor Mfg."),
}

CHROME_APP_BIN = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def resolve_chromium_executable() -> str | None:
    """Resolve Chrome/Chromium binary across Linux B850M (Playwright cache / system) and macOS."""
    env_bin = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE", "").strip()
    if env_bin and Path(env_bin).exists():
        return env_bin
    if Path(CHROME_APP_BIN).exists():
        return CHROME_APP_BIN
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found and Path(found).exists():
            return found
    for cache_root in (
        Path.home() / ".cache/ms-playwright",
        Path.home() / "programmer-wang-gemini4carbon/.pw-browsers",
        Path.home() / "whales-review-opus5.5/.tools/ms-playwright",
    ):
        if cache_root.exists():
            cands = sorted(cache_root.glob("chromium-*/chrome-linux*/chrome"), reverse=True)
            for c in cands:
                if c.is_file():
                    return str(c)
    return None

BLOCKED_NOISE_PATTERNS = (
    "animate-css",
    "torproject.org",
    "why-do-all-browsers-user-agents",
    "awesome-list",
    "awesome-",
    "free-programming-books",
    "audio2face",
    "facial animation",
    "leetcode",
    "interview-questions",
)


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_text(s: str) -> str:
    s = html.unescape(s or "")
    return re.sub(r"\s+", " ", s).strip()


def _fmt_usd_yi(val_usd: float) -> str:
    yi = val_usd / 1e8
    if abs(yi) >= 100:
        return f"${yi:,.0f} 億"
    return f"${yi:,.1f} 億"


def _extract_metrics(text: str) -> list[str]:
    patterns = [
        r"\$\d[\d,]*(?:\.\d+)?\s*(?:B|M|K|億|萬|兆|/mo|/month|/月)?",
        r"[+-]?\d+(?:\.\d+)?\s*(?:%|倍|x|X|億|萬|K\s*stars|stars|tokens|GB|TB)",
    ]
    found: list[str] = []
    for pat in patterns:
        for m in re.findall(pat, text):
            val = m.strip()
            if val and val not in found and 2 <= len(val) <= 24:
                found.append(val)
            if len(found) >= 6:
                return found
    return found


def _extract_commands(md_text: str) -> list[str]:
    cmds: list[str] = []
    for m in re.finditer(r"```(?:bash|sh|zsh|shell|python|ts|typescript|js)?\n(.*?)```", md_text, re.DOTALL):
        for ln in m.group(1).splitlines():
            ln = ln.strip()
            if ln and not ln.startswith("#") and 6 <= len(ln) <= 72:
                cmds.append(ln)
                if len(cmds) >= 8:
                    return cmds
    return cmds


class PublicInfoCrawler:
    """
    V4 Studio Multi-Series & Deep Repo Crawler:
      - Multi-year (5-year FY22..FY26) SEC EDGAR 10-K XBRL time-series extractor (`time_series`: revenue_yi, op_margin_pct, capex_yi)
      - CNBC Real-Time Institutional Quote + P/E + Market Cap + 52-week range
      - GitHub Primary Repo + Real Pull Requests (`#PR title`) + README Quickstart Code + Release Tags
      - Multi-view 1600x1000 Retina Dark-Mode Browser Captures (Hero + Scrolled README/Docs + Dark SEC Terminal)
    """

    def __init__(self, timeout: float = 14.0):
        self.client = httpx.Client(headers=HEADERS, timeout=timeout, follow_redirects=True)

    def close(self):
        self.client.close()

    @staticmethod
    def _entity_tokens(entity: str, queries: list[str]) -> list[str]:
        alias_map = {
            "nvda": ["nvda", "nvidia"],
            "meta": ["meta", "llama"],
            "googl": ["googl", "google", "alphabet"],
            "amzn": ["amzn", "amazon", "aws"],
            "msft": ["msft", "microsoft", "azure"],
            "tsm": ["tsm", "tsmc"],
        }
        ent_toks = [t.lower() for t in re.findall(r"[a-zA-Z0-9_-]{3,}", entity)]
        stop = {
            "mcp", "agent", "agents", "workflow", "official", "github", "the", "and", "for", "with", "how",
            "earnings", "moat", "revenue", "capex", "valuation", "stock", "stocks", "market", "analysis", "deep", "dive", "inference",
        }
        specific_ent: list[str] = []
        for t in ent_toks:
            if t not in stop:
                for ex in alias_map.get(t, [t]):
                    if ex not in specific_ent:
                        specific_ent.append(ex)
        if specific_ent:
            return specific_ent
        raw = " ".join([entity] + queries[:2])
        toks = [t.lower() for t in re.findall(r"[a-zA-Z0-9_-]{3,}", raw)]
        specific = [t for t in toks if t not in stop]
        return specific or toks[:2]

    def _is_relevant(self, title: str, url: str, excerpt: str, required_tokens: list[str], category: str = "ai_agent") -> float:
        blob = f"{title} {url} {excerpt}".lower()
        if any(b in blob for b in BLOCKED_NOISE_PATTERNS):
            return 0.0
        if category == "us_stocks":
            fin_terms = ("blackwell", "inference", "datacenter", "throughput", "gpu", "revenue", "capex", "cloud", "earnings", "stock", "market", "architecture", "tensorrt")
            if "arxiv.org" in url.lower() and not any(ft in blob for ft in fin_terms):
                return 0.0
        if not required_tokens:
            return 0.8
        hits = sum(1 for tok in required_tokens if tok in blob)
        if hits == 0:
            return 0.10
        return min(1.0, 0.55 + 0.25 * hits)

    def fetch_sec_edgar_financials(self, tickers: list[str]) -> list[CrawledSource]:
        """Pulls 5-year official SEC 10-K XBRL time series + YoY deltas for animated Remotion growth & leverage curves."""
        out: list[CrawledSource] = []
        for sym in tickers[:2]:
            cik_info = SEC_CIK_MAP.get(sym.upper())
            if not cik_info:
                continue
            cik, comp_name = cik_info
            try:
                r = httpx.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", headers=SEC_HEADERS, timeout=16.0)
                if r.status_code != 200:
                    continue
                us_gaap = r.json().get("facts", {}).get("us-gaap", {})

                def annual_series(tags: tuple[str, ...]) -> list[tuple[str, float]]:
                    merged_by_year: dict[str, tuple[str, float]] = {}
                    for tg in tags:
                        units = us_gaap.get(tg, {}).get("units", {}).get("USD", [])
                        for u in units:
                            if u.get("form") not in ("10-K", "20-F") or not isinstance(u.get("val"), (int, float)):
                                continue
                            end_d = str(u.get("end", ""))
                            start_d = str(u.get("start", ""))
                            if len(end_d) != 10:
                                continue
                            if start_d:
                                try:
                                    days = (dt.date.fromisoformat(end_d) - dt.date.fromisoformat(start_d)).days
                                    if not (330 <= days <= 385):
                                        continue
                                except Exception:
                                    continue
                            yr_key = end_d[:4]
                            prev = merged_by_year.get(yr_key)
                            if prev is None or end_d >= prev[0]:
                                merged_by_year[yr_key] = (end_d, float(u["val"]))
                    ordered = [merged_by_year[k] for k in sorted(merged_by_year.keys())]
                    return ordered[-5:]

                rev_seq = annual_series(("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"))
                op_seq = annual_series(("OperatingIncomeLoss",))
                ni_seq = annual_series(("NetIncomeLoss",))
                ocf_seq = annual_series(("NetCashProvidedByUsedInOperatingActivities",))
                capex_seq = annual_series(("PaymentsToAcquireProductiveAssets", "PaymentsToAcquirePropertyPlantAndEquipment"))

                if not rev_seq:
                    continue

                fy_end, rev_cur = rev_seq[-1]
                rev_prev = rev_seq[-2][1] if len(rev_seq) >= 2 else None
                op_cur = op_seq[-1][1] if op_seq else None
                ni_cur = ni_seq[-1][1] if ni_seq else None
                ni_prev = ni_seq[-2][1] if len(ni_seq) >= 2 else None
                ocf_cur = ocf_seq[-1][1] if ocf_seq else None
                capex_cur = capex_seq[-1][1] if capex_seq else None
                capex_prev = capex_seq[-2][1] if len(capex_seq) >= 2 else None

                # Build clean 5-year time_series in `$億` and `%`
                op_by_yr = {d[:4]: v for d, v in op_seq}
                capex_by_yr = {d[:4]: v for d, v in capex_seq}
                ts_rev_yi: list[list[Any]] = []
                ts_margin: list[list[Any]] = []
                ts_capex_yi: list[list[Any]] = []
                for end_d, rv in rev_seq:
                    yk = end_d[:4]
                    lbl = f"FY{yk[-2:]}"
                    rv_yi = round(rv / 1e8, 1)
                    ts_rev_yi.append([lbl, rv_yi, _fmt_usd_yi(rv)])
                    if yk in op_by_yr and rv > 0:
                        mg = round(op_by_yr[yk] / rv * 100.0, 1)
                        ts_margin.append([lbl, mg, f"{mg:.1f}%"])
                    if yk in capex_by_yr:
                        cx_yi = round(capex_by_yr[yk] / 1e8, 1)
                        ts_capex_yi.append([lbl, cx_yi, _fmt_usd_yi(capex_by_yr[yk])])

                facts: list[str] = []
                metrics: list[str] = []
                rev_yoy = ((rev_cur - rev_prev) / abs(rev_prev) * 100.0) if rev_prev else 0.0
                facts.append(f"SEC 10-K 官方年報（截至 {fy_end}）：全年總營收 {_fmt_usd_yi(rev_cur)} 美金（年增 {rev_yoy:+.1f}%）")
                if len(ts_rev_yi) >= 3:
                    traj_str = " → ".join(f"{x[0]} {x[2]}" for x in ts_rev_yi[-4:])
                    facts.append(f"多年度營收成長軌跡：{traj_str}")
                metrics.append(_fmt_usd_yi(rev_cur))
                if rev_prev:
                    metrics.append(f"{rev_yoy:+.1f}%")

                if op_cur and rev_cur:
                    op_margin = op_cur / rev_cur * 100.0
                    facts.append(f"營業利益達 {_fmt_usd_yi(op_cur)} 美金，營業利益率高達 {op_margin:.1f}%")
                    metrics.append(f"營益率 {op_margin:.1f}%")
                if ni_cur:
                    ni_yoy = ((ni_cur - ni_prev) / abs(ni_prev) * 100.0) if ni_prev else 0.0
                    facts.append(f"全年淨利 {_fmt_usd_yi(ni_cur)} 美金（年增 {ni_yoy:+.1f}%）")
                if ocf_cur:
                    facts.append(f"營運現金流（OCF）達 {_fmt_usd_yi(ocf_cur)} 美金")
                    metrics.append(f"OCF {_fmt_usd_yi(ocf_cur)}")
                if capex_cur:
                    capex_yoy = ((capex_cur - capex_prev) / abs(capex_prev) * 100.0) if capex_prev else 0.0
                    facts.append(f"資本支出（CapEx）為 {_fmt_usd_yi(capex_cur)} 美金（年變動 {capex_yoy:+.1f}%）")
                    metrics.append(f"CapEx {_fmt_usd_yi(capex_cur)}")

                sec_url = f"https://www.sec.gov/edgar/browse/?CIK={int(cik)}"
                out.append(
                    CrawledSource(
                        source_id=f"sec_{sym.lower()}",
                        title=f"SEC EDGAR 10-K 官方財報：{comp_name} ({sym})",
                        url=sec_url,
                        domain="sec.gov",
                        published_date=fy_end or dt.date.today().isoformat(),
                        retrieved_at=_now_iso(),
                        source_type="sec_filing",
                        relevance_score=1.0,
                        key_facts=facts,
                        metrics=metrics[:5],
                        time_series={
                            "revenue_yi": ts_rev_yi,
                            "op_margin_pct": ts_margin,
                            "capex_yi": ts_capex_yi,
                        },
                        excerpt=" | ".join(facts),
                    )
                )
            except Exception:
                continue
        return out

    def fetch_market_quotes(self, tickers: list[str]) -> list[CrawledSource]:
        out: list[CrawledSource] = []
        for sym in tickers[:3]:
            price, high52, low52, pe_val, mktcap_str, latest_date = None, None, None, None, "", dt.date.today().isoformat()
            try:
                cnbc_u = (
                    f"https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
                    f"?symbols={sym.upper()}&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json"
                )
                rc = self.client.get(cnbc_u, timeout=8.0)
                if rc.status_code == 200:
                    q_list = rc.json().get("FormattedQuoteResult", {}).get("FormattedQuote") or []
                    if q_list:
                        q = q_list[0]
                        p_raw = str(q.get("last") or "").replace(",", "").strip()
                        if p_raw:
                            price = float(p_raw)
                        hi_s = str(q.get("yrhiprice") or "").replace(",", "").strip()
                        lo_s = str(q.get("yrloprice") or "").replace(",", "").strip()
                        high52 = float(hi_s) if hi_s else price
                        low52 = float(lo_s) if lo_s else price
                        pe_s = str(q.get("pe") or "").replace(",", "").strip()
                        if pe_s and re.match(r"^\d+(\.\d+)?$", pe_s):
                            pe_val = float(pe_s)
                        mktcap_str = str(q.get("mktcapView") or "").strip()
            except Exception:
                pass

            if not price:
                for host in ("query2.finance.yahoo.com", "query1.finance.yahoo.com"):
                    try:
                        r = self.client.get(f"https://{host}/v8/finance/chart/{sym}?range=1y&interval=1d", timeout=8.0)
                        if r.status_code == 200:
                            res = (r.json().get("chart", {}).get("result") or [None])[0]
                            if res:
                                meta = res.get("meta", {})
                                price = float(meta.get("regularMarketPrice") or 0) or None
                                high52 = float(meta.get("fiftyTwoWeekHigh") or price or 0)
                                low52 = float(meta.get("fiftyTwoWeekLow") or price or 0)
                                break
                    except Exception:
                        continue

            if price:
                pub_url = f"https://www.cnbc.com/quotes/{sym.upper()}"
                pe_clause = f"，本益比（P/E）約 {pe_val:.1f}x" if pe_val else ""
                mc_clause = f"，總市值 {mktcap_str}" if mktcap_str else ""
                fact = f"{sym.upper()} 公開市場股價報 ${price:,.2f} 美金，52 週高低點區間 ${low52:,.2f} – ${high52:,.2f}{pe_clause}{mc_clause}"
                m_list = [f"${price:,.2f}"]
                if pe_val:
                    m_list.append(f"PE {pe_val:.1f}x")
                if high52:
                    m_list.append(f"52W高 ${high52:,.0f}")
                out.append(
                    CrawledSource(
                        source_id=f"mkt_{sym.lower()}",
                        title=f"CNBC 公開市場報價與估值：{sym.upper()} (${price:,.2f}{f' / PE {pe_val:.1f}x' if pe_val else ''})",
                        url=pub_url,
                        domain="cnbc.com",
                        published_date=latest_date,
                        retrieved_at=_now_iso(),
                        source_type="market_data",
                        relevance_score=0.99,
                        key_facts=[fact],
                        metrics=m_list,
                        excerpt=fact,
                    )
                )
        return out

    def inspect_github_repo_direct(self, full_name: str) -> list[CrawledSource]:
        out: list[CrawledSource] = []
        try:
            gh_hdrs = {**HEADERS, "Accept": "application/vnd.github+json"}
            r = self.client.get(f"https://api.github.com/repos/{full_name}", headers=gh_hdrs)
            if r.status_code != 200:
                return out
            repo = r.json()
            stars = int(repo.get("stargazers_count") or 0)
            forks = int(repo.get("forks_count") or 0)
            lang = repo.get("language") or "Python"
            desc = _clean_text(repo.get("description") or "")
            homepage = (repo.get("homepage") or "").strip()
            updated = (repo.get("pushed_at") or repo.get("updated_at") or "")[:10]
            html_url = repo.get("html_url", f"https://github.com/{full_name}")

            readme_bullets, cmds = self._fetch_github_readme(full_name)
            rel_fact = self._fetch_github_latest_release(full_name)
            pr_items = self._fetch_github_recent_prs(full_name)

            facts = [f"GitHub 官方開源儲存庫 {full_name}：{stars:,} Stars、{forks:,} Forks（主要語言 {lang}）"]
            if desc:
                facts.append(f"官方定位：{desc[:150]}")
            if rel_fact:
                facts.append(rel_fact)
            facts.extend(readme_bullets[:4])

            out.append(
                CrawledSource(
                    source_id="gh_primary",
                    title=f"{full_name} ({stars:,} ★)",
                    url=html_url,
                    domain="github.com",
                    published_date=updated,
                    retrieved_at=_now_iso(),
                    source_type="github_primary",
                    relevance_score=0.99,
                    key_facts=facts,
                    metrics=[f"{stars:,} ★", f"{forks:,} Forks", lang],
                    code_or_commands=cmds,
                    pr_or_issue_items=pr_items,
                    excerpt=" | ".join(facts[:4]),
                )
            )
            if homepage and homepage.startswith("http") and "github.com" not in homepage:
                hp_src = self.scrape_direct_url(homepage, label_prefix="官方網站")
                if hp_src:
                    hp_src.relevance_score = 0.97
                    out.append(hp_src)
        except Exception:
            pass
        return out

    def _fetch_github_recent_prs(self, full_name: str) -> list[str]:
        prs: list[str] = []
        try:
            r = self.client.get(
                f"https://api.github.com/repos/{full_name}/pulls?state=all&per_page=8",
                headers={**HEADERS, "Accept": "application/vnd.github+json"},
            )
            if r.status_code == 200:
                for pr in r.json()[:6]:
                    num = pr.get("number")
                    title = _clean_text(pr.get("title") or "")
                    if num and title:
                        prs.append(f"#{num} {title[:36]}")
        except Exception:
            pass
        return prs

    def _fetch_github_readme(self, full_name: str) -> tuple[list[str], list[str]]:
        for branch in ("main", "master"):
            try:
                r = self.client.get(f"https://raw.githubusercontent.com/{full_name}/{branch}/README.md")
                if r.status_code == 200 and len(r.text) > 100:
                    cmds = _extract_commands(r.text)
                    bullets: list[str] = []
                    for line in r.text.splitlines():
                        lc = re.sub(r"[#*`>\[\]]+", "", line).strip()
                        lc = re.sub(r"\(https?://[^\)]+\)", "", lc).strip()
                        if 30 <= len(lc) <= 140 and not lc.lower().startswith(("http", "!", "badge", "license", "<")):
                            bullets.append(lc)
                        if len(bullets) >= 6:
                            break
                    return bullets, cmds
            except Exception:
                continue
        return [], []

    def _fetch_github_latest_release(self, full_name: str) -> str:
        try:
            r = self.client.get(f"https://api.github.com/repos/{full_name}/releases/latest", headers={**HEADERS, "Accept": "application/vnd.github+json"})
            if r.status_code == 200:
                d = r.json()
                tag = d.get("tag_name") or ""
                pub = (d.get("published_at") or "")[:10]
                if tag:
                    return f"最新正式版本 {tag}（發布於 {pub}）"
        except Exception:
            pass
        return ""

    def search_github_repos(self, query: str, req_tokens: list[str], category: str, limit: int = 3) -> list[CrawledSource]:
        out: list[CrawledSource] = []
        try:
            url = f"https://api.github.com/search/repositories?q={quote_plus(query)}&sort=stars&order=desc&per_page=6"
            r = self.client.get(url, headers={**HEADERS, "Accept": "application/vnd.github+json"})
            if r.status_code != 200:
                return out
            for repo in r.json().get("items", []):
                full_name = repo.get("full_name", "")
                desc = _clean_text(repo.get("description") or "")
                html_url = repo.get("html_url", f"https://github.com/{full_name}")
                rel = self._is_relevant(full_name, html_url, desc, req_tokens, category)
                if rel < 0.55:
                    continue
                stars = int(repo.get("stargazers_count") or 0)
                forks = int(repo.get("forks_count") or 0)
                lang = repo.get("language") or "Python"
                updated = (repo.get("pushed_at") or repo.get("updated_at") or "")[:10]
                readme_bullets, cmds = self._fetch_github_readme(full_name)
                facts = [f"生態系開源專案 {full_name}（{stars:,} Stars / {forks:,} Forks）"]
                if desc:
                    facts.append(desc[:140])
                facts.extend(readme_bullets[:2])
                out.append(
                    CrawledSource(
                        source_id=f"gh_{len(out)+1}",
                        title=f"{full_name} ({stars:,} ★)",
                        url=html_url,
                        domain="github.com",
                        published_date=updated,
                        retrieved_at=_now_iso(),
                        source_type="github_repo",
                        relevance_score=min(0.92, rel),
                        key_facts=facts,
                        metrics=[f"{stars:,} ★", f"{forks:,} Forks", lang],
                        code_or_commands=cmds,
                        excerpt=" | ".join(facts),
                    )
                )
                if len(out) >= limit:
                    break
        except Exception:
            pass
        return out

    def search_hackernews(self, query: str, req_tokens: list[str], category: str, limit: int = 3) -> list[CrawledSource]:
        out: list[CrawledSource] = []
        try:
            url = f"https://hn.algolia.com/api/v1/search?query={quote_plus(query)}&tags=story&hitsPerPage=12"
            r = self.client.get(url)
            if r.status_code != 200:
                return out
            for hit in r.json().get("hits", []):
                title = _clean_text(hit.get("title") or "")
                ext_url = hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}"
                created = (hit.get("created_at") or "")[:10]
                if created and created[:4].isdigit() and int(created[:4]) < 2024:
                    continue
                pts = int(hit.get("points") or 0)
                cmts = int(hit.get("num_comments") or 0)
                if pts < 25:
                    continue
                rel = self._is_relevant(title, ext_url, "", req_tokens, category)
                if rel < 0.55:
                    continue
                dom = urlparse(ext_url).netloc.replace("www.", "") or "news.ycombinator.com"
                page_facts, excerpt = self._scrape_webpage_summary(ext_url)
                facts = [f"媒體與社群焦點（{pts} Points / {cmts} 則討論）：{title}"] + page_facts[:2]
                out.append(
                    CrawledSource(
                        source_id=f"hn_{hit.get('objectID')}",
                        title=title[:85],
                        url=ext_url,
                        domain=dom,
                        published_date=created,
                        retrieved_at=_now_iso(),
                        source_type="hn_discussion",
                        relevance_score=min(0.90, rel),
                        key_facts=facts,
                        metrics=_extract_metrics(f"{title} {excerpt}")[:3] or [f"{pts} HN pts"],
                        excerpt=excerpt[:420] or title,
                    )
                )
                if len(out) >= limit:
                    break
        except Exception:
            pass
        return out

    def search_arxiv(self, query: str, req_tokens: list[str], category: str, limit: int = 2) -> list[CrawledSource]:
        out: list[CrawledSource] = []
        try:
            url = f"https://export.arxiv.org/api/query?search_query=all:{quote_plus(query)}&sortBy=relevance&order=descending&max_results=6"
            r = self.client.get(url)
            if r.status_code != 200:
                return out
            root = ET.fromstring(r.text)
            ns = {"a": "http://www.w3.org/2005/Atom"}
            for entry in root.findall("a:entry", ns):
                title = _clean_text(entry.findtext("a:title", "", ns))
                summary = _clean_text(entry.findtext("a:summary", "", ns))
                link = _clean_text(entry.findtext("a:id", "", ns))
                rel = self._is_relevant(title, link, summary, req_tokens, category)
                if rel < 0.55:
                    continue
                pub = _clean_text(entry.findtext("a:published", "", ns))[:10]
                facts = [f"arXiv 架構與實測論文（{pub}）：{title}", f"關鍵結論：{summary[:180]}"]
                out.append(
                    CrawledSource(
                        source_id=f"arxiv_{len(out)+1}",
                        title=title[:80],
                        url=link,
                        domain="arxiv.org",
                        published_date=pub,
                        retrieved_at=_now_iso(),
                        source_type="research_paper",
                        relevance_score=min(0.89, rel),
                        key_facts=facts,
                        metrics=_extract_metrics(summary)[:3] or ["arXiv 論文"],
                        excerpt=summary[:400],
                    )
                )
                if len(out) >= limit:
                    break
        except Exception:
            pass
        return out

    def scrape_direct_url(self, url: str, label_prefix: str = "") -> CrawledSource | None:
        if "github.com/" in url:
            m = re.search(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", url)
            if m:
                gh_items = self.inspect_github_repo_direct(m.group(1))
                if gh_items:
                    return gh_items[0]
        facts, excerpt = self._scrape_webpage_summary(url)
        if not facts and not excerpt:
            return None
        dom = urlparse(url).netloc.replace("www.", "")
        raw_t = facts[0][:80] if facts else dom
        title = f"{label_prefix}：{raw_t}" if label_prefix else raw_t
        return CrawledSource(
            source_id="web_direct",
            title=title,
            url=url,
            domain=dom,
            published_date=dt.date.today().isoformat(),
            retrieved_at=_now_iso(),
            source_type="official_doc",
            relevance_score=0.95,
            key_facts=facts[:4],
            metrics=_extract_metrics(excerpt)[:4],
            excerpt=excerpt[:450],
        )

    def _scrape_webpage_summary(self, url: str) -> tuple[list[str], str]:
        if not url.startswith("http") or any(url.lower().endswith(ext) for ext in (".pdf", ".zip", ".png", ".jpg", ".mp4")):
            return [], ""
        try:
            r = self.client.get(url, timeout=8.0)
            if r.status_code != 200 or "text/html" not in r.headers.get("content-type", "").lower():
                return [], ""
            soup = BeautifulSoup(r.text, "lxml")
            for tag in soup(["script", "style", "noscript", "svg", "footer", "nav"]):
                tag.decompose()
            facts: list[str] = []
            page_title = _clean_text(soup.title.string if soup.title and soup.title.string else "")
            if page_title:
                facts.append(page_title)
            meta_desc = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
            if meta_desc and meta_desc.get("content"):
                md = _clean_text(meta_desc["content"])
                if len(md) > 20:
                    facts.append(md[:160])
            paras: list[str] = []
            for p in soup.find_all(["p", "li", "h2", "h3"]):
                txt = _clean_text(p.get_text(" "))
                if 32 <= len(txt) <= 210 and not any(b in txt.lower() for b in ("cookie", "privacy policy", "all rights reserved", "sign in")):
                    paras.append(txt)
                    if len(facts) < 6:
                        facts.append(txt[:160])
                if len(paras) >= 10:
                    break
            return facts, " ".join(paras)[:650]
        except Exception:
            return [], ""

    @staticmethod
    def capture_source_screenshots(sources: list[CrawledSource], out_dir: Path, max_captures: int = 6):
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            from playwright.sync_api import sync_playwright
            launch_kwargs = {"headless": True}
            chrome_bin = resolve_chromium_executable()
            if chrome_bin:
                launch_kwargs["executable_path"] = chrome_bin
            with sync_playwright() as p:
                browser = p.chromium.launch(**launch_kwargs, args=["--no-sandbox", "--disable-dev-shm-usage"])
                ctx = browser.new_context(
                    viewport={"width": 1600, "height": 1000},
                    color_scheme="dark",
                    device_scale_factor=1.5,
                    locale="zh-TW",
                )
                captured = 0
                for src in sources:
                    if captured >= max_captures:
                        break
                    out_png = out_dir / f"{src.source_id}.png"
                    if out_png.exists() and out_png.stat().st_size > 8000:
                        src.screenshot_path = str(out_png)
                        scroll_png = out_dir / f"{src.source_id}_scroll.png"
                        if scroll_png.exists() and scroll_png.stat().st_size > 8000:
                            src.extra_screenshots = [str(scroll_png)]
                        captured += 1
                        continue
                    try:
                        page = ctx.new_page()
                        if src.domain == "sec.gov":
                            rows_html = "".join(
                                f'<div style="display:flex;justify-content:space-between;padding:18px 24px;border-bottom:1px solid #2A2A32;font-size:22px;">'
                                f'<span style="color:#D4D4D8;">{html.escape(f)}</span>'
                                f'<span style="color:#4ADE80;font-family:monospace;font-weight:700;">10-K XBRL ✓</span></div>'
                                for f in src.key_facts[:5]
                            )
                            sec_html = f"""<!DOCTYPE html><html><body style="margin:0;width:1600px;height:1000px;background:#090E1A;color:#F4F4F5;font-family:-apple-system,sans-serif;padding:56px 72px;box-sizing:border-box;">
                              <div style="display:flex;align-items:center;justify-content:space-between;border-bottom:2px solid #06B6D4;padding-bottom:24px;margin-bottom:36px;">
                                <div>
                                  <div style="font-size:17px;color:#06B6D4;font-weight:700;letter-spacing:1.2px;">U.S. SECURITIES AND EXCHANGE COMMISSION · EDGAR XBRL API</div>
                                  <div style="font-size:38px;font-weight:700;margin-top:8px;">{html.escape(src.title)}</div>
                                </div>
                                <div style="background:#1F2937;border:1px solid #374151;padding:12px 22px;border-radius:10px;font-family:monospace;font-size:19px;color:#93C5FD;">FORM 10-K · {html.escape(src.published_date)}</div>
                              </div>
                              <div style="display:flex;gap:24px;margin-bottom:36px;">
                                {''.join(f'<div style="flex:1;background:#131E33;border:1px solid #263552;border-radius:16px;padding:24px;"><div style="font-size:16px;color:#9CA3AF;">US-GAAP VERIFIED</div><div style="font-size:36px;font-weight:700;color:#4ADE80;margin-top:8px;">{html.escape(m)}</div></div>' for m in src.metrics[:4])}
                              </div>
                              <div style="background:#0F1829;border:1px solid #1E2D47;border-radius:18px;overflow:hidden;">{rows_html}</div>
                              <div style="margin-top:24px;font-family:monospace;font-size:16px;color:#71717A;">Endpoint: {html.escape(src.url)} · Retrieved {html.escape(src.retrieved_at)}</div>
                            </body></html>"""
                            page.set_content(sec_html, wait_until="load")
                            page.screenshot(path=str(out_png), clip={"x": 0, "y": 0, "width": 1600, "height": 1000})
                        else:
                            page.goto(src.url, wait_until="domcontentloaded", timeout=11000)
                            page.wait_for_timeout(1200)
                            page.evaluate(
                                """() => {
                                    for (const sel of ['[id*="cookie"]', '[class*="cookie"]', '[aria-label*="cookie"]', '[class*="consent"]']) {
                                        document.querySelectorAll(sel).forEach(el => el.style.display = 'none');
                                    }
                                }"""
                            )
                            page.screenshot(path=str(out_png), clip={"x": 0, "y": 0, "width": 1600, "height": 1000})
                            extras: list[str] = []
                            # Capture scrolled views + /pulls tab so live tours never repeat the same static image
                            if src.source_type in ("github_primary", "official_doc", "market_data", "github_repo"):
                                page.evaluate("() => window.scrollBy(0, 760)")
                                page.wait_for_timeout(400)
                                scroll_png = out_dir / f"{src.source_id}_scroll1.png"
                                page.screenshot(path=str(scroll_png), clip={"x": 0, "y": 0, "width": 1600, "height": 1000})
                                if scroll_png.exists() and scroll_png.stat().st_size > 8000:
                                    extras.append(str(scroll_png))
                                page.evaluate("() => window.scrollBy(0, 860)")
                                page.wait_for_timeout(380)
                                scroll2_png = out_dir / f"{src.source_id}_scroll2.png"
                                page.screenshot(path=str(scroll2_png), clip={"x": 0, "y": 0, "width": 1600, "height": 1000})
                                if scroll2_png.exists() and scroll2_png.stat().st_size > 8000:
                                    extras.append(str(scroll2_png))
                            if src.source_type == "github_primary" and "github.com/" in src.url:
                                try:
                                    page.goto(src.url.rstrip("/") + "/pulls", wait_until="domcontentloaded", timeout=9000)
                                    page.wait_for_timeout(900)
                                    prs_png = out_dir / f"{src.source_id}_pulls.png"
                                    page.screenshot(path=str(prs_png), clip={"x": 0, "y": 0, "width": 1600, "height": 1000})
                                    if prs_png.exists() and prs_png.stat().st_size > 8000:
                                        extras.append(str(prs_png))
                                except Exception:
                                    pass
                            if extras:
                                src.extra_screenshots = extras
                        page.close()
                        if out_png.exists() and out_png.stat().st_size > 8000:
                            src.screenshot_path = str(out_png)
                            captured += 1
                    except Exception:
                        continue
                ctx.close()

                # Record real 4.8s live interactive browser `.webm` clips for top 2 live web sources!
                rec_tmp = out_dir / "_rec_tmp"
                rec_tmp.mkdir(parents=True, exist_ok=True)
                live_recorded = 0
                for src in sources:
                    if live_recorded >= 2 or src.domain == "sec.gov":
                        continue
                    target_webm = out_dir / f"{src.source_id}_live.webm"
                    if target_webm.exists() and target_webm.stat().st_size > 25000:
                        src.live_video_path = str(target_webm)
                        live_recorded += 1
                        continue
                    try:
                        vctx = browser.new_context(
                            viewport={"width": 1280, "height": 760},
                            color_scheme="dark",
                            locale="zh-TW",
                            record_video_dir=str(rec_tmp),
                            record_video_size={"width": 1280, "height": 760},
                        )
                        vp = vctx.new_page()
                        vp.goto(src.url, wait_until="domcontentloaded", timeout=10000)
                        vp.wait_for_timeout(700)
                        vp.evaluate(
                            """() => {
                                for (const sel of ['[id*="cookie"]', '[class*="cookie"]', '[class*="consent"]']) {
                                    document.querySelectorAll(sel).forEach(el => el.style.display = 'none');
                                }
                            }"""
                        )
                        # Smooth 60fps-like incremental live scrolling & hover highlight
                        for step_i in range(14):
                            vp.evaluate(f"() => window.scrollBy({{top: {85 if step_i < 10 else -65}, behavior: 'smooth'}})")
                            vp.wait_for_timeout(240)
                        raw_vid = vp.video.path() if vp.video else None
                        vp.close()
                        vctx.close()
                        if raw_vid and Path(raw_vid).exists() and Path(raw_vid).stat().st_size > 20000:
                            Path(raw_vid).replace(target_webm)
                            src.live_video_path = str(target_webm)
                            live_recorded += 1
                    except Exception:
                        continue
                browser.close()
        except Exception as exc:
            print(f"[crawler] Screenshot capture skipped ({exc})", flush=True)

    def gather_dossier(
        self,
        queries: list[str],
        primary_entity: str = "",
        category: str = "ai_agent",
        seed_urls: list[str] | None = None,
        tickers: list[str] | None = None,
        screenshots_dir: Path | None = None,
    ) -> list[CrawledSource]:
        req_tokens = self._entity_tokens(primary_entity, queries)
        sources: list[CrawledSource] = []
        seen_urls: set[str] = set()

        def _add(items: list[CrawledSource]):
            for item in items:
                u = item.url.rstrip("/")
                if u and u not in seen_urls and not any(b in u.lower() for b in BLOCKED_NOISE_PATTERNS):
                    seen_urls.add(u)
                    sources.append(item)

        if tickers or category == "us_stocks":
            t_list = list(tickers or ["NVDA"])
            if "NVDA" in [x.upper() for x in t_list] and len(t_list) == 1:
                peer_sec = self.fetch_sec_edgar_financials(["MSFT", "META"])
                for ps in peer_sec:
                    ps.relevance_score = 0.94
                _add(self.fetch_sec_edgar_financials(t_list))
                _add(self.fetch_market_quotes(t_list))
                _add(peer_sec)
            else:
                _add(self.fetch_sec_edgar_financials(t_list))
                _add(self.fetch_market_quotes(t_list))

        for u in (seed_urls or []):
            if "github.com/" in u:
                m = re.search(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", u)
                if m:
                    _add(self.inspect_github_repo_direct(m.group(1)))
                    continue
            sc = self.scrape_direct_url(u)
            if sc:
                _add([sc])

        wants_papers = any(
            kw in f"{primary_entity} {' '.join(queries)} {' '.join(seed_urls or [])}".lower()
            for kw in ("arxiv", "論文", "paper", "stanford", "research")
        )

        for q in queries[:3]:
            if category != "us_stocks":
                _add(self.search_github_repos(q, req_tokens, category, limit=2))
            _add(self.search_hackernews(q, req_tokens, category, limit=3))
            if wants_papers:
                _add(self.search_arxiv(q, req_tokens, category, limit=1))

        sources.sort(key=lambda s: s.relevance_score, reverse=True)
        sources = sources[:8]
        for i, src in enumerate(sources, 1):
            src.source_id = f"S{i}"

        if screenshots_dir is not None and sources:
            self.capture_source_screenshots(sources, screenshots_dir, max_captures=5)

        return sources
