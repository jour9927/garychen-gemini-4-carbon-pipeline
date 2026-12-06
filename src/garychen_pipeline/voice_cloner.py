from __future__ import annotations

import base64
import json
import subprocess
import time
from pathlib import Path

import httpx
import numpy as np
import soundfile as sf

import re
from .config import ASSETS_DIR, RemoteNodeEndpoint, load_cluster_endpoints
from .sfx import synthesize_ambient_bed, synthesize_sfx
from .tts_normalizer import (
    count_spoken_syllable_units,
    infer_expressive_voice_style,
    join_spoken_clauses_naturally,
    reconstruct_expressive_spoken_text,
    split_expressive_sentences,
    to_cosyvoice3_tts_text,
    to_spoken_tts_text,
)


class RickyHuangVoiceCloner:
    """
    V4 Studio Taiwanese Mandarin Voice Cloner & Foley Mixer (Ricky Huang @rickyhuang):
      - Prioritizes `Fun-CosyVoice3-0.5B-2512` (`cosyvoice3_tts` capability) with 50/50 fused speaker voiceprint
        for authentic Taiwanese Mandarin accent, warm studio male timbre, and vivid emotional prosody.
      - Supports 7 expressive real-human studio styles (`hook`, `question`, `warning`, `excited`, `explainer`, `warm`, `stocks`).
      - Calibrated to original reference channel (@garychenai 63-video ground truth: ~5.42 CJK/s | ~5.95 spoken-units/s
        wall-clock, ~6.37 active in-cue, ~76% voiced speech, ~0.20s median inter-cue breath & ~0.52s chapter pause).
      - Mixes continuous warm studio room air + sidechain-ducked subtle ambient pulse bed + sparse, motivated
        Foley (`typing`, `click`, `whoosh`, `stamp`, damped `thock`) with 2-pass linear EBU R128 mastering.
    """

    PACE_PROFILE_VERSION = "cosy3_native_v3"
    REF_LONG_TARGET_UNITS_PER_SEC = 5.95
    REF_SHORT_TARGET_UNITS_PER_SEC = 6.45
    LONG_BASE_SPEED = 1.15
    SHORT_BASE_SPEED = 1.23
    LONG_SENTENCE_RATE_RANGE = (5.75, 6.95)
    SHORT_SENTENCE_RATE_RANGE = (6.30, 7.50)

    # Compensates residual ICL prompt cadence differences across the 7 styles while preserving emotional contrast
    STYLE_PACE_MULTIPLIER: dict[str, float] = {
        "hook": 1.05,
        "question": 1.01,
        "warning": 0.99,
        "excited": 1.03,
        "explainer": 1.01,
        "warm": 0.98,
        "stocks": 1.05,
    }

    def __init__(self):
        self.refs_dir = ASSETS_DIR / "voice_refs"
        self.manifest = json.loads((self.refs_dir / "voice_manifest.json").read_text(encoding="utf-8"))
        self.ref_by_style = {item["style"]: item for item in self.manifest}
        fused_emb_path = self.refs_dir / "ricky_fused_spk_emb.json"
        self.fused_spk_embedding: list[float] | None = None
        if fused_emb_path.exists():
            try:
                emb_doc = json.loads(fused_emb_path.read_text(encoding="utf-8"))
                if isinstance(emb_doc.get("embedding"), list) and emb_doc["embedding"]:
                    self.fused_spk_embedding = emb_doc["embedding"]
            except Exception:
                self.fused_spk_embedding = None

        cosy3_emb_path = self.refs_dir / "ricky_cosy3_fused_spk_emb.json"
        self.cosy3_fused_spk_embedding: list[float] | None = None
        if cosy3_emb_path.exists():
            try:
                c_doc = json.loads(cosy3_emb_path.read_text(encoding="utf-8"))
                if isinstance(c_doc.get("embedding"), list) and c_doc["embedding"]:
                    self.cosy3_fused_spk_embedding = c_doc["embedding"]
            except Exception:
                self.cosy3_fused_spk_embedding = None

    def _build_expressive_sentence_plan(self, item: dict, idx: int, is_short: bool) -> tuple[str, str, list[dict]]:
        disp_cl = item["clauses"]
        spok_cl = [to_spoken_tts_text(c) for c in disp_cl]
        full_spoken = reconstruct_expressive_spoken_text(
            spok_cl,
            disp_cl,
            spoken_paragraph=str(item.get("spoken_paragraph") or ""),
        )
        c_idx = int(item.get("chapter_index") or ((idx // 8) + 1))
        b_in_chap = idx % 8
        lt = str(item.get("layout_type") or "")
        raw_style = str(item.get("voice_style") or "explainer")
        # Auto-upgrade legacy episodes where 53/64 beats were hardcoded to 'explainer'
        beat_style = (
            raw_style
            if raw_style in ("question", "warning", "excited")
            else infer_expressive_voice_style(full_spoken, c_idx, b_in_chap, lt, fallback_style=raw_style)
        )
        if beat_style not in self.ref_by_style:
            beat_style = "explainer"

        style_mul = self.STYLE_PACE_MULTIPLIER.get(beat_style, 1.0)
        base_spd = (self.SHORT_BASE_SPEED if is_short else self.LONG_BASE_SPEED) * style_mul
        rate_range = list(self.SHORT_SENTENCE_RATE_RANGE if is_short else self.LONG_SENTENCE_RATE_RANGE)
        sents = split_expressive_sentences(
            full_spoken,
            max_chars=54 if is_short else 64,
            min_chars=12 if is_short else 16,
        )
        if not sents:
            sents = [full_spoken or "。"]

        sent_specs: list[dict] = []
        for s_i, stxt in enumerate(sents):
            is_last_s = s_i == len(sents) - 1
            # Keep one cohesive studio reference within a single beat (prevents mid-paragraph mic/register shift)
            # while sculpting expressive speed, dynamic gain, and breath pauses aligned to @garychenai!
            s_style = beat_style

            if stxt.endswith("？"):
                q_mul = 1.04 if s_style == "question" else 0.99
                spd = round(base_spd * q_mul, 3)
                gain_db = 1.35
                pause_after = 0.0 if is_last_s else (0.13 if is_short else 0.19)
            elif stxt.endswith("！"):
                spd = round(base_spd * (0.98 if s_style == "warning" else 1.02), 3)
                gain_db = 1.65
                pause_after = 0.0 if is_last_s else (0.11 if is_short else 0.17)
            elif s_i == 0 and len(sents) >= 3:
                spd = round(base_spd * 1.01, 3)
                gain_db = -0.55
                pause_after = 0.09 if is_short else 0.13
            elif s_style == "warm":
                spd = round(base_spd * 0.98, 3)
                gain_db = -0.35
                pause_after = 0.0 if is_last_s else (0.12 if is_short else 0.17)
            else:
                pace_mul = 1.02 if len(stxt) >= 28 else 0.99
                spd = round(base_spd * pace_mul, 3)
                gain_db = 0.0
                pause_after = 0.0 if is_last_s else (0.09 if is_short else 0.13)

            sent_rate_range = (
                [5.95, 7.15] if is_short else [5.35, 6.55]
            ) if s_style == "warm" else rate_range

            sent_specs.append(
                {
                    "text": stxt,
                    "cosy3_text": to_cosyvoice3_tts_text(stxt, apply_inpainting=True),
                    "style": s_style,
                    "speed": spd,
                    "gain_db": gain_db,
                    "pause_after": pause_after,
                    "spoken_units": count_spoken_syllable_units(stxt),
                    "target_rate_range": sent_rate_range,
                }
            )
        return beat_style, full_spoken, sent_specs

    def _ensure_refs_uploaded(self, ep: RemoteNodeEndpoint):
        headers = {"Authorization": f"Bearer {ep.token}"}
        with httpx.Client(timeout=30.0, trust_env=False) as client:
            for item in self.manifest:
                wav_path = self.refs_dir / item["name"]
                if not wav_path.exists():
                    continue
                b64 = base64.b64encode(wav_path.read_bytes()).decode("ascii")
                r = client.post(f"{ep.url}/upload_ref", headers=headers, json={"name": item["name"], "b64": b64})
                r.raise_for_status()

    def synthesize_beats(self, beat_items: list[dict], out_dir: Path, is_short: bool = False) -> tuple[list[dict], str]:
        out_dir.mkdir(parents=True, exist_ok=True)
        meta_cache_file = out_dir / "alignment_manifest.json"
        if meta_cache_file.exists():
            cached_list = json.loads(meta_cache_file.read_text(encoding="utf-8"))
            if (
                len(cached_list) == len(beat_items)
                and all(
                    x.get("pace_profile") == self.PACE_PROFILE_VERSION and Path(x["wav_path"]).exists()
                    for x in cached_list
                )
            ):
                dev_tag = cached_list[0].get("device", "cosyvoice3") if cached_list else "cosyvoice3"
                return cached_list, f"local_disk_cache({dev_tag})"

        healthy_eps: list[tuple[int, RemoteNodeEndpoint, list[str]]] = []
        for ep in load_cluster_endpoints():
            try:
                hr = httpx.get(f"{ep.url}/health", timeout=5.0, trust_env=False)
                if hr.status_code != 200:
                    continue
                hj = hr.json()
                gpu = hj.get("gpu") or {}
                caps = hj.get("capabilities") or []
                loaded = hj.get("loaded_models") or []
                has_cosy3 = "cosyvoice3_tts" in caps
                has_qwen3 = "qwen3_tts" in caps
                has_fast_cuda = bool(gpu.get("cuda_available") and (int(gpu.get("free_mb", 0)) >= 2000 or "cosyvoice3" in loaded or "qwen3_tts" in loaded))
                is_primary_node = (ep.priority <= 1)
                has_mps = bool(gpu.get("mps_available") or "mps" in ep.name)
                # Respect endpoint priority (Colab local/preferred or B850M primary) running Fun-CosyVoice3-0.5B-2512 first!
                if has_cosy3 and is_primary_node and has_fast_cuda:
                    rank = 0
                elif has_cosy3 and has_fast_cuda:
                    rank = 1
                elif has_qwen3 and is_primary_node and has_fast_cuda:
                    rank = 2
                elif has_qwen3 and has_fast_cuda:
                    rank = 3
                elif is_primary_node and has_cosy3:
                    rank = 4
                elif has_fast_cuda:
                    rank = 5
                elif (has_cosy3 or has_qwen3) and has_mps:
                    rank = 6
                else:
                    rank = 7
                healthy_eps.append((rank, ep, caps))
            except Exception:
                pass
        healthy_eps.sort(key=lambda t: t[0])

        ref_map = {
            st: {"ref_name": info["name"], "ref_text": info["ref_text"]}
            for st, info in self.ref_by_style.items()
        }
        default_ref = self.ref_by_style.get("explainer") or self.manifest[0]

        for _, ep, caps in healthy_eps:
            try:
                job_kind = (
                    "cosyvoice3_tts"
                    if "cosyvoice3_tts" in caps
                    else ("qwen3_tts" if "qwen3_tts" in caps else "tts_paragraphs")
                )
                print(f"[voice_cloner] Dispatching {len(beat_items)} expressive multi-style beats ({job_kind}) to {ep.name}", flush=True)
                self._ensure_refs_uploaded(ep)

                payload_all: list[dict] = []
                for idx, x in enumerate(beat_items):
                    disp_cl = x["clauses"]
                    spok_cl = [to_spoken_tts_text(c) for c in disp_cl]
                    beat_style, full_spoken, sent_specs = self._build_expressive_sentence_plan(x, idx, is_short)
                    payload_all.append(
                        {
                            "id": x["id"],
                            "clauses": disp_cl,
                            "spoken_clauses": spok_cl,
                            "text": full_spoken,
                            "voice_style": beat_style,
                            "speed": self.SHORT_BASE_SPEED if is_short else self.LONG_BASE_SPEED,
                            "sentences": sent_specs,
                        }
                    )

                results_map: dict[str, dict] = {}
                pending_payload: list[dict] = []
                for p_it in payload_all:
                    bid = p_it["id"]
                    b_wav = out_dir / f"{bid}.wav"
                    b_meta = out_dir / f"_{bid}.meta.json"
                    if b_wav.exists() and b_meta.exists():
                        try:
                            m_entry = json.loads(b_meta.read_text(encoding="utf-8"))
                            if (
                                m_entry.get("pace_profile") == self.PACE_PROFILE_VERSION
                                and Path(m_entry["wav_path"]).exists()
                            ):
                                results_map[bid] = m_entry
                                continue
                        except Exception:
                            pass
                    pending_payload.append(p_it)

                headers = {"Authorization": f"Bearer {ep.token}"}
                chunk_sz = 8
                with httpx.Client(timeout=60.0, trust_env=False) as client:
                    for c_start in range(0, len(pending_payload), chunk_sz):
                        group = pending_payload[c_start : c_start + chunk_sz]
                        req_json = {
                            "kind": job_kind,
                            "ref_name": default_ref["name"],
                            "ref_text": default_ref["ref_text"],
                            "ref_map": ref_map,
                            "speed": self.SHORT_BASE_SPEED if is_short else self.LONG_BASE_SPEED,
                            "items": group,
                        }
                        if job_kind == "cosyvoice3_tts" and self.cosy3_fused_spk_embedding is not None:
                            req_json["cosy3_spk_embedding"] = self.cosy3_fused_spk_embedding
                        elif job_kind != "cosyvoice3_tts" and self.fused_spk_embedding is not None:
                            req_json["spk_embedding"] = self.fused_spk_embedding
                        sub_r = None
                        for _att in range(4):
                            try:
                                sub_r = client.post(f"{ep.url}/job/submit", headers=headers, json=req_json)
                                sub_r.raise_for_status()
                                break
                            except Exception:
                                if _att == 3:
                                    raise
                                time.sleep(2.0)
                        jid = sub_r.json()["job_id"]
                        t_start = time.time()
                        poll_err = 0
                        while time.time() - t_start < 1500:
                            time.sleep(1.8)
                            try:
                                sr = client.get(f"{ep.url}/job/status/{jid}", headers=headers)
                                sr.raise_for_status()
                                st_data = sr.json()
                                poll_err = 0
                            except Exception:
                                poll_err += 1
                                if poll_err > 8:
                                    raise
                                time.sleep(2.0)
                                continue
                            if st_data.get("status") == "done":
                                dev_used = st_data.get("result", {}).get("device", "gpu")
                                for out_item in st_data["result"]["outputs"]:
                                    dl = None
                                    for _d_att in range(4):
                                        try:
                                            dl = client.get(f"{ep.url}/download/{out_item['rel_path']}", headers=headers)
                                            dl.raise_for_status()
                                            break
                                        except Exception:
                                            if _d_att == 3:
                                                raise
                                            time.sleep(1.5)
                                    local_wav = out_dir / f"{out_item['id']}.wav"
                                    local_wav.write_bytes(dl.content)
                                    dur = round(sf.info(str(local_wav)).duration, 3)
                                    aligned = out_item.get("aligned_clauses")
                                    orig_cl = next(g["clauses"] for g in group if g["id"] == out_item["id"])
                                    if not aligned or len(aligned) != len(orig_cl):
                                        aligned = self._proportional_fallback_align(orig_cl, dur)
                                    else:
                                        for ci, disp_s in enumerate(orig_cl):
                                            aligned[ci]["text"] = disp_s
                                    entry_obj = {
                                        "id": out_item["id"],
                                        "wav_path": str(local_wav),
                                        "duration": dur,
                                        "aligned_clauses": aligned,
                                        "device": dev_used,
                                        "pace_profile": self.PACE_PROFILE_VERSION,
                                    }
                                    results_map[out_item["id"]] = entry_obj
                                    (out_dir / f"_{out_item['id']}.meta.json").write_text(
                                        json.dumps(entry_obj, ensure_ascii=False, indent=2), encoding="utf-8"
                                    )
                                print(
                                    f"[voice_cloner] Completed {len(results_map)}/{len(payload_all)} beats via {ep.name}:{dev_used}",
                                    flush=True,
                                )
                                break
                            if st_data.get("status") == "error":
                                raise RuntimeError(f"Remote TTS error on {ep.name}: {st_data.get('error', '')[:320]}")
                        else:
                            raise TimeoutError(f"Timed out waiting for TTS job {jid}")

                ordered: list[dict] = []
                for it in beat_items:
                    r_entry = results_map[it["id"]]
                    r_entry["sfx_cue"] = it.get("sfx_cue", "thock")
                    ordered.append(r_entry)
                meta_cache_file.write_text(json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")
                return ordered, f"{ep.name}:{ordered[0].get('device', 'gpu')}"
            except Exception as exc:
                print(f"[voice_cloner] Node {ep.name} failed ({exc}), trying next...", flush=True)

        raise RuntimeError("No PyTorch TTS worker reachable.")

    @staticmethod
    def _proportional_fallback_align(clauses: list[str], total_dur: float) -> list[dict]:
        weights = [max(1, len(c)) for c in clauses]
        tot = sum(weights)
        cur = 0.0
        out = []
        for i, c in enumerate(clauses):
            d = total_dur * (weights[i] / tot)
            end = total_dur if i == len(clauses) - 1 else cur + d
            out.append({"text": c, "rel_start": round(cur, 3), "rel_end": round(end, 3)})
            cur = end
        return out

    @staticmethod
    def _apply_cosine_fade(audio: np.ndarray, sr: int, fade_ms: float = 18.0) -> np.ndarray:
        n = min(len(audio) // 4, int(sr * fade_ms / 1000.0))
        if n <= 4:
            return audio
        out = audio.copy()
        ramp = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, n, dtype=np.float32)))
        out[:n] *= ramp
        out[-n:] *= ramp[::-1]
        return out

    @classmethod
    def build_master_timeline(
        cls,
        beat_results: list[dict],
        out_wav: Path,
        inter_beat_pause: float = 0.22,
        chapter_pause: float = 0.52,
        category: str = "ai_agent",
    ) -> tuple[float, list[dict]]:
        sr = 44100
        voice_chunks: list[np.ndarray] = []
        sfx_events: list[tuple[int, str]] = []
        cues: list[dict] = []

        cursor = 0.12
        voice_chunks.append(np.zeros(int(cursor * sr), dtype=np.float32))

        for b_idx, br in enumerate(beat_results):
            sfx_kind = br.get("sfx_cue", "thock")
            aligned = br.get("aligned_clauses") or []
            if b_idx > 0:
                prev_cl = (beat_results[b_idx - 1].get("aligned_clauses") or [{}])[-1].get("text", "")
                first_cl = (aligned[0].get("text", "") if aligned else "")
                # Natural human breathing curve matching real @garychenai (~76% active speech, 0.20s median gap, 0.56s P90):
                #   - Chapter boundary: ~0.52s deep breath
                #   - Rhetorical question / sharp contrast ("但", "不過", "嗎", "老實講"): ~0.34s dramatic pause
                #   - Fast continuation ("而且", "甚至", "同時", "接著"): tight ~0.13s link
                #   - Standard beat transition: modulated 0.17s..0.27s
                if sfx_kind == "whoosh":
                    gap = max(chapter_pause, 0.48) if chapter_pause >= 0.30 else chapter_pause
                elif any(prev_cl.endswith(q) for q in ("嗎", "呢", "？", "?")) or first_cl.startswith(("但", "不過", "問題", "反過", "換個", "換句話說", "老實講", "第二層")):
                    gap = inter_beat_pause * 1.55
                elif first_cl.startswith(("而且", "甚至", "同時", "接著", "順便", "再把")):
                    gap = max(0.10, inter_beat_pause * 0.60)
                else:
                    wave_mod = 1.0 + 0.24 * np.sin(b_idx * 1.9 + 0.4)
                    gap = inter_beat_pause * float(wave_mod)
                voice_chunks.append(np.zeros(int(gap * sr), dtype=np.float32))
                cursor += gap

            beat_start = cursor
            audio, file_sr = sf.read(br["wav_path"], dtype="float32")
            if audio.ndim > 1:
                audio = audio.mean(axis=1)
            if file_sr != sr:
                n_len = int(round(len(audio) * sr / file_sr))
                audio = np.interp(np.linspace(0, len(audio) - 1, n_len), np.arange(len(audio)), audio).astype(np.float32)

            audio = cls._apply_cosine_fade(audio, sr, fade_ms=18.0)
            dur = len(audio) / sr

            # Sparse, motivated Foley ONLY (zero sub-clause beep spam!)
            if sfx_kind == "whoosh":
                sfx_events.append((max(0, int((beat_start - 0.06) * sr)), "whoosh"))
            elif sfx_kind in ("typing", "terminal"):
                sfx_events.append((int((beat_start + 0.10) * sr), "typing"))
            elif sfx_kind == "click":
                sfx_events.append((int((beat_start + min(dur * 0.42, 0.92)) * sr), "click"))
            elif sfx_kind == "stamp":
                stamp_t = beat_start + (float(aligned[1]["rel_start"]) if len(aligned) > 1 else 0.35)
                sfx_events.append((int(stamp_t * sr), "stamp"))
            elif sfx_kind in ("thock", "pop") and b_idx % 2 == 0:
                sfx_events.append((max(0, int((beat_start - 0.01) * sr)), "thock"))

            for s_idx, cl in enumerate(aligned):
                c_start = beat_start + float(cl["rel_start"])
                c_end = beat_start + min(dur, float(cl["rel_end"]))
                cues.append(
                    {
                        "beat_id": br["id"],
                        "step_idx": s_idx,
                        "start": round(c_start, 3),
                        "end": round(c_end, 3),
                        "text": cl["text"],
                    }
                )

            voice_chunks.append(audio)
            cursor += dur

        voice_chunks.append(np.zeros(int(0.35 * sr), dtype=np.float32))
        voice_track = np.concatenate(voice_chunks)

        ambient_bed = synthesize_ambient_bed(len(voice_track), sr=sr, voice_track=voice_track, category=category)
        sfx_bed = np.zeros_like(voice_track)
        for sample_pos, skind in sfx_events:
            clip = synthesize_sfx(skind, sr=sr) * 0.78
            if len(clip) == 0 or sample_pos >= len(sfx_bed):
                continue
            end_pos = min(len(sfx_bed), sample_pos + len(clip))
            sfx_bed[sample_pos:end_pos] += clip[: end_pos - sample_pos]

        mixed = np.clip(voice_track + ambient_bed + sfx_bed, -0.98, 0.98)
        tmp_wav = out_wav.with_suffix(".raw.wav")
        sf.write(str(tmp_wav), mixed, sr, subtype="PCM_16")

        # Studio Shure-SM7B warm baritone EQ + TWO-PASS LINEAR EBU R128 (-20.5 LUFS, LRA=11.0)
        # Preserves 100% of natural sentence-to-sentence emotional dynamics instead of crushing LRA to 2.8 LU!
        eq_chain = (
            "highpass=f=72,"
            "equalizer=f=168:t=q:w=1.1:g=1.4,"
            "equalizer=f=3400:t=q:w=1.4:g=0.9"
        )
        pass1 = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-i", str(tmp_wav),
                "-af", f"{eq_chain},loudnorm=I=-20.5:TP=-1.5:LRA=11.0:print_format=json",
                "-f", "null", "-",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
        )
        m_json = re.search(r"\{\s*\"input_i\"[\s\S]*?\}", pass1.stderr or "")
        if m_json:
            ln_stats = json.loads(m_json.group(0))
            af_chain = (
                f"{eq_chain},"
                f"loudnorm=I=-20.5:TP=-1.5:LRA=11.0:linear=true:"
                f"measured_I={ln_stats['input_i']}:"
                f"measured_LRA={ln_stats['input_lra']}:"
                f"measured_TP={ln_stats['input_tp']}:"
                f"measured_thresh={ln_stats['input_thresh']}:"
                f"offset={ln_stats['target_offset']}"
            )
        else:
            af_chain = f"{eq_chain},loudnorm=I=-20.5:TP=-1.5:LRA=11.0"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(tmp_wav), "-af", af_chain, "-ar", "44100", "-ac", "2", str(out_wav)],
            stdin=subprocess.DEVNULL,
            check=True,
        )
        tmp_wav.unlink(missing_ok=True)
        total_dur = round(sf.info(str(out_wav)).duration, 3)
        return total_dur, cues


GarychenVoiceCloner = RickyHuangVoiceCloner
