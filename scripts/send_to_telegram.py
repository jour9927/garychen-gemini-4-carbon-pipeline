#!/usr/bin/env python3
"""
Send Ricky Huang (@rickyhuang) Long + Funnel Shorts + Publish Pack directly to Telegram from B850M.
Automatically loads migrated Bot Token & Chat ID from configs/telegram.json or ~/.config/rickyhuang/telegram.json.
Auto-transcodes >48MB long MP4 to a Telegram-safe <45MB temporary H.264 file and cleans it up after delivery.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx

PROJECT_ROOT = Path(__file__).resolve().parents[1]
USER_TG_CFG = Path.home() / ".config/rickyhuang/telegram.json"
REPO_TG_CFG = PROJECT_ROOT / "configs/telegram.json"


def load_telegram_credentials(
    explicit_token: str | None = None,
    explicit_chat_id: str | None = None,
) -> tuple[str, str]:
    token = (
        explicit_token
        or os.environ.get("GC_TG_BOT_TOKEN")
        or os.environ.get("FIVERR_TG_BOT_TOKEN")
        or os.environ.get("TELEGRAM_BOT_TOKEN")
        or ""
    ).strip()
    chat_id = (
        explicit_chat_id
        or os.environ.get("GC_TG_CHAT_ID")
        or os.environ.get("TELEGRAM_CHAT_ID")
        or os.environ.get("TG_CHAT_ID")
        or ""
    ).strip()

    for cfg_path in (REPO_TG_CFG, USER_TG_CFG):
        if cfg_path.is_file():
            try:
                d = json.loads(cfg_path.read_text(encoding="utf-8"))
                token = token or str(d.get("bot_token") or d.get("token") or "").strip()
                chat_id = chat_id or str(d.get("chat_id") or "").strip()
            except Exception:
                pass

    if not token or not chat_id:
        oc_cfg = Path.home() / ".openclaw-realtime/openclaw.json"
        if oc_cfg.is_file():
            try:
                oc = json.loads(oc_cfg.read_text(encoding="utf-8"))
                tg = (oc.get("channels") or {}).get("telegram") or {}
                if not token:
                    if tg.get("botToken"):
                        token = str(tg["botToken"]).strip()
                    elif tg.get("tokenFile"):
                        tf = Path(str(tg["tokenFile"])).expanduser()
                        if tf.is_file():
                            token = tf.read_text(encoding="utf-8").strip()
                if not chat_id:
                    allow = tg.get("allowFrom") or []
                    if allow:
                        chat_id = str(allow[0]).strip()
            except Exception:
                pass

    return token, chat_id


def verify_telegram_auth(explicit_token: str | None = None, explicit_chat_id: str | None = None) -> dict:
    token, chat_id = load_telegram_credentials(explicit_token, explicit_chat_id)
    if not token:
        return {"ok": False, "error": "Missing Telegram bot_token in configs/telegram.json or ~/.config/rickyhuang/telegram.json"}
    try:
        r = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=10.0)
        r.raise_for_status()
        res = r.json()
        bot = res.get("result") or {}
        return {
            "ok": bool(res.get("ok")),
            "bot_username": bot.get("username", ""),
            "bot_id": bot.get("id"),
            "chat_id": chat_id,
            "config_source": str(REPO_TG_CFG if REPO_TG_CFG.is_file() else USER_TG_CFG),
        }
    except Exception as exc:
        return {"ok": False, "chat_id": chat_id, "error": str(exc)}


def resolve_chat_id(token: str, explicit_chat_id: str | None = None) -> str:
    _, cfg_cid = load_telegram_credentials(token, explicit_chat_id)
    if cfg_cid:
        return cfg_cid
    r = httpx.get(f"https://api.telegram.org/bot{token}/getUpdates?limit=20", timeout=15.0)
    r.raise_for_status()
    updates = r.json().get("result", [])
    for upd in reversed(updates):
        msg = upd.get("message") or upd.get("channel_post") or {}
        chat = msg.get("chat") or {}
        if chat.get("id"):
            return str(chat["id"])
    raise RuntimeError("No chat_id found. Configure configs/telegram.json or pass --chat-id.")


def _ensure_telegram_sized_video(orig_mp4: Path, duration_sec: float) -> tuple[Path, bool]:
    """Returns (path_to_send, should_cleanup). Transcodes cleanly to <44MB if over Telegram 50MB Bot API cap."""
    max_bytes = 47 * 1024 * 1024
    if orig_mp4.stat().st_size <= max_bytes:
        return orig_mp4, False
    tmp_mp4 = orig_mp4.parent / "_tg_stream_tmp.mp4"
    dur = max(30.0, float(duration_sec or 600.0))
    # Reserve 96k audio + container overhead, aim for ~41 MB total
    total_kbps = int((41.0 * 8.0 * 1024.0) / dur)
    v_kbps = max(240, min(1400, total_kbps - 110))
    scale = "1280:720" if v_kbps < 520 else "1920:1080"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(orig_mp4),
            "-vf", f"scale={scale},fps=30",
            "-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{v_kbps}k", "-maxrate", f"{int(v_kbps * 1.15)}k",
            "-bufsize", f"{v_kbps * 2}k", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k", "-ar", "44100",
            "-movflags", "+faststart", str(tmp_mp4),
        ],
        stdin=subprocess.DEVNULL,
        check=True,
    )
    return tmp_mp4, True


def send_episode(client: httpx.Client, token: str, chat_id: str, ep_dir: Path):
    summary = json.loads((ep_dir / "run_summary.json").read_text(encoding="utf-8"))
    orig_long = ep_dir / "rickyhuang_long.mp4"
    if not orig_long.exists():
        orig_long = ep_dir / "garychen_long.mp4"

    short_mp4 = ep_dir / "rickyhuang_short_funnel.mp4"
    if not short_mp4.exists():
        short_mp4 = ep_dir / "garychen_short_funnel.mp4"
    pub_md = ep_dir / "youtube_publish_pack.md"
    thumb_png = ep_dir / "thumbnail.png"
    yt_rep_p = ep_dir / "youtube_upload_report.json"

    yt_lines = ""
    if yt_rep_p.is_file():
        try:
            yr = json.loads(yt_rep_p.read_text(encoding="utf-8"))
            long_u = (yr.get("long") or {}).get("url", "")
            short_u = (yr.get("short") or {}).get("url", "")
            if long_u:
                yt_lines += f"\n• YouTube 長片：{long_u}"
            if short_u:
                yt_lines += f"\n• YouTube Shorts：{short_u}"
        except Exception:
            pass

    header = (
        f"🎬 *{summary['long_title']}*\n"
        f"• 集數：`{summary['episode_id']}`\n"
        f"• 長片規格：`1920x1080 @ 60fps`（{summary['long_duration_sec']:.1f}s / {summary['beats_count']} 幕漸進動畫）\n"
        f"• 推流 Shorts：`1080x1920 @ 60fps`（{summary['short_duration_sec']:.1f}s）\n"
        f"• 查證公開來源：{summary['sources_count']} 組（含 {summary['live_screenshots_count']} 張實時網頁截圖）"
        f"{yt_lines}"
    )
    client.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data={"chat_id": chat_id, "text": header, "parse_mode": "Markdown"},
    ).raise_for_status()

    if thumb_png.is_file():
        with open(thumb_png, "rb") as tf:
            client.post(
                f"https://api.telegram.org/bot{token}/sendPhoto",
                data={"chat_id": chat_id, "caption": f"🖼 16:9 封面圖｜{summary['long_title']}"},
                files={"photo": (thumb_png.name, tf, "image/png")},
            ).raise_for_status()

    send_long, cleanup_long = _ensure_telegram_sized_video(orig_long, float(summary.get("long_duration_sec", 600.0)))
    try:
        files_long: dict = {"video": (send_long.name, open(send_long, "rb"), "video/mp4")}
        if thumb_png.is_file():
            files_long["thumbnail"] = ("thumb.png", open(thumb_png, "rb"), "image/png")
        try:
            r_long = client.post(
                f"https://api.telegram.org/bot{token}/sendVideo",
                data={
                    "chat_id": chat_id,
                    "caption": f"📺 16:9 完整長片｜{summary['long_title']}",
                    "supports_streaming": "true",
                },
                files=files_long,
            )
            r_long.raise_for_status()
            print(f"[TG] Sent Long video: {send_long.name} ({send_long.stat().st_size / (1024*1024):.1f} MB)")
        finally:
            for _, fh, _ in files_long.values():
                fh.close()
    finally:
        if cleanup_long:
            send_long.unlink(missing_ok=True)

    if short_mp4.is_file():
        with open(short_mp4, "rb") as sf:
            r_short = client.post(
                f"https://api.telegram.org/bot{token}/sendVideo",
                data={
                    "chat_id": chat_id,
                    "caption": f"📱 9:16 對應推流 Shorts｜{summary['short_title']} (1080x1920 @ 60fps)",
                    "width": 1080,
                    "height": 1920,
                    "supports_streaming": "true",
                },
                files={"video": (short_mp4.name, sf, "video/mp4")},
            )
            r_short.raise_for_status()
            print(f"[TG] Sent Funnel Short: {short_mp4.name} ({short_mp4.stat().st_size / (1024*1024):.1f} MB)")

    if pub_md.is_file():
        with open(pub_md, "rb") as df:
            client.post(
                f"https://api.telegram.org/bot{token}/sendDocument",
                data={"chat_id": chat_id, "caption": f"📄 YouTube 上架資訊包（時間戳＋公開來源）｜{summary['episode_id']}"},
                files={"document": (pub_md.name, df, "text/markdown")},
            ).raise_for_status()


def main():
    ap = argparse.ArgumentParser(description="Send Ricky Huang episode via Telegram Bot API (B850M native)")
    ap.add_argument("--verify-auth", action="store_true", help="Read-only check of Telegram Bot API credentials (getMe)")
    ap.add_argument("--token", default=None)
    ap.add_argument("--chat-id", default=None)
    ap.add_argument("--episodes", nargs="*", default=[])
    args = ap.parse_args()

    if args.verify_auth:
        info = verify_telegram_auth(args.token, args.chat_id)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        sys.exit(0 if info.get("ok") else 1)

    token, _ = load_telegram_credentials(args.token, args.chat_id)
    if not token:
        sys.exit("Missing Telegram bot token (configure configs/telegram.json, ~/.config/rickyhuang/telegram.json, or --token).")

    chat_id = resolve_chat_id(token, args.chat_id)
    print(f"[TG] Target chat_id={chat_id}")
    with httpx.Client(timeout=240.0) as client:
        for ep in args.episodes:
            ep_dir = Path(ep)
            if not ep_dir.is_dir():
                ep_dir = PROJECT_ROOT / "outputs" / ep
            if ep_dir.is_dir():
                send_episode(client, token, chat_id, ep_dir)
    print("[TG] ALL_EPISODES_SENT_OK")


if __name__ == "__main__":
    main()
