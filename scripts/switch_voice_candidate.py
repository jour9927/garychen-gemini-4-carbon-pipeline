#!/usr/bin/env python3
"""
Switch active voice reference pack in `assets/voice_refs/` among extracted male YouTube candidates
(`jay`, `raymond`, `greyson`, `ethan`), or list all candidates & their authorization contacts.

Usage:
  ./.venv/bin/python scripts/switch_voice_candidate.py --list
  ./.venv/bin/python scripts/switch_voice_candidate.py --use jay
  ./.venv/bin/python scripts/switch_voice_candidate.py --use raymond
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CANDIDATES_DIR = PROJECT_ROOT / "assets/voice_candidates"
VOICE_REFS_DIR = PROJECT_ROOT / "assets/voice_refs"


def list_candidates() -> list[dict]:
    out = []
    for p in sorted(CANDIDATES_DIR.iterdir()):
        meta_f = p / "candidate_meta.json"
        if p.is_dir() and meta_f.exists():
            out.append(json.loads(meta_f.read_text(encoding="utf-8")))
    return out


def activate_candidate(cand_id: str) -> dict:
    src_dir = CANDIDATES_DIR / cand_id
    meta_f = src_dir / "candidate_meta.json"
    manifest_f = src_dir / "voice_manifest.json"
    if not src_dir.exists() or not manifest_f.exists():
        avail = [c["id"] for c in list_candidates()]
        raise SystemExit(f"Unknown candidate '{cand_id}'. Available: {avail}")

    VOICE_REFS_DIR.mkdir(parents=True, exist_ok=True)
    bak_dir = VOICE_REFS_DIR / "_backup_gary"
    bak_dir.mkdir(parents=True, exist_ok=True)

    # Backup any legacy gary_*.wav files once
    for old_wav in list(VOICE_REFS_DIR.glob("gary_*.wav")):
        shutil.move(str(old_wav), str(bak_dir / old_wav.name))
    if (VOICE_REFS_DIR / "voice_manifest.json").exists() and not (bak_dir / "voice_manifest.gary.json").exists():
        cur_txt = (VOICE_REFS_DIR / "voice_manifest.json").read_text(encoding="utf-8")
        if "gary_" in cur_txt:
            (bak_dir / "voice_manifest.gary.json").write_text(cur_txt, encoding="utf-8")

    manifest = json.loads(manifest_f.read_text(encoding="utf-8"))
    for item in manifest:
        shutil.copyfile(src_dir / item["name"], VOICE_REFS_DIR / item["name"])
    shutil.copyfile(manifest_f, VOICE_REFS_DIR / "voice_manifest.json")
    if (src_dir / "preview.mp3").exists():
        shutil.copyfile(src_dir / "preview.mp3", VOICE_REFS_DIR / "active_preview.mp3")

    for emb_fname in ("ricky_fused_spk_emb.json", "ricky_cosy3_fused_spk_emb.json"):
        fused_emb_src = src_dir / emb_fname
        fused_emb_dst = VOICE_REFS_DIR / emb_fname
        if fused_emb_src.exists():
            shutil.copyfile(fused_emb_src, fused_emb_dst)
        elif fused_emb_dst.exists():
            fused_emb_dst.unlink()

    meta = json.loads(meta_f.read_text(encoding="utf-8")) if meta_f.exists() else {"id": cand_id}
    (VOICE_REFS_DIR / "active_candidate.json").write_text(
        json.dumps(
            {
                "active_candidate_id": cand_id,
                "creator_name": meta.get("creator_name", ""),
                "handle": meta.get("handle", ""),
                "channel_url": meta.get("channel_url", ""),
                "contact_email": meta.get("contact_email", ""),
                "authorization_status": meta.get("authorization_status", "authorized" if cand_id in ("raymond", "jay", "raymond_jay_5050") else "pending_creator_permission"),
                "blend_sources": meta.get("blend_sources", []),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return meta


def main():
    ap = argparse.ArgumentParser(description="List or switch Ricky Huang male voice reference candidates")
    ap.add_argument("--list", action="store_true", help="List available male voice candidates & licensing contacts")
    ap.add_argument("--use", default=None, help="Candidate ID to activate in assets/voice_refs/ (e.g. jay, raymond, greyson, ethan)")
    args = ap.parse_args()

    if args.use:
        meta = activate_candidate(args.use)
        print(f"✓ Activated voice candidate '{args.use}': {meta.get('creator_name')} ({meta.get('handle')}) — Contact: {meta.get('contact_email')}")
        return

    cands = list_candidates()
    active_f = VOICE_REFS_DIR / "active_candidate.json"
    active_id = json.loads(active_f.read_text(encoding="utf-8")).get("active_candidate_id") if active_f.exists() else None
    for c in cands:
        mark = "* ACTIVE" if c["id"] == active_id else "        "
        print(f"{mark} [{c['id']}] {c['creator_name']} ({c['handle']}) | Email: {c['contact_email']} | {c['voice_profile']}")


if __name__ == "__main__":
    main()
