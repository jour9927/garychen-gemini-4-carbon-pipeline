#!/usr/bin/env python3
"""
Ricky Huang (@rickyhuang-g9l) Daily Unattended 1-Episode Production & YouTube Upload Runner.

Guarantees:
  1. Single-instance execution via exclusive flock (`/tmp/rickyhuang_daily_production.lock`).
  2. At most 1 brand-new episode produced & uploaded per Asia/Taipei calendar day (`--skip-if-today-done`).
  3. STRICT new-only YouTube upload policy: NEVER uploads legacy/pre-cutoff episodes (`ep01..ep07`, `v2..v7`, etc.).
     Only uploads newly produced `v8_*` episodes created after `upload_min_created_at`.
  4. Mirrors metadata & reports back to `alan-hub` and triggers GitHub push after completion.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from garychen_pipeline.config import OUTPUTS_DIR, is_running_on_b850, load_unattended_defaults
from garychen_pipeline.orchestrator import RickyHuangUnattendedPipeline
from garychen_pipeline.topic_scout import UnattendedTopicScout
from garychen_pipeline.youtube_uploader import (
    _parse_iso_dt,
    assert_episode_upload_eligible,
    check_episode_upload_eligibility,
    upload_episode_to_youtube,
    verify_youtube_auth,
)

TAIPEI_TZ = ZoneInfo("Asia/Taipei")
LOCK_FILE = Path("/tmp/rickyhuang_daily_production.lock")


def _today_taipei_str(now: dt.datetime | None = None) -> str:
    cur = now.astimezone(TAIPEI_TZ) if now else dt.datetime.now(TAIPEI_TZ)
    return cur.strftime("%Y-%m-%d")


def _episode_created_date_taipei(summary: dict[str, Any]) -> str | None:
    created = _parse_iso_dt(str(summary.get("created_at") or ""))
    if created is None:
        return None
    return created.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d")


def _find_todays_new_episodes(today_str: str, outputs_root: Path = OUTPUTS_DIR) -> tuple[list[Path], list[Path]]:
    """
    Return `(uploaded_today, pending_new_today)` considering ONLY new-only eligible episodes
    created on `today_str` (Asia/Taipei). Legacy episodes are strictly ignored.
    """
    uploaded_today: list[Path] = []
    pending_today: list[Path] = []
    if not outputs_root.is_dir():
        return uploaded_today, pending_today

    for ep_dir in sorted(outputs_root.iterdir()):
        if not ep_dir.is_dir() or not ep_dir.name.startswith("ricky_"):
            continue
        summary_p = ep_dir / "run_summary.json"
        if not summary_p.is_file():
            continue
        try:
            summary = json.loads(summary_p.read_text(encoding="utf-8"))
        except Exception:
            continue
        eligible, _reason = check_episode_upload_eligibility(ep_dir, summary=summary)
        if not eligible:
            continue
        if _episode_created_date_taipei(summary) != today_str:
            continue

        rep_p = ep_dir / "youtube_upload_report.json"
        has_yt = False
        if rep_p.is_file():
            try:
                rep = json.loads(rep_p.read_text(encoding="utf-8"))
                has_yt = bool((rep.get("long") or {}).get("video_id"))
            except Exception:
                has_yt = False
        if has_yt:
            uploaded_today.append(ep_dir.resolve())
        else:
            pending_today.append(ep_dir.resolve())
    return uploaded_today, pending_today


def _resolve_publish_at(publish_time_hhmm: str | None, now: dt.datetime | None = None) -> str | None:
    if not publish_time_hhmm:
        return None
    raw = publish_time_hhmm.strip()
    if not raw:
        return None
    hh, mm = [int(x) for x in raw.split(":", 1)]
    cur = now.astimezone(TAIPEI_TZ) if now else dt.datetime.now(TAIPEI_TZ)
    target = cur.replace(hour=hh, minute=mm, second=0, microsecond=0)
    # YouTube requires publishAt to be in the future (give at least 20 minutes headroom)
    if target <= cur + dt.timedelta(minutes=20):
        target = target + dt.timedelta(days=1)
    return target.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sync_back_to_hub() -> None:
    sync_script = PROJECT_ROOT / "scripts/sync_b850_to_hub.sh"
    if is_running_on_b850() and sync_script.is_file():
        try:
            subprocess.run(["bash", str(sync_script), "--trigger-push"], check=False, timeout=180)
        except Exception as exc:
            print(f"[daily_production] Non-fatal sync to alan-hub skipped: {exc}", flush=True)


def main() -> None:
    defaults = load_unattended_defaults()
    ap = argparse.ArgumentParser(description="Ricky Huang Daily 1-Episode Unattended Production & New-Only YouTube Upload")
    ap.add_argument(
        "--skip-if-today-done",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Exit cleanly if a new episode has already been produced and uploaded today (Asia/Taipei)",
    )
    ap.add_argument("--category", choices=["ai_agent", "vibe_coding", "ai_fundamentals"], default=None)
    ap.add_argument("--chapters", type=int, default=int(defaults.get("chapters", 8)))
    ap.add_argument(
        "--privacy",
        choices=["private", "unlisted", "public"],
        default=str(defaults.get("default_upload_privacy", "private")),
        help="YouTube upload privacy for daily episodes (default from config)",
    )
    ap.add_argument(
        "--publish-time",
        default=str(defaults.get("daily_publish_time", "") or ""),
        help="Optional Asia/Taipei HH:MM scheduled public release time (sets privacy=private + publishAt)",
    )
    ap.add_argument("--send-telegram", action="store_true", help="Also deliver finished pack to Telegram")
    ap.add_argument("--no-sync-hub", action="store_true", help="Skip syncing metadata back to alan-hub")
    ap.add_argument("--dry-run", action="store_true", help="Verify lock, auth, today's quota, fresh topic, and new-only guard without rendering/uploading")
    args = ap.parse_args()

    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = open(LOCK_FILE, "w", encoding="utf-8")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("[daily_production] Another daily production run is already active; skipping.", flush=True)
        sys.exit(0)

    try:
        today_str = _today_taipei_str()
        daily_target = max(1, int(defaults.get("daily_target_per_day", 1)))
        uploaded_today, pending_today = _find_todays_new_episodes(today_str)

        if args.dry_run:
            yt_auth = verify_youtube_auth(enforce_channel_lock=True)
            scout = UnattendedTopicScout()
            cands = scout.discover_candidates(category_filter=args.category, limit=3)
            legacy_blocked_sample: list[dict[str, Any]] = []
            if OUTPUTS_DIR.is_dir():
                for d in sorted(OUTPUTS_DIR.iterdir()):
                    if d.is_dir() and (d / "run_summary.json").is_file():
                        ok, reason = check_episode_upload_eligibility(d)
                        legacy_blocked_sample.append({"episode_id": d.name, "upload_eligible": ok, "reason": reason})
            out = {
                "ok": bool(yt_auth.get("ok")) and len(cands) > 0,
                "mode": "dry_run",
                "today_taipei": today_str,
                "daily_target": daily_target,
                "uploaded_new_today": [p.name for p in uploaded_today],
                "pending_new_today": [p.name for p in pending_today],
                "would_skip_today": bool(args.skip_if_today_done and len(uploaded_today) >= daily_target),
                "upload_privacy": args.privacy,
                "publish_at_preview": _resolve_publish_at(args.publish_time),
                "upload_new_only": bool(defaults.get("upload_new_only", True)),
                "upload_min_created_at": str(defaults.get("upload_min_created_at", "")),
                "youtube_auth": {"ok": yt_auth.get("ok"), "channel": yt_auth.get("custom_url"), "error": yt_auth.get("error")},
                "next_fresh_topics": [
                    {"topic_id": c.topic_id, "entity": c.primary_entity, "category": c.category, "score": c.score, "title": c.title}
                    for c in cands
                ],
                "existing_outputs_upload_guard": legacy_blocked_sample,
            }
            print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
            sys.exit(0 if out["ok"] else 1)

        if args.skip_if_today_done and len(uploaded_today) >= daily_target:
            print(
                f"[daily_production] Today ({today_str} Asia/Taipei) already completed {len(uploaded_today)}/{daily_target} "
                f"new episode(s): {[p.name for p in uploaded_today]}. Skipping.",
                flush=True,
            )
            sys.exit(0)

        # Verify YouTube OAuth before investing GPU time
        yt_auth = verify_youtube_auth(enforce_channel_lock=True)
        if not yt_auth.get("ok"):
            raise RuntimeError(f"YouTube OAuth preflight failed: {yt_auth.get('error')}")

        if pending_today:
            ep_dir = pending_today[0]
            print(
                f"[daily_production] Resuming YouTube upload for today's newly rendered episode: {ep_dir.name}",
                flush=True,
            )
            summary = json.loads((ep_dir / "run_summary.json").read_text(encoding="utf-8"))
        else:
            print(f"[daily_production] Starting fresh daily episode production for {today_str} (Asia/Taipei)...", flush=True)
            pipe = RickyHuangUnattendedPipeline()
            summary = pipe.run(
                custom_topic=None,
                category=args.category,
                seed_urls=None,
                episode_id=None,
                num_chapters=args.chapters,
            )
            ep_dir = Path(summary["episode_dir"]).resolve()

        # Hard new-only upload verification before touching YouTube API
        assert_episode_upload_eligible(ep_dir, summary=summary)

        pub_at = _resolve_publish_at(args.publish_time)
        yt_rep = upload_episode_to_youtube(
            ep_dir=ep_dir,
            privacy_status=args.privacy,
            publish_at=pub_at,
            upload_short=bool(defaults.get("generate_funnel_short", True)),
            upload_captions=bool(defaults.get("upload_captions", True)),
            post_short_comment=bool(defaults.get("post_short_funnel_comment", True)),
            force=False,
        )
        summary["youtube_upload"] = yt_rep

        if args.send_telegram:
            tg_script = PROJECT_ROOT / "scripts/send_to_telegram.py"
            subprocess.run([sys.executable, str(tg_script), "--episodes", str(ep_dir)], check=False)

        if not args.no_sync_hub:
            _sync_back_to_hub()

        print(
            json.dumps(
                {
                    "ok": True,
                    "today_taipei": today_str,
                    "episode_id": summary.get("episode_id"),
                    "pipeline_version": summary.get("pipeline_version"),
                    "long_url": (yt_rep.get("long") or {}).get("url"),
                    "short_url": (yt_rep.get("short") or {}).get("url"),
                    "privacy": (yt_rep.get("long") or {}).get("privacy_status"),
                    "publish_at": (yt_rep.get("long") or {}).get("publish_at", ""),
                },
                ensure_ascii=False,
                indent=2,
            ),
            flush=True,
        )
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        lock_fh.close()


if __name__ == "__main__":
    main()
