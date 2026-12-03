from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Any

from .config import CONFIGS_DIR, USER_CRED_DIR, load_channel_brand

YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/youtube.readonly",
]


def resolve_youtube_token_path(explicit: str | Path | None = None) -> Path | None:
    """Locate existing authorized Ricky Huang YouTube OAuth token (never prompts for re-auth)."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env_p = os.environ.get("GC_YT_TOKEN_PATH", "").strip()
    if env_p:
        candidates.append(Path(env_p).expanduser())
    candidates.extend(
        [
            CONFIGS_DIR / "youtube_token_rickyhuang.json",
            USER_CRED_DIR / "youtube_token.json",
            Path.home() / ".config/rickyhuang/youtube_token.json",
        ]
    )
    for cand in candidates:
        if cand.is_file() and cand.stat().st_size > 20:
            return cand
    return None


def _load_refreshed_credentials(token_path: Path):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    raw = json.loads(token_path.read_text(encoding="utf-8"))
    scopes = raw.get("scopes") or raw.get("scope")
    if isinstance(scopes, str):
        scopes = [s for s in scopes.split() if s]
    creds = Credentials.from_authorized_user_info(raw, scopes=scopes or YOUTUBE_SCOPES)
    if not creds.refresh_token:
        raise RuntimeError(f"YouTube token at {token_path} has no refresh_token; refusing interactive re-auth.")
    if not creds.valid or creds.expired:
        creds.refresh(Request())
        updated = dict(raw)
        updated["token"] = creds.token
        if creds.expiry:
            updated["expiry"] = creds.expiry.replace(tzinfo=dt.timezone.utc).isoformat()
        tmp = token_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(token_path)
    return creds


def verify_youtube_auth(token_path: str | Path | None = None, enforce_channel_lock: bool = True) -> dict[str, Any]:
    """Read-only verification that the migrated YouTube OAuth credential refreshes and matches Ricky Huang."""
    resolved = resolve_youtube_token_path(token_path)
    if not resolved:
        return {
            "ok": False,
            "error": "No YouTube OAuth token found in configs/youtube_token_rickyhuang.json or ~/.config/rickyhuang/youtube_token.json",
        }
    try:
        from googleapiclient.discovery import build

        creds = _load_refreshed_credentials(resolved)
        yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
        resp = yt.channels().list(part="snippet,statistics", mine=True).execute()
        items = resp.get("items") or []
        if not items:
            return {"ok": False, "token_path": str(resolved), "error": "Authenticated account owns no YouTube channel."}
        ch = items[0]
        sn = ch.get("snippet") or {}
        ch_id = ch.get("id", "")
        brand = load_channel_brand()
        expected_id = brand.youtube_channel_id
        if enforce_channel_lock and expected_id and ch_id != expected_id:
            return {
                "ok": False,
                "token_path": str(resolved),
                "channel_id": ch_id,
                "expected_channel_id": expected_id,
                "error": f"Channel mismatch: token belongs to {ch_id} ({sn.get('title')}), expected {expected_id}",
            }
        return {
            "ok": True,
            "token_path": str(resolved),
            "channel_id": ch_id,
            "title": sn.get("title", ""),
            "custom_url": sn.get("customUrl", ""),
            "scopes": list(creds.scopes or []),
        }
    except Exception as exc:
        return {"ok": False, "token_path": str(resolved), "error": str(exc)}


def _extract_publish_description(ep_dir: Path, summary: dict[str, Any]) -> str:
    pub_md = ep_dir / "youtube_publish_pack.md"
    if pub_md.is_file():
        txt = pub_md.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"```text\s*\n(.*?)\n```", txt, re.DOTALL)
        if m:
            return m.group(1).strip()
    return str(summary.get("long_title") or "")


def _extract_tags(ep_dir: Path, summary: dict[str, Any]) -> list[str]:
    tags: list[str] = ["Ricky Huang", "AI Agent", "Claude Code", "Vibe Coding", "AI 教學"]
    script_p = ep_dir / "episode_script.json"
    if script_p.is_file():
        try:
            sc = json.loads(script_p.read_text(encoding="utf-8"))
            for ht in sc.get("hashtags") or []:
                clean = str(ht).lstrip("#").strip()
                if clean and clean not in tags:
                    tags.append(clean)
        except Exception:
            pass
    return tags[:25]


def _upload_single_video(
    yt: Any,
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    privacy_status: str = "private",
    publish_at: str | None = None,
    category_id: str = "28",
    thumbnail_path: Path | None = None,
) -> dict[str, Any]:
    from googleapiclient.http import MediaFileUpload

    status_body: dict[str, Any] = {
        "privacyStatus": "private" if publish_at else privacy_status,
        "selfDeclaredMadeForKids": False,
    }
    if publish_at:
        status_body["publishAt"] = publish_at

    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:4950],
            "tags": tags,
            "categoryId": category_id,
            "defaultLanguage": "zh-TW",
            "defaultAudioLanguage": "zh-TW",
        },
        "status": status_body,
    }
    media = MediaFileUpload(str(video_path), chunksize=8 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    vid_id = str(resp["id"])

    thumb_applied = False
    if thumbnail_path and thumbnail_path.is_file():
        try:
            t_media = MediaFileUpload(str(thumbnail_path), mimetype="image/png")
            yt.thumbnails().set(videoId=vid_id, media_body=t_media).execute()
            thumb_applied = True
        except Exception as exc:
            print(f"[youtube_uploader] Thumbnail upload warning for {vid_id}: {exc}", flush=True)

    return {
        "video_id": vid_id,
        "url": f"https://www.youtube.com/watch?v={vid_id}",
        "title": title[:100],
        "privacy_status": status_body["privacyStatus"],
        "publish_at": publish_at or "",
        "thumbnail_applied": thumb_applied,
        "file": str(video_path),
    }


def upload_episode_to_youtube(
    ep_dir: Path,
    privacy_status: str = "private",
    publish_at: str | None = None,
    upload_short: bool = True,
    token_path: str | Path | None = None,
) -> dict[str, Any]:
    """Upload rendered Long video (+ thumbnail) and optional Funnel Short directly from B850M."""
    from googleapiclient.discovery import build

    ep_dir = Path(ep_dir).resolve()
    summary_p = ep_dir / "run_summary.json"
    if not summary_p.is_file():
        raise FileNotFoundError(f"Missing run_summary.json in {ep_dir}")
    summary = json.loads(summary_p.read_text(encoding="utf-8"))

    auth_info = verify_youtube_auth(token_path=token_path, enforce_channel_lock=True)
    if not auth_info.get("ok"):
        raise RuntimeError(f"YouTube auth verification failed: {auth_info.get('error')}")

    resolved = Path(auth_info["token_path"])
    creds = _load_refreshed_credentials(resolved)
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)

    long_mp4 = ep_dir / "rickyhuang_long.mp4"
    if not long_mp4.is_file():
        long_mp4 = ep_dir / "garychen_long.mp4"
    if not long_mp4.is_file():
        raise FileNotFoundError(f"Long MP4 not found in {ep_dir}")

    short_mp4 = ep_dir / "rickyhuang_short_funnel.mp4"
    if not short_mp4.is_file():
        short_mp4 = ep_dir / "garychen_short_funnel.mp4"
    thumb_png = ep_dir / "thumbnail.png"

    desc = _extract_publish_description(ep_dir, summary)
    tags = _extract_tags(ep_dir, summary)

    long_res = _upload_single_video(
        yt=yt,
        video_path=long_mp4,
        title=str(summary.get("long_title") or ep_dir.name),
        description=desc,
        tags=tags,
        privacy_status=privacy_status,
        publish_at=publish_at,
        thumbnail_path=thumb_png if thumb_png.is_file() else None,
    )

    short_res: dict[str, Any] | None = None
    if upload_short and short_mp4.is_file():
        short_title = str(summary.get("short_title") or f"{summary.get('long_title', ep_dir.name)} #Shorts")
        if "#shorts" not in short_title.lower():
            short_title = f"{short_title[:91]} #Shorts"
        short_desc = (
            f"完整 15 分鐘實戰長片：{long_res['url']}\n\n"
            f"{summary.get('long_title', '')}\n"
            "#Shorts #RickyHuang #AI"
        )
        short_res = _upload_single_video(
            yt=yt,
            video_path=short_mp4,
            title=short_title,
            description=short_desc,
            tags=list(dict.fromkeys([*tags, "Shorts"])),
            privacy_status=privacy_status,
            publish_at=publish_at,
            thumbnail_path=None,
        )

    report = {
        "episode_id": summary.get("episode_id", ep_dir.name),
        "uploaded_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "channel_id": auth_info["channel_id"],
        "channel_title": auth_info["title"],
        "channel_custom_url": auth_info["custom_url"],
        "long": long_res,
        "short": short_res,
    }
    report_p = ep_dir / "youtube_upload_report.json"
    report_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
