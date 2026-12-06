from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
from pathlib import Path

import httpx
from rich.console import Console
from rich.markup import escape as rich_escape
from rich.table import Table

from .config import (
    B850_REPO_DIR,
    CONFIGS_DIR,
    PROJECT_ROOT,
    USER_CRED_DIR,
    is_running_on_b850,
    load_channel_brand,
    load_cluster_endpoints,
    load_unattended_defaults,
)
from .orchestrator import RickyHuangUnattendedPipeline
from .scriptwriter import (
    load_gemini_api_key,
    read_agy_account_summary,
    resolve_agy_cli,
    resolve_agy_models,
)
from .topic_scout import UnattendedTopicScout
from .youtube_uploader import (
    resolve_youtube_token_path,
    upload_episode_to_youtube,
    verify_youtube_auth,
)

console = Console()


def _probe_agy_version(agy_bin: str) -> str:
    try:
        r = subprocess.run([agy_bin, "--version"], capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            return (r.stdout or "").strip().splitlines()[0]
    except Exception:
        pass
    return ""


def _check_telegram_cred_status() -> tuple[str, str]:
    for p in (CONFIGS_DIR / "telegram.json", USER_CRED_DIR / "telegram.json"):
        if p.is_file():
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                if d.get("bot_token") and d.get("chat_id"):
                    return "[green]CONFIGURED[/green]", f"chat_id={d['chat_id']} ({p.name})"
            except Exception:
                pass
    return "[yellow]MISSING[/yellow]", "configs/telegram.json not found"


def cmd_health(verify_credentials: bool = False):
    brand = load_channel_brand()
    on_b850 = is_running_on_b850()
    host_role = "B850M PRIMARY MASTER" if on_b850 else "alan-hub (Git Push / Sync Mirror Only)"
    t = Table(title=f"{brand.name} Gemini 4 Neon — Cluster, AGY CLI & Credentials Health ({socket.gethostname()} · {host_role})")
    t.add_column("Priority", style="cyan")
    t.add_column("Component", style="bold")
    t.add_column("Endpoint / Path")
    t.add_column("Status")
    t.add_column("Compute / Details")

    for ep in load_cluster_endpoints():
        try:
            r = httpx.get(f"{ep.url}/health", timeout=6.0, trust_env=False)
            if r.status_code == 200:
                d = r.json()
                g = d.get("gpu", {})
                caps = ",".join(d.get("capabilities") or [])
                t.add_row(
                    str(ep.priority),
                    ep.name,
                    ep.url,
                    "[green]ONLINE[/green]",
                    f"{g.get('gpu_name')} (free VRAM: {g.get('free_mb')} MB, CPUs: {g.get('cpus')}, disk: {d.get('disk_free_gb')} GB) {rich_escape(f'[{caps}]')}",
                )
            else:
                t.add_row(str(ep.priority), ep.name, ep.url, f"[yellow]HTTP {r.status_code}[/yellow]", "")
        except Exception as e:
            t.add_row(str(ep.priority), ep.name, ep.url, "[red]OFFLINE[/red]", str(e)[:60])

    agy_bin = resolve_agy_cli()
    g_key, g_model = load_gemini_api_key()
    if agy_bin:
        ver = _probe_agy_version(agy_bin)
        acct = read_agy_account_summary()
        models_str = ",".join(resolve_agy_models()[:3])
        email_tag = acct["email"] or "local-auth"
        t.add_row(
            "Master LLM",
            "AGY CLI (Native)",
            agy_bin,
            "[green]ONLINE[/green]",
            f"v{ver or '?'} · {email_tag} · models={rich_escape(f'[{models_str},...]')}",
        )
    elif g_key:
        t.add_row("Master LLM", "Google Gemini API", "generativelanguage.googleapis.com", "[green]CONFIGURED[/green]", f"model={g_model} (key_len={len(g_key)})")
    else:
        t.add_row("Master LLM", "Google Gemini", "agy / generativelanguage", "[red]MISSING[/red]", "Install/sign-in `agy` CLI or set GEMINI_API_KEY")

    yt_token_p = CONFIGS_DIR / "youtube_token_rickyhuang.json"
    if not yt_token_p.is_file():
        yt_token_p = USER_CRED_DIR / "youtube_token.json"
    if verify_credentials:
        yt_info = verify_youtube_auth(enforce_channel_lock=True)
        if yt_info.get("ok"):
            t.add_row(
                "Upload",
                "YouTube OAuth",
                yt_info["token_path"],
                "[green]VERIFIED[/green]",
                f"{yt_info['title']} ({yt_info['custom_url']} · {yt_info['channel_id']})",
            )
        else:
            t.add_row("Upload", "YouTube OAuth", str(yt_token_p), "[red]ERROR[/red]", str(yt_info.get("error", ""))[:80])
    elif yt_token_p.is_file():
        t.add_row("Upload", "YouTube OAuth", str(yt_token_p), "[green]CONFIGURED[/green]", f"Target {brand.youtube_custom_url} ({brand.youtube_channel_id})")
    else:
        t.add_row("Upload", "YouTube OAuth", str(yt_token_p), "[yellow]MISSING[/yellow]", "Migrate token to B850M configs/youtube_token_rickyhuang.json")

    tg_st, tg_det = _check_telegram_cred_status()
    t.add_row("Delivery", "Telegram Bot", str(CONFIGS_DIR / "telegram.json"), tg_st, tg_det)

    console.print(t)


def _sync_back_to_alan_hub():
    sync_script = PROJECT_ROOT / "scripts/sync_b850_to_hub.sh"
    if is_running_on_b850() and sync_script.is_file():
        try:
            subprocess.run(["bash", str(sync_script)], check=False, timeout=180)
        except Exception as exc:
            console.print(f"[yellow]⚠ Non-fatal sync to alan-hub skipped: {exc}[/yellow]")


def main():
    brand = load_channel_brand()
    defaults = load_unattended_defaults()
    default_auto_yt = bool(defaults.get("auto_upload_youtube", True))
    default_privacy = str(defaults.get("default_upload_privacy", "private"))
    default_captions = bool(defaults.get("upload_captions", True))
    default_comment = bool(defaults.get("post_short_funnel_comment", True))

    ap = argparse.ArgumentParser(description=f"{brand.name} ({brand.handle}) B850M-Master Unattended AI-Practical Long + Funnel Shorts Pipeline")
    ap.add_argument("--topic", default=None, help="Optional custom AI topic (omit for 100%% unattended auto-discovery)")
    ap.add_argument("--category", choices=["ai_agent", "vibe_coding", "ai_fundamentals"], default=None, help="AI practical track filter")
    ap.add_argument("--seed-url", action="append", default=[], help="Optional public URLs to crawl first")
    ap.add_argument("--episode-id", default=None, help="Optional fixed episode directory ID (enables checkpoint resume)")
    ap.add_argument("--chapters", type=int, default=int(defaults.get("chapters", 8)), help="Number of chapters/scenes in long video (default: 8 x 8 = 64 beats)")
    ap.add_argument("--scout-only", action="store_true", help="Discover and print ranked topics without rendering")
    ap.add_argument("--health", action="store_true", help="Check B850M GPU worker, native agy CLI, and migrated upload credentials")
    ap.add_argument("--verify-credentials", action="store_true", help="Perform live read-only YouTube & Telegram auth check during --health")
    ap.add_argument(
        "--upload-youtube",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=f"Upload rendered Long + Funnel Short to YouTube (default from config: {'enabled' if default_auto_yt else 'disabled'}; use --no-upload-youtube to skip)",
    )
    ap.add_argument("--privacy", choices=["private", "unlisted", "public"], default=default_privacy, help=f"YouTube upload privacy (default: {default_privacy})")
    ap.add_argument("--publish-at", default=None, help="Optional RFC3339 publishAt timestamp for scheduled YouTube release")
    ap.add_argument("--no-short-upload", action="store_true", help="Skip uploading the funnel Short to YouTube")
    ap.add_argument("--no-captions", action="store_true", help="Skip uploading zh-TW VTT CC subtitles to YouTube")
    ap.add_argument("--no-funnel-comment", action="store_true", help="Skip posting Shorts funnel comment linking back to Long video")
    ap.add_argument("--force-upload", action="store_true", help="Force re-upload even if youtube_upload_report.json already exists")
    ap.add_argument("--send-telegram", action="store_true", help="Deliver finished episode pack via Telegram Bot API from B850M")
    ap.add_argument("--no-sync-hub", action="store_true", help="Skip syncing episode artifacts back to alan-hub after completion")
    args = ap.parse_args()

    if args.health or args.verify_credentials:
        cmd_health(verify_credentials=args.verify_credentials)
        return

    if args.scout_only:
        scout = UnattendedTopicScout()
        cands = scout.discover_candidates(category_filter=args.category, limit=5)
        print(json.dumps([c.model_dump() for c in cands], ensure_ascii=False, indent=2))
        return

    pipe = RickyHuangUnattendedPipeline()
    summary = pipe.run(
        custom_topic=args.topic,
        category=args.category,
        seed_urls=args.seed_url or None,
        episode_id=args.episode_id,
        num_chapters=args.chapters,
    )

    ep_dir = Path(summary["episode_dir"])
    explicit_upload = args.upload_youtube is True
    should_upload = default_auto_yt if args.upload_youtube is None else bool(args.upload_youtube)
    if should_upload:
        if not explicit_upload and resolve_youtube_token_path() is None:
            console.print("[yellow]⚠ Skipping default YouTube upload on this host (no local YouTube OAuth token; run on B850M or via ./bin/rickyhuang-upload).[/yellow]")
        else:
            console.rule("[bold cyan]YouTube Upload (B850M Master · Idempotent + CC + Funnel Comment)")
            yt_rep = upload_episode_to_youtube(
                ep_dir=ep_dir,
                privacy_status=args.privacy,
                publish_at=args.publish_at,
                upload_short=not args.no_short_upload,
                upload_captions=default_captions and (not args.no_captions),
                post_short_comment=default_comment and (not args.no_funnel_comment),
                force=args.force_upload,
            )
            summary["youtube_upload"] = yt_rep
            console.print(f"[green]✓ Uploaded Long to YouTube ({yt_rep['long']['privacy_status']}):[/green] {yt_rep['long']['url']}")
            if isinstance(yt_rep.get("short"), dict) and yt_rep["short"].get("url"):
                console.print(f"[green]✓ Uploaded Short to YouTube ({yt_rep['short']['privacy_status']}):[/green] {yt_rep['short']['url']}")

    if args.send_telegram:
        console.rule("[bold cyan]Telegram Bot Delivery (B850M Master)")
        tg_script = PROJECT_ROOT / "scripts/send_to_telegram.py"
        subprocess.run([sys.executable, str(tg_script), "--episodes", str(ep_dir)], check=True)

    if not args.no_sync_hub:
        _sync_back_to_alan_hub()

    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
