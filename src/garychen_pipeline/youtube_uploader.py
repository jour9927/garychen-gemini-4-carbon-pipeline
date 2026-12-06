from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from .config import (
    CONFIGS_DIR,
    EpisodeScript,
    USER_CRED_DIR,
    load_channel_brand,
    load_seo_defaults,
    load_unattended_defaults,
)
from .seo import (
    audit_episode_seo,
    build_long_engagement_comment,
    build_seo_tags,
    build_short_metadata,
    infer_primary_keyword,
    refresh_episode_seo_pack,
)

YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/youtube.readonly",
]

MAX_THUMBNAIL_BYTES = 1_950_000
RETRIABLE_HTTP_STATUS = {500, 502, 503, 504}
LEGACY_EPISODE_RE = re.compile(r"^(?:ep\d+_|v[2-7]_ep\d+_|ricky_ep0[1-7]_)", re.IGNORECASE)


def _parse_iso_dt(raw: str | None) -> dt.datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def check_episode_upload_eligibility(
    ep_dir: Path,
    summary: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """
    Enforce the strict new-only YouTube upload guardrail:
      - Hard-blocks all legacy episodes (pre-cutoff IDs / v2..v7 / ricky_ep01..07).
      - Requires `pipeline_version` starting with `min_pipeline_version_prefix` (default `v8_`).
      - Requires `created_at` >= `upload_min_created_at` AND primary MP4 mtime >= `upload_min_created_at`.
    """
    ep_path = Path(ep_dir).resolve()
    cfg = load_unattended_defaults()
    blocked = {str(x).strip() for x in (cfg.get("blocked_legacy_episodes") or []) if str(x).strip()}

    if summary is None:
        summary_p = ep_path / "run_summary.json"
        if not summary_p.is_file():
            return False, f"Missing run_summary.json in {ep_path.name}"
        try:
            summary = json.loads(summary_p.read_text(encoding="utf-8"))
        except Exception as exc:
            return False, f"Unreadable run_summary.json in {ep_path.name}: {exc}"

    ep_id = str(summary.get("episode_id") or ep_path.name).strip()
    for candidate_name in (ep_path.name, ep_id):
        if candidate_name in blocked or LEGACY_EPISODE_RE.match(candidate_name):
            return False, f"Legacy episode '{candidate_name}' is permanently blocked from YouTube upload (new-only policy)"

    if not bool(cfg.get("upload_new_only", True)):
        return True, "eligible (upload_new_only disabled)"

    min_ver_prefix = str(cfg.get("min_pipeline_version_prefix") or "v8_").strip()
    pipe_ver = str(summary.get("pipeline_version") or "").strip()
    if not pipe_ver or (min_ver_prefix and not pipe_ver.startswith(min_ver_prefix)):
        return False, (
            f"Episode '{ep_id}' lacks required new pipeline_version "
            f"(got '{pipe_ver or 'missing'}', need prefix '{min_ver_prefix}')"
        )

    cutoff_dt = _parse_iso_dt(str(cfg.get("upload_min_created_at") or ""))
    created_dt = _parse_iso_dt(str(summary.get("created_at") or ""))
    if created_dt is None:
        return False, f"Episode '{ep_id}' is missing valid created_at timestamp (new-only policy)"
    if cutoff_dt is not None and created_dt < cutoff_dt:
        return False, (
            f"Episode '{ep_id}' created_at ({created_dt.isoformat()}) precedes "
            f"new-only cutoff ({cutoff_dt.isoformat()})"
        )

    long_mp4 = ep_path / "rickyhuang_long.mp4"
    if not long_mp4.is_file():
        long_mp4 = ep_path / "garychen_long.mp4"
    if not long_mp4.is_file():
        return False, f"Missing rendered long MP4 in {ep_path.name}"
    if cutoff_dt is not None:
        mp4_mtime = dt.datetime.fromtimestamp(long_mp4.stat().st_mtime, tz=dt.timezone.utc)
        if mp4_mtime < cutoff_dt:
            return False, (
                f"Episode '{ep_id}' video file mtime ({mp4_mtime.isoformat()}) precedes "
                f"new-only cutoff ({cutoff_dt.isoformat()})"
            )

    return True, "eligible"


def assert_episode_upload_eligible(ep_dir: Path, summary: dict[str, Any] | None = None) -> None:
    ok, reason = check_episode_upload_eligibility(ep_dir, summary=summary)
    if not ok:
        raise ValueError(f"[NEW-ONLY UPLOAD GUARD] {reason}")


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


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_quota_exceeded_error(exc: Exception) -> bool:
    txt = str(exc).lower()
    return ("quotaexceeded" in txt) or ("exceeded your" in txt and "quota" in txt)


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


def _build_youtube_client(token_path: str | Path | None = None, enforce_channel_lock: bool = True) -> tuple[Any, dict[str, Any]]:
    from googleapiclient.discovery import build

    auth_info = verify_youtube_auth(token_path=token_path, enforce_channel_lock=enforce_channel_lock)
    if not auth_info.get("ok"):
        raise RuntimeError(f"YouTube auth verification failed: {auth_info.get('error')}")
    creds = _load_refreshed_credentials(Path(auth_info["token_path"]))
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    return yt, auth_info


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


def _sanitize_yt_text(text: str, max_len: int) -> str:
    """Strip characters forbidden by YouTube Data API v3 (`<` / `>`) and enforce max length."""
    cleaned = (text or "").replace("<", "「").replace(">", "」").strip()
    return cleaned[:max_len]


def _extract_publish_description(ep_dir: Path, summary: dict[str, Any]) -> str:
    pub_md = ep_dir / "youtube_publish_pack.md"
    if pub_md.is_file():
        txt = pub_md.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"## 📺.*?```text\s*\n(.*?)\n```", txt, re.DOTALL)
        if not m:
            m = re.search(r"```text\s*\n(.*?)\n```", txt, re.DOTALL)
        if m:
            return m.group(1).strip()
    return str(summary.get("long_title") or "")


