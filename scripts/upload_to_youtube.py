#!/usr/bin/env python3
"""
Upload Ricky Huang (@rickyhuang) Long Video + Thumbnail + zh-TW CC Subtitles + Funnel Short
(+ Shorts funnel comment) directly to YouTube from B850M.
Uses migrated OAuth refresh token directly (zero interactive re-authorization) and is idempotent.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from garychen_pipeline.config import is_running_on_b850, load_unattended_defaults
from garychen_pipeline.seo import audit_episode_seo, refresh_episode_seo_pack
from garychen_pipeline.youtube_uploader import (
    attach_episode_extras,
    check_episode_upload_eligibility,
    update_episodes_metadata_batch,
    upload_episode_to_youtube,
    upload_episodes_batch,
    verify_youtube_auth,
)


def _resolve_ep_dir(raw: str) -> Path:
    p = Path(raw)
    if p.is_dir():
        return p.resolve()
    cand = PROJECT_ROOT / "outputs" / raw
    if cand.is_dir():
        return cand.resolve()
    raise FileNotFoundError(f"Episode directory not found: {raw}")


def _discover_pending_episodes(include_uploaded: bool = False) -> list[Path]:
    out_root = PROJECT_ROOT / "outputs"
    found: list[Path] = []
    if not out_root.is_dir():
        return found
    for d in sorted(out_root.iterdir()):
        if not d.is_dir() or not d.name.startswith("ricky_"):
            continue
        if not (d / "run_summary.json").is_file():
            continue
        if not ((d / "rickyhuang_long.mp4").is_file() or (d / "garychen_long.mp4").is_file()):
            continue
        rep_p = d / "youtube_upload_report.json"
        if include_uploaded:
            if rep_p.is_file():
                found.append(d.resolve())
        else:
            eligible, _reason = check_episode_upload_eligibility(d)
            if not eligible:
                continue
            if not rep_p.is_file():
                found.append(d.resolve())
            else:
                try:
                    rep = json.loads(rep_p.read_text(encoding="utf-8"))
                    if not (rep.get("long") or {}).get("video_id"):
                        found.append(d.resolve())
                except Exception:
                    found.append(d.resolve())
    return found


def _discover_all_scripted_episodes() -> list[Path]:
    out_root = PROJECT_ROOT / "outputs"
    found: list[Path] = []
    if not out_root.is_dir():
        return found
    for d in sorted(out_root.iterdir()):
        if d.is_dir() and d.name.startswith("ricky_") and (d / "episode_script.json").is_file():
            found.append(d.resolve())
    return found


def _sync_back_to_hub():
    sync_script = PROJECT_ROOT / "scripts/sync_b850_to_hub.sh"
    if is_running_on_b850() and sync_script.is_file():
        try:
            subprocess.run(["bash", str(sync_script)], check=False, timeout=120)
        except Exception as exc:
            print(f"[upload_to_youtube] Non-fatal sync to alan-hub skipped: {exc}", flush=True)


def main():
    defaults = load_unattended_defaults()
    ap = argparse.ArgumentParser(description="Upload Ricky Huang episode(s) directly to YouTube from B850M")
    ap.add_argument("episodes", nargs="*", help="Episode ID(s) under outputs/ or full directory paths")
    ap.add_argument("--verify-auth", action="store_true", help="Read-only verification of migrated YouTube OAuth token")
    ap.add_argument("--episode-dir", action="append", default=[], help="Episode directory under outputs/ (repeatable)")
    ap.add_argument("--all-pending", action="store_true", help="Upload all completed outputs/ricky_* episodes without a YouTube upload report")
    ap.add_argument("--attach-extras", action="store_true", help="Attach missing thumbnail, zh-TW CC subtitles, category playlists, and comments to already-uploaded episodes")
    ap.add_argument("--update-metadata", action="store_true", help="Refresh SEO packs and push updated title/description/tags/category/playlist to already-uploaded YouTube videos")
    ap.add_argument("--refresh-seo-local", action="store_true", help="Refresh local SEO packs (episode_script.json + youtube_publish_pack.md) without calling YouTube API")
    ap.add_argument("--audit-seo", action="store_true", help="Print 0-100 YouTube SEO scorecard for local episodes")
    ap.add_argument("--privacy", choices=["private", "unlisted", "public"], default=str(defaults.get("default_upload_privacy", "private")))
    ap.add_argument("--publish-at", default=None, help="Optional RFC3339 publishAt timestamp (single-episode mode)")
    ap.add_argument("--no-short", action="store_true", help="Skip uploading the funnel Short")
    ap.add_argument("--no-captions", action="store_true", help="Skip uploading zh-TW VTT CC subtitles")
    ap.add_argument("--no-comment", action="store_true", help="Skip posting long engagement / Shorts funnel comments")
    ap.add_argument("--no-playlist", action="store_true", help="Skip auto-assigning videos to category playlists")
    ap.add_argument("--no-suggest", action="store_true", help="Disable live YouTube zh-TW autocomplete lookup during SEO refresh")
    ap.add_argument("--force", action="store_true", help="Force re-upload even if youtube_upload_report.json already exists")
    ap.add_argument("--no-sync-hub", action="store_true", help="Skip syncing youtube_upload_report.json back to alan-hub")
    ap.add_argument("--token-path", default=None, help="Optional override path to OAuth token JSON")
    args = ap.parse_args()

    if args.verify_auth:
        info = verify_youtube_auth(token_path=args.token_path, enforce_channel_lock=True)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        sys.exit(0 if info.get("ok") else 1)

    raw_targets = [*args.episode_dir, *args.episodes]
    if args.audit_seo:
        targets = [_resolve_ep_dir(x) for x in raw_targets] if raw_targets else _discover_all_scripted_episodes()
        audits = [audit_episode_seo(ep_p) for ep_p in targets]
        print(json.dumps(audits if len(audits) > 1 else (audits[0] if audits else []), ensure_ascii=False, indent=2))
        return

    if args.refresh_seo_local:
        targets = [_resolve_ep_dir(x) for x in raw_targets] if raw_targets else _discover_all_scripted_episodes()
        packs = [
            refresh_episode_seo_pack(ep_p, use_youtube_suggest=not args.no_suggest, write_files=True)
            for ep_p in targets
        ]
        summary_out = [
            {
                "episode_id": p["episode_id"],
                "long_title": p["long_title"],
                "short_title": p["short_title"],
                "primary_keyword": p["primary_keyword"],
                "category_id": p["category_id"],
                "playlist_name": p["playlist_name"],
                "tags_count": len(p["long_tags"]),
                "hashtags": p["hashtags"],
                "seo_score": p["seo_audit"]["score"],
                "seo_grade": p["seo_audit"]["grade"],
                "warnings": p["seo_audit"]["warnings"],
            }
            for p in packs
        ]
        print(json.dumps(summary_out if len(summary_out) > 1 else (summary_out[0] if summary_out else []), ensure_ascii=False, indent=2))
        return

    if args.update_metadata:
        targets = [_resolve_ep_dir(x) for x in raw_targets] if raw_targets else _discover_pending_episodes(include_uploaded=True)
        if not targets:
            print("No uploaded episodes found to update metadata.", flush=True)
            return
        reports = update_episodes_metadata_batch(
            ep_dirs=targets,
            assign_playlist=not args.no_playlist,
            use_youtube_suggest=not args.no_suggest,
            token_path=args.token_path,
        )
        if not args.no_sync_hub:
            _sync_back_to_hub()
        print(json.dumps(reports if len(reports) > 1 else reports[0], ensure_ascii=False, indent=2))
        return

    if args.attach_extras:
        targets = [_resolve_ep_dir(x) for x in raw_targets] if raw_targets else _discover_pending_episodes(include_uploaded=True)
        if not targets:
            print("No uploaded episodes found to attach extras.", flush=True)
            return
        playlist_cache: dict[str, str] = {}
        reports = [
            attach_episode_extras(
                ep_dir=ep_p,
                upload_captions=not args.no_captions,
                post_short_comment=not args.no_comment,
                post_long_comment=not args.no_comment,
                assign_playlist=not args.no_playlist,
                token_path=args.token_path,
                playlist_cache=playlist_cache,
            )
            for ep_p in targets
        ]
        if not args.no_sync_hub:
            _sync_back_to_hub()
        print(json.dumps(reports if len(reports) > 1 else reports[0], ensure_ascii=False, indent=2))
        return

    if args.all_pending:
        targets = _discover_pending_episodes(include_uploaded=False)
        if not targets:
            print("No pending episodes found under outputs/ricky_*.", flush=True)
            return
    else:
        if not raw_targets:
            ap.error("Provide episode ID(s), --episode-dir, --all-pending, --attach-extras, --update-metadata, --refresh-seo-local, --audit-seo, or --verify-auth")
        targets = [_resolve_ep_dir(x) for x in raw_targets]

    if len(targets) == 1:
        result: object = upload_episode_to_youtube(
            ep_dir=targets[0],
            privacy_status=args.privacy,
            publish_at=args.publish_at,
            upload_short=not args.no_short,
            upload_captions=not args.no_captions,
            post_short_comment=not args.no_comment,
            force=args.force,
            token_path=args.token_path,
        )
    else:
        result = upload_episodes_batch(
            ep_dirs=targets,
            privacy_status=args.privacy,
            upload_short=not args.no_short,
            upload_captions=not args.no_captions,
            post_short_comment=not args.no_comment,
            force=args.force,
            token_path=args.token_path,
        )

    if not args.no_sync_hub:
        _sync_back_to_hub()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
