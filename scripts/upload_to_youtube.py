#!/usr/bin/env python3
"""
Upload Ricky Huang (@rickyhuang) Long Video + Thumbnail + Funnel Short to YouTube from B850M.
Uses migrated OAuth refresh token directly (zero interactive re-authorization).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from garychen_pipeline.youtube_uploader import upload_episode_to_youtube, verify_youtube_auth


def main():
    ap = argparse.ArgumentParser(description="Upload Ricky Huang episode directly to YouTube from B850M")
    ap.add_argument("--verify-auth", action="store_true", help="Read-only verification of migrated YouTube OAuth token")
    ap.add_argument("--episode-dir", default=None, help="Episode directory under outputs/ (or full path)")
    ap.add_argument("--privacy", choices=["private", "unlisted", "public"], default="private")
    ap.add_argument("--publish-at", default=None, help="Optional RFC3339 publishAt timestamp (e.g. 2026-12-04T12:00:00Z)")
    ap.add_argument("--no-short", action="store_true", help="Skip uploading the funnel Short")
    ap.add_argument("--token-path", default=None, help="Optional override path to OAuth token JSON")
    args = ap.parse_args()

    if args.verify_auth:
        info = verify_youtube_auth(token_path=args.token_path, enforce_channel_lock=True)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        sys.exit(0 if info.get("ok") else 1)

    if not args.episode_dir:
        ap.error("--episode-dir is required unless --verify-auth is set")

    ep_path = Path(args.episode_dir)
    if not ep_path.is_dir():
        ep_path = PROJECT_ROOT / "outputs" / args.episode_dir
    report = upload_episode_to_youtube(
        ep_dir=ep_path,
        privacy_status=args.privacy,
        publish_at=args.publish_at,
        upload_short=not args.no_short,
        token_path=args.token_path,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
