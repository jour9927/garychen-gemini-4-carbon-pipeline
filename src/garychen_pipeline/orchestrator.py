from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

from rich.console import Console

from .config import CrawledSource, EpisodeScript, OUTPUTS_DIR, TopicCandidate, is_running_on_colab, load_channel_brand, load_seo_defaults, load_unattended_defaults
from .crawler import PublicInfoCrawler
from .image_gen import RickyHuangImageGenerator
from .renderer_long import RickyHuangLongRenderer
from .renderer_short import RickyHuangShortsRenderer
from .scriptwriter import RickyHuangScriptwriter
from .seo import (
    _yt_tag_payload_len,
    audit_episode_seo,
    build_long_description,
    build_long_engagement_comment,
    build_seo_tags,
    build_short_metadata,
    clean_chapter_title,
    enrich_chapter_titles,
    infer_primary_keyword,
)
from .topic_scout import UnattendedTopicScout
from .voice_cloner import RickyHuangVoiceCloner

console = Console()


def _fmt_vtt_ts(sec: float) -> str:
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def _fmt_yt_chap_ts(sec: float) -> str:
    tot = max(0, int(sec))
    m, s = divmod(tot, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m}:{s:02d}"


def write_webvtt(cues: list[dict], out_vtt: Path):
    lines = ["WEBVTT", "Kind: captions", "Language: zh-TW", ""]
    for c in cues:
        lines.append(f"{_fmt_vtt_ts(c['start'])} --> {_fmt_vtt_ts(c['end'])}")
        lines.append(c["text"])
        lines.append("")
    out_vtt.write_text("\n".join(lines), encoding="utf-8")