def _extract_tags(ep_dir: Path, summary: dict[str, Any]) -> list[str]:
    seo_cfg = load_seo_defaults()
    brand = load_channel_brand()
    script_p = ep_dir / "episode_script.json"
    if script_p.is_file():
        try:
            sc = EpisodeScript.model_validate_json(script_p.read_text(encoding="utf-8"))
            if sc.seo_tags and len(sc.seo_tags) >= 12:
                return list(sc.seo_tags[: int(seo_cfg.get("target_tags_max", 24))])
            pk = sc.primary_keyword or infer_primary_keyword(
                sc.title, summary=sc.youtube_description_summary, hashtags=sc.hashtags
            )
            return build_seo_tags(
                title=sc.title,
                primary_keyword=pk,
                secondary_keywords=sc.secondary_keywords,
                hashtags=sc.hashtags,
                category=sc.category,
                summary=sc.youtube_description_summary,
                brand=brand,
                use_youtube_suggest=False,
                max_tags=int(seo_cfg.get("target_tags_max", 24)),
            )
        except Exception:
            pass
    title = str(summary.get("long_title") or ep_dir.name)
    return build_seo_tags(
        title=title,
        primary_keyword=infer_primary_keyword(title),
        brand=brand,
        use_youtube_suggest=False,
        max_tags=int(seo_cfg.get("target_tags_max", 24)),
    )