class RickyHuangUnattendedPipeline:
    """
    V4 Studio Unattended Orchestrator (Ricky Huang @rickyhuang):
      1. Unattended Topic Scout
      2. Multi-Year SEC 10-K XBRL Time-Series + Live CNBC Market + GitHub Repo/PRs + Multi-View 1600x1000 Dark Captures
      3. Two-Stage Verbatim Ricky Huang Prose + Anti-Slop Critic + 28-Beat Remotion Choreographer + 10-Beat Pure-Remotion Short
      4. Qwen3-TTS-12Hz-1.7B-Base Native Taiwanese Voice Cloning + Studio Ambient Bed & Motivated Foley (-20.5 LUFS)
      5. PyTorch Dark-Matte Editorial Scene Generation
      6. High-Density 60fps Remotion Long Video (Camera Zoom/Cursor, Live Typing, Curve Wipes, Spring Reveals) + Portrait Thumbnail
      7. Pure-Remotion 1080x1920 @ 60fps Traffic-Funnel Short + YouTube Publish Pack
    """

    def __init__(self, outputs_root: Path | None = None):
        self.outputs_root = outputs_root or OUTPUTS_DIR
        self.scout = UnattendedTopicScout()
        self.scriptwriter = RickyHuangScriptwriter()
        self.voice_cloner = RickyHuangVoiceCloner()
        self.image_gen = RickyHuangImageGenerator()
        self.long_renderer = RickyHuangLongRenderer()
        self.short_renderer = RickyHuangShortsRenderer()

    def run(
        self,
        custom_topic: str | None = None,
        category: str | None = None,
        seed_urls: list[str] | None = None,
        episode_id: str | None = None,
        num_chapters: int = 8,
    ) -> dict:
        ts_slug = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        console.rule("[bold orange3]Stage 1/7 · 無人值守選題 (Unattended Topic Scout V4)")
        if episode_id and not custom_topic and (self.outputs_root / episode_id / "topic.json").exists():
            topic = TopicCandidate.model_validate_json((self.outputs_root / episode_id / "topic.json").read_text(encoding="utf-8"))
            ep_id = episode_id
        else:
            topic = self.scout.pick_unattended(custom_topic=custom_topic, category=category, seed_urls=seed_urls)
            ep_id = episode_id or f"ricky_{ts_slug}_{re.sub(r'[^a-zA-Z0-9]+', '_', topic.topic_id).strip('_')[:20]}"
        ep_dir = self.outputs_root / ep_id
        ep_dir.mkdir(parents=True, exist_ok=True)
        (ep_dir / "topic.json").write_text(topic.model_dump_json(indent=2), encoding="utf-8")
        console.print(f"[green]✓ Topic:[/green] {topic.title} [dim](entity={topic.primary_entity}, cat={topic.category}, tickers={topic.tickers})[/dim]")

        console.rule("[bold orange3]Stage 2/7 · 多年度 SEC 10-K 時序 / GitHub PR / 多視角暗色截圖爬蟲")
        sources_file = ep_dir / "crawled_sources.json"
        if sources_file.exists():
            sources = [CrawledSource.model_validate(x) for x in json.loads(sources_file.read_text(encoding="utf-8"))]
        else:
            crawler = PublicInfoCrawler()
            try:
                sources = crawler.gather_dossier(
                    queries=topic.seed_queries,
                    primary_entity=topic.primary_entity,
                    category=topic.category,
                    seed_urls=topic.seed_urls,
                    tickers=topic.tickers,
                    screenshots_dir=ep_dir / "source_screenshots",
                )
            finally:
                crawler.close()
            sources_file.write_text(
                json.dumps([s.model_dump() for s in sources], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        n_scr = sum((1 if s.screenshot_path else 0) + len(s.extra_screenshots) + (1 if s.live_video_path else 0) for s in sources)
        console.print(
            f"[green]✓ Verified {len(sources)} primary sources ({n_scr} distinct 1600x1000 dark views):[/green] "
            + ", ".join(f"[{s.source_id}] {s.domain}" for s in sources)
        )

        console.rule("[bold orange3]Stage 3/7 · 雙階段白話編劇 + 反廢話審稿 + 28幕 Remotion 視覺編排")
        script_file = ep_dir / "episode_script.json"
        if script_file.exists():
            script = EpisodeScript.model_validate_json(script_file.read_text(encoding="utf-8"))
        else:
            script = self.scriptwriter.generate_episode_script(
                topic=topic,
                sources=sources,
                episode_id=ep_id,
                num_chapters=num_chapters,
            )
            script_file.write_text(script.model_dump_json(indent=2), encoding="utf-8")
        console.print(f"[green]✓ Long Script:[/green] {script.title} ({len(script.beats)} Remotion beats / {len(script.chapters)} chapters)")
        console.print(f"[green]✓ Funnel Short:[/green] {script.short_title} ({len(script.short_beats)} Pure-Remotion vertical beats)")

        console.rule("[bold orange3]Stage 4/7 · CosyVoice 3 台灣原聲高起伏配音 + 錄音室環境底噪與擬真 Foley 混音")
        long_beat_reqs = [
            {
                "id": b.beat_id,
                "clauses": b.clauses,
                "spoken_clauses": b.spoken_clauses,
                "spoken_paragraph": b.spoken_paragraph,
                "chapter_index": b.chapter_index,
                "layout_type": b.layout_type,
                "voice_style": b.voice_style,
                "sfx_cue": b.sfx_cue,
            }
            for b in script.beats
        ]
        long_synth, tts_backend = self.voice_cloner.synthesize_beats(long_beat_reqs, ep_dir / "audio_long", is_short=False)
        long_master_wav = ep_dir / "long_master.wav"
        long_dur, long_cues = self.voice_cloner.build_master_timeline(
            long_synth, long_master_wav, inter_beat_pause=0.22, chapter_pause=0.52, category=script.category
        )
        write_webvtt(long_cues, ep_dir / "long_subtitles.vtt")
        console.print(f"[green]✓ Long Voiceover Mastered:[/green] {long_dur:.1f}s ({len(long_cues)} cues, -20.5 LUFS) via [cyan]{tts_backend}[/cyan]")

        short_beat_reqs = [
            {
                "id": sb.beat_id,
                "clauses": sb.clauses,
                "spoken_clauses": sb.spoken_clauses,
                "spoken_paragraph": sb.spoken_paragraph,
                "layout_type": sb.layout_type,
                "voice_style": sb.voice_style,
                "sfx_cue": sb.sfx_cue,
            }
            for sb in script.short_beats
        ]
        short_synth, tts_backend_s = self.voice_cloner.synthesize_beats(short_beat_reqs, ep_dir / "audio_short", is_short=True)
        short_master_wav = ep_dir / "short_master.wav"
        short_dur, short_cues = self.voice_cloner.build_master_timeline(
            short_synth, short_master_wav, inter_beat_pause=0.11, chapter_pause=0.16, category=script.category
        )
        write_webvtt(short_cues, ep_dir / "short_subtitles.vtt")
        console.print(f"[green]✓ Shorts Voiceover Mastered:[/green] {short_dur:.1f}s ({len(short_cues)} cues, -20.5 LUFS) via [cyan]{tts_backend_s}[/cyan]")

        console.rule("[bold orange3]Stage 5/7 · PyTorch 暗色插畫生成 (精準點綴，零廉價貼圖感)")
        img_reqs: list[dict] = []
        for idx, b in enumerate(script.beats):
            if b.layout_type == "concept_hero_split_3d" and b.ai_image_prompt:
                img_reqs.append({"id": b.beat_id, "prompt": b.ai_image_prompt, "width": 1024, "height": 768, "steps": 24, "seed": 5100 + idx * 31})
        img_map, img_backend = (self.image_gen.generate_batch(img_reqs, ep_dir / "images") if img_reqs else ({}, "pure_remotion_svg"))
        console.print(f"[green]✓ Generated {len(img_map)} Editorial Dark-Matte Illustrations[/green] via [cyan]{img_backend}[/cyan]")

        console.rule("[bold orange3]Stage 6/7 · V4 60fps 高密度 Remotion 動態引擎 (運鏡/打字/成長曲線/彈簧) + 封面圖")
        long_mp4 = ep_dir / "rickyhuang_long.mp4"
        thumb_png = ep_dir / "thumbnail.png"
        self.long_renderer.encode_video(
            script=script,
            line_cues=long_cues,
            master_audio_wav=long_master_wav,
            total_duration=long_dur,
            image_map=img_map,
            sources=sources,
            out_mp4=long_mp4,
            thumbnail_png=thumb_png,
        )
        console.print(f"[green]✓ Rendered V4 Long Video:[/green] {long_mp4} ({long_mp4.stat().st_size / (1024*1024):.2f} MB)")

        console.rule("[bold orange3]Stage 7/7 · V4 純 Remotion 1080x1920 @ 60fps 對應推流 Shorts 合成")
        short_mp4 = ep_dir / "rickyhuang_short_funnel.mp4"
        self.short_renderer.encode_short(
            script=script,
            line_cues=short_cues,
            master_audio_wav=short_master_wav,
            total_duration=short_dur,
            image_map=img_map,
            long_thumb_path=thumb_png,
            sources=sources,
            out_mp4=short_mp4,
        )
        # Automatic YouTube Shorts <59.0s shelf compliance guard
        if short_dur > 58.8:
            import subprocess
            spd_fix = min(1.20, short_dur / 57.6)
            tmp_s = ep_dir / "_short_58s_tmp.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(short_mp4),
                    "-filter:v", f"setpts=PTS/{spd_fix:.4f},fps=60",
                    "-filter:a", f"atempo={spd_fix:.4f}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(tmp_s),
                ],
                stdin=subprocess.DEVNULL,
                check=True,
            )
            tmp_s.replace(short_mp4)
            short_dur = round(short_dur / spd_fix, 3)
        publish_md = self._write_publish_pack(ep_dir, script, long_cues, sources)
        seo_cfg = load_seo_defaults()
        unattended_cfg = load_unattended_defaults()
        seo_audit = audit_episode_seo(ep_dir, script=script)
        pk = script.primary_keyword or infer_primary_keyword(
            script.title, summary=script.youtube_description_summary, hashtags=script.hashtags
        )
        summary = {
            "episode_id": ep_id,
            "episode_dir": str(ep_dir),
            "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "pipeline_version": str(unattended_cfg.get("pipeline_version", "v8_daily_new_only")),
            "upload_policy": "new_only",
            "long_title": script.title,
            "short_title": script.short_title,
            "primary_keyword": pk,
            "seo_category_id": str(seo_cfg.get("category_id", "27")),
            "seo_tags_count": len(script.seo_tags or []),
            "seo_playlist": (seo_cfg.get("playlists") or {}).get(script.category, ""),
            "seo_score": seo_audit.get("score", 0),
            "seo_grade": seo_audit.get("grade", ""),
            "long_mp4": str(long_mp4),
            "short_mp4": str(short_mp4),
            "thumbnail_png": str(thumb_png),
            "publish_pack_md": str(publish_md),
            "long_duration_sec": long_dur,
            "short_duration_sec": short_dur,
            "beats_count": len(script.beats),
            "cues_count": len(long_cues),
            "sources_count": len(sources),
            "live_screenshots_count": n_scr,
            "llm_model": getattr(self.scriptwriter, "last_used_model", "gemini-4-neon-high"),
            "tts_backend": tts_backend,
            "image_backend": img_backend,
            "compute_node": "colab_rtx_pro_6000_blackwell_96gb" if is_running_on_colab() else "b850_rtx_5070_ti_16gb",
        }
        (ep_dir / "run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        console.print(
            f"[green]✓ YouTube SEO Scorecard:[/green] {seo_audit.get('score')}/100 ({seo_audit.get('grade')}) "
            f"| pk='{pk}' | cat={summary['seo_category_id']} | tags={summary['seo_tags_count']}"
        )
        console.print(f"[bold green]🎉 V4 Studio Episode Complete![/bold green] -> {ep_dir}")
        return summary

    @staticmethod
    def _write_publish_pack(ep_dir: Path, script: EpisodeScript, long_cues: list[dict], sources: list[CrawledSource]) -> Path:
        beat_starts: dict[str, float] = {}
        for c in long_cues:
            bid = c["beat_id"]
            if bid not in beat_starts:
                beat_starts[bid] = c["start"]
        chap_starts: dict[int, tuple[str, float]] = {}
        for b in script.beats:
            if b.chapter_index not in chap_starts:
                chap_starts[b.chapter_index] = (clean_chapter_title(b.chapter_title), beat_starts.get(b.beat_id, 0.0))

        brand = load_channel_brand()
        seo_cfg = load_seo_defaults()
        pk = script.primary_keyword or infer_primary_keyword(
            script.title, summary=script.youtube_description_summary, hashtags=script.hashtags
        )
        sorted_chaps = sorted(chap_starts.items())
        enriched_names = enrich_chapter_titles(
            [ctitle for _, (ctitle, _) in sorted_chaps],
            primary_keyword=pk,
            summary=script.youtube_description_summary,
        )
        chap_lines = [
            f"{_fmt_yt_chap_ts(0.0 if idx == 1 else csec)} {enriched_names[pos]}"
            for pos, (idx, (_, csec)) in enumerate(sorted_chaps)
        ]

        tags = list(script.seo_tags or []) or build_seo_tags(
            title=script.title,
            primary_keyword=pk,
            secondary_keywords=script.secondary_keywords,
            hashtags=script.hashtags,
            category=script.category,
            summary=script.youtube_description_summary,
            brand=brand,
            use_youtube_suggest=bool(seo_cfg.get("enable_youtube_suggest", True)),
            max_tags=int(seo_cfg.get("target_tags_max", 24)),
        )
        long_desc = build_long_description(
            script=script,
            chapter_lines=chap_lines,
            sources=sources,
            brand=brand,
            seo_cfg=seo_cfg,
        )
        short_meta = build_short_metadata(
            script=script,
            long_url="",
            long_title=script.title,
            long_tags=tags,
            brand=brand,
        )
        category_id = str(seo_cfg.get("category_id", "27"))
        playlist_name = (seo_cfg.get("playlists") or {}).get(script.category, "")
        pinned_cmt = build_long_engagement_comment(script, brand=brand, primary_keyword=pk)

        md = [
            f"# {script.title}",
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
            pinned_cmt,
            "```",
            "",
            "## 📱 對應推流 Shorts 標題、資訊欄與關聯設定",
            f"- **Shorts 標題**：`{short_meta['short_title']}`",
            f"- **關聯影片 (Related Video)**：請於 YouTube Studio 將本支 Shorts 的「關聯影片」綁定長片《{script.title}》",
            "```text",
            short_meta["short_description"],
            "```",
            "",
        ]
        out_p = ep_dir / "youtube_publish_pack.md"
        out_p.write_text("\n".join(md), encoding="utf-8")
        return out_p


GarychenUnattendedPipeline = RickyHuangUnattendedPipeline