def _load_episode_script_safe(ep_dir: Path) -> EpisodeScript | None:
    script_p = ep_dir / "episode_script.json"
    if not script_p.is_file():
        return None
    try:
        return EpisodeScript.model_validate_json(script_p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _ensure_category_playlist(
    yt: Any,
    playlist_title: str,
    category: str = "ai_agent",
    playlist_cache: dict[str, str] | None = None,
) -> tuple[str | None, str]:
    """Find or create a channel playlist by title (idempotent, quota-safe)."""
    title_clean = _sanitize_yt_text(playlist_title, 140)
    if not title_clean:
        return None, "skipped_empty"
    if playlist_cache is not None and title_clean in playlist_cache:
        return playlist_cache[title_clean], "found_cached"

    try:
        page_token = None
        while True:
            resp = yt.playlists().list(
                part="snippet",
                mine=True,
                maxResults=50,
                pageToken=page_token,
            ).execute()
            for it in resp.get("items") or []:
                t = str((it.get("snippet") or {}).get("title") or "").strip()
                pid = str(it.get("id") or "")
                if t and pid and playlist_cache is not None:
                    playlist_cache[t] = pid
                if t == title_clean and pid:
                    return pid, "existing"
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
    except Exception as exc:
        if _is_quota_exceeded_error(exc):
            return None, "deferred_quota"
        print(f"[youtube_uploader] Playlist list warning: {exc}", flush=True)
        return None, f"error: {str(exc)[:160]}"

    brand = load_channel_brand()
    pl_desc = (
        f"{brand.name} 頻道精選系列《{title_clean}》——聚焦最新 AI Agent、Claude Code、MCP 與 Vibe Coding 實戰拆解。\n"
        f"完整文章與提示詞模板：{brand.skool_cta}"
    )
    try:
        created = yt.playlists().insert(
            part="snippet,status",
            body={
                "snippet": {
                    "title": title_clean,
                    "description": _sanitize_yt_text(pl_desc, 4900),
                    "defaultLanguage": "zh-TW",
                },
                "status": {"privacyStatus": "public"},
            },
        ).execute()
        pid = str(created.get("id") or "")
        if pid and playlist_cache is not None:
            playlist_cache[title_clean] = pid
        return pid or None, "created"
    except Exception as exc:
        if _is_quota_exceeded_error(exc):
            return None, "deferred_quota"
        print(f"[youtube_uploader] Playlist create warning for '{title_clean}': {exc}", flush=True)
        return None, f"error: {str(exc)[:160]}"


def _add_video_to_playlist(
    yt: Any,
    video_id: str,
    playlist_title: str,
    category: str = "ai_agent",
    playlist_cache: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Idempotently add a video to its category playlist."""
    pid, p_state = _ensure_category_playlist(yt, playlist_title, category=category, playlist_cache=playlist_cache)
    if not pid:
        return {"status": p_state, "playlist_title": playlist_title}

    try:
        page_token = None
        while True:
            resp = yt.playlistItems().list(
                part="snippet",
                playlistId=pid,
                maxResults=50,
                pageToken=page_token,
            ).execute()
            for it in resp.get("items") or []:
                rid = str(((it.get("snippet") or {}).get("resourceId") or {}).get("videoId") or "")
                if rid == video_id:
                    return {
                        "status": "already_in_playlist",
                        "playlist_id": pid,
                        "playlist_title": playlist_title,
                    }
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
    except Exception as exc:
        if _is_quota_exceeded_error(exc):
            return {"status": "deferred_quota", "playlist_id": pid, "playlist_title": playlist_title}

    try:
        yt.playlistItems().insert(
            part="snippet",
            body={
                "snippet": {
                    "playlistId": pid,
                    "resourceId": {"kind": "youtube#video", "videoId": video_id},
                }
            },
        ).execute()
        return {
            "status": "added",
            "playlist_id": pid,
            "playlist_title": playlist_title,
        }
    except Exception as exc:
        if _is_quota_exceeded_error(exc):
            return {"status": "deferred_quota", "playlist_id": pid, "playlist_title": playlist_title}
        print(f"[youtube_uploader] Playlist add warning for {video_id}: {exc}", flush=True)
        return {"status": "error", "playlist_id": pid, "playlist_title": playlist_title, "error": str(exc)[:180]}


def _post_top_level_comment(
    yt: Any,
    video_id: str,
    comment_text: str,
    dedup_needle: str,
    known_privacy: str = "",
) -> dict[str, Any]:
    """Idempotently post a top-level comment (defers gracefully if video is private)."""
    privacy = known_privacy or _get_live_video_privacy(yt, video_id)
    if privacy == "private":
        return {
            "status": "deferred_private",
            "comment_text": comment_text,
            "note": "YouTube API disallows comments on private videos; run `./bin/rickyhuang-upload --attach-extras` after switching to unlisted/public.",
        }

    try:
        threads = yt.commentThreads().list(
            part="snippet",
            videoId=video_id,
            maxResults=20,
            textFormat="plainText",
        ).execute()
        for it in threads.get("items") or []:
            top = (it.get("snippet") or {}).get("topLevelComment") or {}
            txt = str((top.get("snippet") or {}).get("textOriginal") or "")
            if dedup_needle and dedup_needle in txt:
                return {
                    "status": "already_exists",
                    "comment_id": str(top.get("id") or it.get("id") or ""),
                    "comment_text": txt,
                }
    except Exception as exc:
        if _is_quota_exceeded_error(exc):
            return {"status": "deferred_quota", "comment_text": comment_text}

    try:
        body = {
            "snippet": {
                "videoId": video_id,
                "topLevelComment": {
                    "snippet": {
                        "textOriginal": comment_text,
                    }
                },
            }
        }
        resp = yt.commentThreads().insert(part="snippet", body=body).execute()
        top = (resp.get("snippet") or {}).get("topLevelComment") or {}
        return {
            "status": "posted",
            "comment_id": str(top.get("id") or resp.get("id") or ""),
            "comment_text": comment_text,
        }
    except Exception as exc:
        if _is_quota_exceeded_error(exc):
            return {"status": "deferred_quota", "comment_text": comment_text}
        if "commentsdisabled" in str(exc).lower() or "private" in str(exc).lower():
            return {"status": "deferred_private", "comment_text": comment_text, "error": str(exc)[:180]}
        print(f"[youtube_uploader] Comment warning for {video_id}: {exc}", flush=True)
        return {"status": "error", "comment_text": comment_text, "error": str(exc)[:220]}


def _prepare_thumbnail_media(thumbnail_path: Path):
    from googleapiclient.http import MediaFileUpload, MediaIoBaseUpload

    raw_bytes = thumbnail_path.read_bytes()
    if len(raw_bytes) <= MAX_THUMBNAIL_BYTES:
        mime = "image/jpeg" if thumbnail_path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
        return MediaFileUpload(str(thumbnail_path), mimetype=mime)

    from PIL import Image

    img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    buf = io.BytesIO()
    for q in (92, 86, 80):
        buf.seek(0)
        buf.truncate(0)
        img.save(buf, format="JPEG", quality=q, optimize=True)
        if buf.tell() <= MAX_THUMBNAIL_BYTES:
            break
    buf.seek(0)
    return MediaIoBaseUpload(buf, mimetype="image/jpeg", resumable=False)


def _apply_thumbnail(yt: Any, video_id: str, thumbnail_path: Path) -> tuple[bool, str]:
    try:
        t_media = _prepare_thumbnail_media(thumbnail_path)
        yt.thumbnails().set(videoId=video_id, media_body=t_media).execute()
        return True, "applied"
    except Exception as exc:
        if _is_quota_exceeded_error(exc):
            return False, "deferred_quota"
        print(f"[youtube_uploader] Thumbnail upload warning for {video_id}: {exc}", flush=True)
        return False, f"error: {str(exc)[:180]}"


def _upload_caption_vtt(
    yt: Any,
    video_id: str,
    vtt_path: Path,
    language: str = "zh-TW",
    name: str = "繁體中文",
) -> dict[str, Any]:
    if not vtt_path.is_file() or vtt_path.stat().st_size < 16:
        return {"status": "missing_file", "file": str(vtt_path)}

    from googleapiclient.http import MediaFileUpload

    try:
        existing = yt.captions().list(part="snippet", videoId=video_id).execute()
        for item in existing.get("items") or []:
            sn = item.get("snippet") or {}
            if sn.get("language") == language and sn.get("trackKind", "standard") == "standard":
                return {
                    "status": "already_exists",
                    "caption_id": str(item.get("id", "")),
                    "language": language,
                    "file": str(vtt_path),
                }
    except Exception as exc:
        if _is_quota_exceeded_error(exc):
            return {"status": "deferred_quota", "language": language, "file": str(vtt_path)}

    body = {
        "snippet": {
            "videoId": video_id,
            "language": language,
            "name": name,
            "isDraft": False,
        }
    }
    try:
        media = MediaFileUpload(str(vtt_path), mimetype="text/vtt", resumable=True)
        resp = yt.captions().insert(part="snippet", body=body, media_body=media).execute()
        return {
            "status": "applied",
            "caption_id": str(resp.get("id", "")),
            "language": language,
            "file": str(vtt_path),
        }
    except Exception as exc:
        if _is_quota_exceeded_error(exc):
            return {"status": "deferred_quota", "language": language, "file": str(vtt_path)}
        print(f"[youtube_uploader] Caption upload warning for {video_id}: {exc}", flush=True)
        return {"status": "error", "language": language, "file": str(vtt_path), "error": str(exc)[:220]}


def _build_short_funnel_comment(long_url: str, long_title: str) -> str:
    return (
        f"📺 完整 15 分鐘實戰長片看這裡 👉 {long_url}\n"
        f"《{long_title}》\n"
        "歡迎按讚訂閱，留言告訴我你想看下一個 AI 實戰拆解！"
    )


def _get_live_video_privacy(yt: Any, video_id: str) -> str:
    try:
        resp = yt.videos().list(part="status", id=video_id).execute()
        items = resp.get("items") or []
        if items:
            return str((items[0].get("status") or {}).get("privacyStatus") or "")
    except Exception:
        pass
    return ""


def _post_short_funnel_comment(
    yt: Any,
    short_video_id: str,
    long_url: str,
    long_title: str,
    known_privacy: str = "",
) -> dict[str, Any]:
    comment_text = _build_short_funnel_comment(long_url, long_title)
    return _post_top_level_comment(
        yt=yt,
        video_id=short_video_id,
        comment_text=comment_text,
        dedup_needle=long_url,
        known_privacy=known_privacy,
    )


def _upload_single_video(
    yt: Any,
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    privacy_status: str = "private",
    publish_at: str | None = None,
    category_id: str | None = None,
    thumbnail_path: Path | None = None,
) -> dict[str, Any]:
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    resolved_cat = str(category_id or load_seo_defaults().get("category_id", "27"))
    clean_title = _sanitize_yt_text(title, 100)
    clean_desc = _sanitize_yt_text(description, 4950)
    clean_tags = [_sanitize_yt_text(t, 42) for t in tags if _sanitize_yt_text(t, 42)]

    status_body: dict[str, Any] = {
        "privacyStatus": "private" if publish_at else privacy_status,
        "selfDeclaredMadeForKids": False,
    }
    if publish_at:
        status_body["publishAt"] = publish_at

    body = {
        "snippet": {
            "title": clean_title,
            "description": clean_desc,
            "tags": clean_tags,
            "categoryId": resolved_cat,
            "defaultLanguage": "zh-TW",
            "defaultAudioLanguage": "zh-TW",
        },
        "status": status_body,
    }
    file_sha256 = _sha256_file(video_path)
    media = MediaFileUpload(str(video_path), chunksize=8 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)

    resp = None
    retries = 0
    last_pct = -1
    print(f"[youtube_uploader] Uploading {video_path.name} ({video_path.stat().st_size / 1e6:.2f} MB) -> {title[:60]}", flush=True)
    while resp is None:
        try:
            status, resp = req.next_chunk()
            retries = 0
            if status is not None:
                pct = int(status.progress() * 100)
                if pct >= last_pct + 20:
                    print(f"[youtube_uploader]   {video_path.name}: {pct}%", flush=True)
                    last_pct = pct
        except HttpError as exc:
            code = getattr(exc.resp, "status", None)
            if code in RETRIABLE_HTTP_STATUS and retries < 5:
                retries += 1
                sleep_s = min(30, 2 ** retries)
                print(f"[youtube_uploader]   transient HTTP {code}; retry {retries}/5 in {sleep_s}s", flush=True)
                time.sleep(sleep_s)
                continue
            raise
        except (OSError, TimeoutError) as exc:
            if retries < 5:
                retries += 1
                sleep_s = min(30, 2 ** retries)
                print(f"[youtube_uploader]   transient network error ({exc}); retry {retries}/5 in {sleep_s}s", flush=True)
                time.sleep(sleep_s)
                continue
            raise

    vid_id = str(resp["id"])
    print(f"[youtube_uploader]   DONE -> https://www.youtube.com/watch?v={vid_id}", flush=True)

    thumb_applied = False
    thumb_status = "none"
    if thumbnail_path and thumbnail_path.is_file():
        thumb_applied, thumb_status = _apply_thumbnail(yt, vid_id, thumbnail_path)

    return {
        "video_id": vid_id,
        "url": f"https://www.youtube.com/watch?v={vid_id}",
        "title": clean_title,
        "category_id": resolved_cat,
        "tags_count": len(clean_tags),
        "privacy_status": status_body["privacyStatus"],
        "publish_at": publish_at or "",
        "thumbnail_applied": thumb_applied,
        "thumbnail_status": thumb_status,
        "caption": {"status": "pending"},
        "sha256": file_sha256,
        "file": str(video_path),
    }


def _update_video_snippet(
    yt: Any,
    video_id: str,
    title: str,
    description: str,
    tags: list[str],
    category_id: str,
) -> dict[str, Any]:
    """Push updated SEO snippet (title, description, tags, categoryId, language) via videos().update."""
    clean_title = _sanitize_yt_text(title, 100)
    clean_desc = _sanitize_yt_text(description, 4950)
    clean_tags = [_sanitize_yt_text(t, 42) for t in tags if _sanitize_yt_text(t, 42)]
    body = {
        "id": video_id,
        "snippet": {
            "title": clean_title,
            "description": clean_desc,
            "tags": clean_tags,
            "categoryId": str(category_id),
            "defaultLanguage": "zh-TW",
            "defaultAudioLanguage": "zh-TW",
        },
    }
    try:
        yt.videos().update(part="snippet", body=body).execute()
        return {
            "status": "updated",
            "title": clean_title,
            "category_id": str(category_id),
            "tags_count": len(clean_tags),
            "description_chars": len(clean_desc),
        }
    except Exception as exc:
        if _is_quota_exceeded_error(exc):
            return {"status": "deferred_quota"}
        print(f"[youtube_uploader] Metadata update warning for {video_id}: {exc}", flush=True)
        return {"status": "error", "error": str(exc)[:220]}


def _persist_report(ep_dir: Path, report: dict[str, Any], summary: dict[str, Any] | None = None) -> None:
    report_p = ep_dir / "youtube_upload_report.json"
    tmp_p = report_p.with_suffix(".json.tmp")
    tmp_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_p.replace(report_p)

    summary_p = ep_dir / "run_summary.json"
    if summary_p.is_file():
        try:
            cur_summary = summary if summary is not None else json.loads(summary_p.read_text(encoding="utf-8"))
            cur_summary["youtube_upload"] = report
            tmp_s = summary_p.with_suffix(".json.tmp")
            tmp_s.write_text(json.dumps(cur_summary, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_s.replace(summary_p)
        except Exception as exc:
            print(f"[youtube_uploader] Warning updating run_summary.json: {exc}", flush=True)


def _load_existing_report(ep_dir: Path) -> dict[str, Any] | None:
    report_p = ep_dir / "youtube_upload_report.json"
    if not report_p.is_file():
        return None
    try:
        data = json.loads(report_p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _resolve_episode_files(ep_dir: Path) -> tuple[Path, Path | None, Path | None, Path, Path]:
    long_mp4 = ep_dir / "rickyhuang_long.mp4"
    if not long_mp4.is_file():
        long_mp4 = ep_dir / "garychen_long.mp4"
    if not long_mp4.is_file():
        raise FileNotFoundError(f"Long MP4 not found in {ep_dir}")

    short_mp4: Path | None = ep_dir / "rickyhuang_short_funnel.mp4"
    if not short_mp4.is_file():
        alt = ep_dir / "garychen_short_funnel.mp4"
        short_mp4 = alt if alt.is_file() else None

    thumb_png = ep_dir / "thumbnail.png"
    return (
        long_mp4,
        short_mp4,
        thumb_png if thumb_png.is_file() else None,
        ep_dir / "long_subtitles.vtt",
        ep_dir / "short_subtitles.vtt",
    )


def attach_episode_extras(
    ep_dir: Path,
    upload_captions: bool = True,
    post_short_comment: bool = True,
    post_long_comment: bool = True,
    assign_playlist: bool = True,
    token_path: str | Path | None = None,
    yt: Any | None = None,
    auth_info: dict[str, Any] | None = None,
    playlist_cache: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Attach missing thumbnail, zh-TW VTT captions, category playlist, long engagement comment, and Shorts funnel comment."""
    ep_dir = Path(ep_dir).resolve()
    report = _load_existing_report(ep_dir)
    if not report or not (report.get("long") or {}).get("video_id"):
        raise FileNotFoundError(f"No valid youtube_upload_report.json found in {ep_dir}")

    summary_p = ep_dir / "run_summary.json"
    summary = json.loads(summary_p.read_text(encoding="utf-8")) if summary_p.is_file() else {}
    _, _, thumb_png, long_vtt, short_vtt = _resolve_episode_files(ep_dir)
    script = _load_episode_script_safe(ep_dir)
    seo_cfg = load_seo_defaults()
    brand = load_channel_brand()

    if yt is None or auth_info is None:
        yt, auth_info = _build_youtube_client(token_path=token_path, enforce_channel_lock=True)

    long_entry = report["long"]
    if thumb_png and not long_entry.get("thumbnail_applied"):
        ok, st = _apply_thumbnail(yt, long_entry["video_id"], thumb_png)
        long_entry["thumbnail_applied"] = ok
        long_entry["thumbnail_status"] = st
        _persist_report(ep_dir, report, summary)

    if upload_captions:
        cur_cap = (long_entry.get("caption") or {}).get("status", "")
        if cur_cap not in ("applied", "already_exists"):
            long_entry["caption"] = _upload_caption_vtt(yt, long_entry["video_id"], long_vtt)
            _persist_report(ep_dir, report, summary)

    if assign_playlist and bool(seo_cfg.get("auto_playlist", True)):
        cur_pl = (long_entry.get("playlist") or {}).get("status", "")
        if cur_pl not in ("added", "already_in_playlist"):
            cat = script.category if script else "ai_agent"
            pl_title = str((seo_cfg.get("playlists") or {}).get(cat) or "")
            if pl_title:
                long_entry["playlist"] = _add_video_to_playlist(
                    yt=yt,
                    video_id=long_entry["video_id"],
                    playlist_title=pl_title,
                    category=cat,
                    playlist_cache=playlist_cache,
                )
                _persist_report(ep_dir, report, summary)

    if post_long_comment and bool(seo_cfg.get("post_long_engagement_comment", True)) and script is not None:
        cur_lcmt = (long_entry.get("engagement_comment") or {}).get("status", "")
        if cur_lcmt not in ("posted", "already_exists"):
            live_priv = _get_live_video_privacy(yt, long_entry["video_id"])
            if live_priv:
                long_entry["privacy_status"] = live_priv
            cmt_txt = build_long_engagement_comment(script, brand=brand, primary_keyword=script.primary_keyword)
            long_entry["engagement_comment"] = _post_top_level_comment(
                yt=yt,
                video_id=long_entry["video_id"],
                comment_text=cmt_txt,
                dedup_needle=brand.skool_cta,
                known_privacy=live_priv or str(long_entry.get("privacy_status") or ""),
            )
            _persist_report(ep_dir, report, summary)

    short_entry = report.get("short")
    if isinstance(short_entry, dict) and short_entry.get("video_id"):
        if upload_captions:
            cur_scap = (short_entry.get("caption") or {}).get("status", "")
            if cur_scap not in ("applied", "already_exists"):
                short_entry["caption"] = _upload_caption_vtt(yt, short_entry["video_id"], short_vtt)
                _persist_report(ep_dir, report, summary)

        if post_short_comment:
            cur_cmt = (short_entry.get("funnel_comment") or {}).get("status", "")
            if cur_cmt not in ("posted", "already_exists"):
                live_priv = _get_live_video_privacy(yt, short_entry["video_id"])
                if live_priv:
                    short_entry["privacy_status"] = live_priv
                short_entry["funnel_comment"] = _post_short_funnel_comment(
                    yt=yt,
                    short_video_id=short_entry["video_id"],
                    long_url=long_entry["url"],
                    long_title=str(long_entry.get("title") or summary.get("long_title") or ep_dir.name),
                    known_privacy=live_priv or str(short_entry.get("privacy_status") or ""),
                )
                _persist_report(ep_dir, report, summary)

    report["extras_checked_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    _persist_report(ep_dir, report, summary)
    return report


def update_episode_metadata(
    ep_dir: Path,
    assign_playlist: bool = True,
    use_youtube_suggest: bool | None = None,
    token_path: str | Path | None = None,
    yt: Any | None = None,
    auth_info: dict[str, Any] | None = None,
    playlist_cache: dict[str, str] | None = None,
) -> dict[str, Any]:
    """
    Refresh local SEO pack (`episode_script.json`, `youtube_publish_pack.md`, `run_summary.json`)
    and push updated SEO title, description, tags, categoryId (27 Education), language, and
    category playlist to already-uploaded Long + Short videos on YouTube.
    """
    ep_dir = Path(ep_dir).resolve()
    report = _load_existing_report(ep_dir)
    if not report or not (report.get("long") or {}).get("video_id"):
        raise FileNotFoundError(f"No valid youtube_upload_report.json found in {ep_dir}")

    seo_pack = refresh_episode_seo_pack(ep_dir, use_youtube_suggest=use_youtube_suggest, write_files=True)
    summary_p = ep_dir / "run_summary.json"
    summary = json.loads(summary_p.read_text(encoding="utf-8")) if summary_p.is_file() else {}

    if yt is None or auth_info is None:
        yt, auth_info = _build_youtube_client(token_path=token_path, enforce_channel_lock=True)

    cat_id = seo_pack["category_id"]
    long_entry = report["long"]
    long_upd = _update_video_snippet(
        yt=yt,
        video_id=long_entry["video_id"],
        title=seo_pack["long_title"],
        description=seo_pack["long_description"],
        tags=seo_pack["long_tags"],
        category_id=cat_id,
    )
    if long_upd.get("status") == "updated":
        long_entry["title"] = long_upd["title"]
        long_entry["category_id"] = cat_id
        long_entry["tags_count"] = long_upd["tags_count"]
    long_entry["metadata_update"] = long_upd

    if assign_playlist and seo_pack.get("playlist_name"):
        long_entry["playlist"] = _add_video_to_playlist(
            yt=yt,
            video_id=long_entry["video_id"],
            playlist_title=seo_pack["playlist_name"],
            category=seo_pack["category"],
            playlist_cache=playlist_cache,
        )

    short_entry = report.get("short")
    if isinstance(short_entry, dict) and short_entry.get("video_id"):
        short_upd = _update_video_snippet(
            yt=yt,
            video_id=short_entry["video_id"],
            title=seo_pack["short_title"],
            description=seo_pack["short_description"],
            tags=seo_pack["short_tags"],
            category_id=cat_id,
        )
        if short_upd.get("status") == "updated":
            short_entry["title"] = short_upd["title"]
            short_entry["category_id"] = cat_id
            short_entry["tags_count"] = short_upd["tags_count"]
        short_entry["metadata_update"] = short_upd

    audit = seo_pack.get("seo_audit") or audit_episode_seo(ep_dir)
    report["seo_score"] = audit.get("score", 0)
    report["seo_grade"] = audit.get("grade", "")
    report["metadata_updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    _persist_report(ep_dir, report, summary)
    return report


def update_episodes_metadata_batch(
    ep_dirs: list[Path],
    assign_playlist: bool = True,
    use_youtube_suggest: bool | None = None,
    token_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Batch-refresh SEO packs and update metadata/playlists for multiple already-uploaded episodes."""
    yt, auth_info = _build_youtube_client(token_path=token_path, enforce_channel_lock=True)
    playlist_cache: dict[str, str] = {}
    return [
        update_episode_metadata(
            ep_dir=Path(ep_dir).resolve(),
            assign_playlist=assign_playlist,
            use_youtube_suggest=use_youtube_suggest,
            yt=yt,
            auth_info=auth_info,
            playlist_cache=playlist_cache,
        )
        for ep_dir in ep_dirs
    ]


def upload_episode_to_youtube(
    ep_dir: Path,
    privacy_status: str = "private",
    publish_at: str | None = None,
    upload_short: bool = True,
    upload_captions: bool = True,
    post_short_comment: bool = True,
    force: bool = False,
    token_path: str | Path | None = None,
    yt: Any | None = None,
    auth_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Idempotent upload of rendered Long video (+ thumbnail + zh-TW VTT captions) and Funnel Short
    (+ zh-TW VTT captions + funnel comment) directly from B850M to Ricky Huang (@rickyhuang-g9l).
    """
    ep_dir = Path(ep_dir).resolve()
    summary_p = ep_dir / "run_summary.json"
    if not summary_p.is_file():
        raise FileNotFoundError(f"Missing run_summary.json in {ep_dir}")
    summary = json.loads(summary_p.read_text(encoding="utf-8"))
    assert_episode_upload_eligible(ep_dir, summary=summary)

    if yt is None or auth_info is None:
        yt, auth_info = _build_youtube_client(token_path=token_path, enforce_channel_lock=True)

    long_mp4, short_mp4, thumb_png, long_vtt, short_vtt = _resolve_episode_files(ep_dir)
    existing = None if force else _load_existing_report(ep_dir)

    report: dict[str, Any] = (
        dict(existing)
        if existing
        else {
            "episode_id": summary.get("episode_id", ep_dir.name),
            "uploaded_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "channel_id": auth_info["channel_id"],
            "channel_title": auth_info["title"],
            "channel_custom_url": auth_info["custom_url"],
            "long": None,
            "short": None,
        }
    )

    seo_cfg = load_seo_defaults()
    category_id = str(seo_cfg.get("category_id", "27"))
    script = _load_episode_script_safe(ep_dir)
    desc = _extract_publish_description(ep_dir, summary)
    tags = _extract_tags(ep_dir, summary)

    # 1. Long Video (+ Thumbnail)
    existing_long = report.get("long")
    if isinstance(existing_long, dict) and existing_long.get("video_id"):
        print(f"[youtube_uploader] Skipping already-uploaded long video: {existing_long['url']}", flush=True)
        long_res = existing_long
        if thumb_png and not long_res.get("thumbnail_applied"):
            ok, st = _apply_thumbnail(yt, long_res["video_id"], thumb_png)
            long_res["thumbnail_applied"] = ok
            long_res["thumbnail_status"] = st
    else:
        long_res = _upload_single_video(
            yt=yt,
            video_path=long_mp4,
            title=str(summary.get("long_title") or ep_dir.name),
            description=desc,
            tags=tags,
            privacy_status=privacy_status,
            publish_at=publish_at,
            category_id=category_id,
            thumbnail_path=thumb_png,
        )
    report["long"] = long_res
    _persist_report(ep_dir, report, summary)

    # 2. Funnel Short (rich SEO title, description, hashtags & tags)
    short_res: dict[str, Any] | None = report.get("short")
    if upload_short and short_mp4 is not None:
        if isinstance(short_res, dict) and short_res.get("video_id"):
            print(f"[youtube_uploader] Skipping already-uploaded short video: {short_res['url']}", flush=True)
        else:
            long_title_final = str(long_res.get("title") or summary.get("long_title") or ep_dir.name)
            if script is not None:
                smeta = build_short_metadata(
                    script=script,
                    long_url=long_res["url"],
                    long_title=long_title_final,
                    long_tags=tags,
                    brand=load_channel_brand(),
                )
                short_title = smeta["short_title"]
                short_desc = smeta["short_description"]
                short_tags = smeta["short_tags"]
            else:
                short_title = str(summary.get("short_title") or f"{long_title_final} #Shorts")
                if "#shorts" not in short_title.lower():
                    short_title = f"{short_title[:91]} #Shorts"
                short_desc = (
                    f"👇 點擊左下角「關聯影片」看完整 15 分鐘實戰教學！\n"
                    f"📺 完整長片：《{long_title_final}》\n{long_res['url']}\n\n"
                    f"#Shorts #AIAgent #ClaudeCode #AI教學 #RickyHuang"
                )
                short_tags = list(dict.fromkeys([*tags, "Shorts"]))
            short_res = _upload_single_video(
                yt=yt,
                video_path=short_mp4,
                title=short_title,
                description=short_desc,
                tags=short_tags,
                privacy_status=privacy_status,
                publish_at=publish_at,
                category_id=category_id,
                thumbnail_path=None,
            )
        report["short"] = short_res
        _persist_report(ep_dir, report, summary)

    # 3. CC Subtitles, Playlist Assignment & Engagement / Funnel Comments
    if upload_captions or post_short_comment or bool(seo_cfg.get("auto_playlist", True)):
        report = attach_episode_extras(
            ep_dir=ep_dir,
            upload_captions=upload_captions,
            post_short_comment=post_short_comment,
            post_long_comment=post_short_comment,
            assign_playlist=bool(seo_cfg.get("auto_playlist", True)),
            yt=yt,
            auth_info=auth_info,
        )

    return report


def upload_episodes_batch(
    ep_dirs: list[Path],
    privacy_status: str = "private",
    publish_at_map: dict[str, str] | None = None,
    upload_short: bool = True,
    upload_captions: bool = True,
    post_short_comment: bool = True,
    force: bool = False,
    token_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """
    Two-phase quota-safe batch uploader:
      Phase 1: Upload all Long + Thumbnail + Short videos across all episodes first.
      Phase 2: Attach zh-TW CC subtitles & Shorts funnel comments (gracefully defers if daily quota is full or video is private).
    """
    for ep_dir in ep_dirs:
        assert_episode_upload_eligible(Path(ep_dir).resolve())

    yt, auth_info = _build_youtube_client(token_path=token_path, enforce_channel_lock=True)
    publish_at_map = publish_at_map or {}
    reports: list[dict[str, Any]] = []

    # Phase 1: prioritize video & thumbnail delivery
    for ep_dir in ep_dirs:
        ep_path = Path(ep_dir).resolve()
        pub_at = publish_at_map.get(ep_path.name)
        rep = upload_episode_to_youtube(
            ep_dir=ep_path,
            privacy_status=privacy_status,
            publish_at=pub_at,
            upload_short=upload_short,
            upload_captions=False,
            post_short_comment=False,
            force=force,
            yt=yt,
            auth_info=auth_info,
        )
        reports.append(rep)

    # Phase 2: attach CC subtitles, category playlists, and engagement / Shorts funnel comments
    playlist_cache: dict[str, str] = {}
    if upload_captions or post_short_comment:
        updated: list[dict[str, Any]] = []
        for ep_dir in ep_dirs:
            rep = attach_episode_extras(
                ep_dir=Path(ep_dir).resolve(),
                upload_captions=upload_captions,
                post_short_comment=post_short_comment,
                post_long_comment=post_short_comment,
                assign_playlist=True,
                yt=yt,
                auth_info=auth_info,
                playlist_cache=playlist_cache,
            )
            updated.append(rep)
        reports = updated

    return reports
