#!/usr/bin/env python3
"""
Ricky Huang Gemini 4 Carbon V7 — Studio-Grade Heavy GPU Worker (RTX PRO 6000 / RTX 5070 Ti / Apple M3 Pro MPS).

V7 Upgrades:
  1. `cosyvoice3_tts`: Priority-1 `FunAudioLLM/Fun-CosyVoice3-0.5B-2512` voice cloning with 50/50 fused speaker voiceprint,
     native CMU ARPAbet / Pinyin pronunciation inpainting, CJK-blank stripping (`replace_cjk_blanks`), un-interpolated
     DiT Mel synthesis (`speed=1.0`), and single-stage rate-aligned postprocessing (zero legacy F5-TTS rule conflicts!).
  2. `qwen3_tts`: Secondary fallback `Qwen/Qwen3-TTS-12Hz-1.7B-Base` voice cloning.
  3. `llm_chat`: Loads `Qwen/Qwen2.5-32B-Instruct` (or 14B/7B) on CUDA when VRAM permits.
  4. `image_batch`: `RealVisXL_V5.0_Lightning` / `SDXL Base 1.0` seamless dark-matte editorial scenes.
"""
from __future__ import annotations

import argparse
import base64
import gc
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

WORK_DIR = Path(os.environ.get("GC_WORK_DIR", "/content/garychen_g4c")).resolve()
REFS_DIR = WORK_DIR / "refs"
JOBS_DIR = WORK_DIR / "jobs"
CACHE_DIR = WORK_DIR / "hf_cache"
AUTH_TOKEN = os.environ.get("GC_WORKER_TOKEN", "gc_rtx6000_carbon_2026")
PORT = int(os.environ.get("GC_WORKER_PORT", "19743"))

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
os.environ.setdefault("HF_HOME", str(CACHE_DIR))
os.environ.setdefault("TORCH_HOME", str(WORK_DIR / "torch_cache"))

JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()
MODEL_LOCK = threading.Lock()
MODELS: dict[str, object] = {}
VOICE_PROMPTS: dict[str, object] = {}


def gpu_stats() -> dict:
    info = {"cuda_available": False, "mps_available": False, "gpu_name": "cpu", "total_mb": 0, "free_mb": 0, "cpus": os.cpu_count() or 4}
    try:
        import torch
        if torch.cuda.is_available():
            free_b, tot_b = torch.cuda.mem_get_info(0)
            info.update(
                cuda_available=True,
                gpu_name=torch.cuda.get_device_name(0),
                total_mb=int(tot_b // (1024 * 1024)),
                free_mb=int(free_b // (1024 * 1024)),
            )
        elif hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
            info.update(mps_available=True, gpu_name="apple_metal_mps", total_mb=36864, free_mb=18432)
    except Exception:
        pass
    return info


def _resolve_cosyvoice3_paths() -> tuple[str | None, str | None]:
    repo_cands = [
        os.environ.get("GC_COSYVOICE_REPO", ""),
        str(WORK_DIR / "CosyVoice"),
        str(Path.home() / ".garychen6/voice/src/CosyVoice"),
        str(Path.home() / "cosyvoice/CosyVoice"),
    ]
    model_cands = [
        os.environ.get("GC_COSYVOICE3_MODEL", ""),
        str(WORK_DIR / "Fun-CosyVoice3-0.5B-2512"),
        str(Path.home() / ".garychen6/voice/models/cosyvoice3/Fun-CosyVoice3-0.5B-2512"),
        str(Path.home() / "cosyvoice/pretrained_models/Fun-CosyVoice3-0.5B-2512"),
    ]
    repo = next((p for p in repo_cands if p and (Path(p) / "cosyvoice/cli/cosyvoice.py").exists()), None)
    mdl = next((p for p in model_cands if p and (Path(p) / "cosyvoice3.yaml").exists()), None)
    return repo, mdl


def has_cosyvoice3() -> bool:
    repo, mdl = _resolve_cosyvoice3_paths()
    return bool(repo and mdl)


def preload_cuda_libs():
    import ctypes
    import glob
    import importlib

    libs = []
    for sub in ("cuda_runtime", "cuda_nvrtc", "nvjitlink", "cublas", "cudnn"):
        try:
            mod = importlib.import_module(f"nvidia.{sub}")
        except Exception:
            continue
        for base in getattr(mod, "__path__", []):
            libs += sorted(glob.glob(os.path.join(base, "lib", "lib*.so*")))
    pending = libs
    for _ in range(3):
        failed = []
        for lib in pending:
            try:
                ctypes.CDLL(lib, mode=ctypes.RTLD_GLOBAL)
            except OSError:
                failed.append(lib)
        if not failed or len(failed) == len(pending):
            break
        pending = failed


def has_qwen3_tts_pkg() -> bool:
    try:
        import qwen_tts  # noqa: F401
        return True
    except Exception:
        return False


def pick_device(min_cuda_mb: int) -> str:
    import torch
    st = gpu_stats()
    if st["cuda_available"] and st["free_mb"] >= min_cuda_mb:
        return "cuda"
    if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
        return "mps"
    torch.set_num_threads(min(32, max(4, (os.cpu_count() or 8) - 4)))
    return "cpu"


def free_model_if_tight(needed_mb: int, drop_keys: tuple[str, ...]):
    import torch
    if hasattr(torch.backends, "mps") and torch.backends.mps.is_available() and not torch.cuda.is_available():
        with MODEL_LOCK:
            dropped = [MODELS.pop(k, None) for k in drop_keys]
            if "qwen3_tts" in drop_keys:
                VOICE_PROMPTS.clear()
        if any(x is not None for x in dropped):
            gc.collect()
            if hasattr(torch, "mps") and hasattr(torch.mps, "empty_cache"):
                torch.mps.empty_cache()
        return
    if not torch.cuda.is_available():
        return
    st = gpu_stats()
    if st["free_mb"] >= needed_mb:
        return
    with MODEL_LOCK:
        for k in drop_keys:
            MODELS.pop(k, None)
        if "qwen3_tts" in drop_keys:
            VOICE_PROMPTS.clear()
    gc.collect()
    torch.cuda.empty_cache()


COSY3_INPAINT_RULES: list[tuple[str, str]] = [
    (r"(?<![A-Za-z0-9])Claude(?:點|点)MD(?![A-Za-z0-9])", "[K][L][AO1][D]点[EH1][M] [D][IY1]"),
    (r"(?<![A-Za-z0-9])Agents(?:點|点)MD(?![A-Za-z0-9])", "Agents点[EH1][M] [D][IY1]"),
    (r"(?<![A-Za-z0-9])Skill(?:點|点)MD(?![A-Za-z0-9])", "Skill点[EH1][M] [D][IY1]"),
    (r"(?<![A-Za-z0-9])Readme(?:點|点)MD(?![A-Za-z0-9])", "Readme点[EH1][M] [D][IY1]"),
    (r"(?:點|点)MD(?![A-Za-z0-9])", "点[EH1][M] [D][IY1]"),
    (r"(?<![A-Za-z0-9])NPX(?![A-Za-z0-9])", "[EH1][N]-[P][IY1]-[EH1][K][S]"),
    (r"(?<![A-Za-z0-9])NPM(?![A-Za-z0-9])", "[EH1][N]-[P][IY1]-[EH1][M]"),
    (r"(?<![A-Za-z0-9])ref\s+ID(?![A-Za-z0-9])", "ref [AY1][D][IY1]"),
    (r"(?<![A-Za-z0-9])no\s+VNC(?![A-Za-z0-9])", "no [V][IY1]-[EH1][N]-[S][IY1]"),
    (r"(?<![A-Za-z0-9])CI\s+CD(?![A-Za-z0-9])", "[S][IY1]-[AY1] [S][IY1]-[D][IY1]"),
    (r"無障礙", "[w][ú]障碍"),
    (r"无障碍", "[w][ú]障碍"),
    (r"隱私", "[y][ǐn][s][ī]"),
    (r"隐私", "[y][ǐn][s][ī]"),
    (r"乾淨", "[g][ān][j][ìng]"),
    (r"干净", "[g][ān][j][ìng]"),
]


def replace_cjk_blanks(text: str) -> str:
    """Strips ASCII spaces adjacent to CJK/fullwidth characters so Qwen2 BPE never emits broken UTF-8 byte tokens."""
    s = re.sub(r"[ \t]+", " ", str(text or "")).strip()
    if not s:
        return ""
    out: list[str] = []
    n = len(s)
    for i, c in enumerate(s):
        if c == " ":
            if 0 < i < n - 1 and s[i - 1].isascii() and s[i + 1].isascii() and s[i - 1] != " " and s[i + 1] != " ":
                out.append(" ")
        else:
            out.append(c)
    return "".join(out)


def clean_tw_tts_text(text: str) -> str:
    """Preserves authentic Taiwanese Mandarin vocabulary & sentence-final punctuation while stripping CJK blanks and internal stops."""
    text = replace_cjk_blanks(text)
    if not text:
        return "。"
    end_p = text[-1] if text[-1] in "。！？!?.," else "。"
    core = text[:-1] if text[-1] in "。！？!?.," else text
    core = re.sub(r"[。！？!?]+", "，", core).strip("， ")
    return f"{core}{end_p}" if core else "。"


def to_simplified_glyphs(text: str) -> str:
    s = (
        str(text or "")
        .replace("隻能", "只能")
        .replace("隻要", "只要")
        .replace("隻是", "只是")
        .replace("隻有", "只有")
        .replace("裡麵", "裡面")
        .replace("後麵", "後面")
        .replace("畫麵", "畫面")
        .replace("頁麵", "頁面")
        .replace("不準碰", "不准碰")
        .replace("接著", "接着")
        .replace("跟著", "跟着")
        .replace("照著", "照着")
        .replace("盯著", "盯着")
        .replace("帶著", "带着")
        .replace("拿著", "拿着")
        .replace("看著", "看着")
        .replace("試著", "试着")
    )
    try:
        from opencc import OpenCC
        cc = MODELS.get("opencc_t2s")
        if cc is None:
            cc = OpenCC("t2s")
            MODELS["opencc_t2s"] = cc
        s = cc.convert(s)
    except Exception:
        pass
    return replace_cjk_blanks(s)


def prepare_cosyvoice3_text(text: str, apply_inpainting: bool = True) -> str:
    """Applies CosyVoice 3 CMU/Pinyin inpainting BEFORE safe glyph normalization and strips all CJK-adjacent spaces."""
    s = str(text or "").strip()
    if apply_inpainting:
        for pat, repl in COSY3_INPAINT_RULES:
            s = re.sub(pat, repl, s, flags=re.IGNORECASE if "[A-Za-z" in pat else 0)
    return clean_tw_tts_text(to_simplified_glyphs(s))


def patch_torchaudio_soundfile():
    import math
    import sys
    import types
    import numpy as np
    import soundfile as sf
    import torch
    import torch.nn as nn

    def _sf_load(uri, frame_offset=0, num_frames=-1, normalize=True, channels_first=True, format=None, buffer_size=4096, backend=None):
        data, sr = sf.read(str(uri), start=frame_offset, frames=num_frames if num_frames > 0 else -1, dtype="float32", always_2d=True)
        t = torch.from_numpy(np.ascontiguousarray(data.T if channels_first else data))
        return t, int(sr)

    def _sf_save(uri, src, sample_rate, channels_first=True, format=None, encoding=None, bits_per_sample=None, buffer_size=4096, backend=None, compression=None):
        arr = src.detach().cpu().numpy()
        if arr.ndim == 2 and channels_first:
            arr = arr.T
        sf.write(str(uri), arr, int(sample_rate))

    try:
        import torchaudio
        torchaudio.load = _sf_load
        torchaudio.save = _sf_save
        return
    except ImportError:
        pass

    # Pure-PyTorch shim when binary torchaudio wheel does not exist for bleeding-edge CUDA/Python builds (e.g. torch 2.15+cu132 on cp313)
    from scipy.signal import resample_poly
    import librosa

    class _Resample(nn.Module):
        def __init__(self, orig_freq: int = 16000, new_freq: int = 16000, **kwargs):
            super().__init__()
            self.orig_freq = int(orig_freq)
            self.new_freq = int(new_freq)

        def forward(self, waveform: torch.Tensor) -> torch.Tensor:
            if self.orig_freq == self.new_freq:
                return waveform
            g = math.gcd(self.orig_freq, self.new_freq)
            up, down = self.new_freq // g, self.orig_freq // g
            arr = waveform.detach().cpu().numpy()
            out = resample_poly(arr, up, down, axis=-1).astype(np.float32)
            return torch.from_numpy(np.ascontiguousarray(out)).to(device=waveform.device, dtype=waveform.dtype)

    class _Spectrogram(nn.Module):
        def __init__(self, n_fft: int = 400, win_length=None, hop_length=None, pad: int = 0, window_fn=torch.hann_window, power: float = 2.0, normalized: bool = False, center: bool = True, pad_mode: str = "reflect", onesided: bool = True, **kwargs):
            super().__init__()
            self.n_fft = int(n_fft)
            self.win_length = int(win_length or n_fft)
            self.hop_length = int(hop_length or (self.win_length // 4))
            self.power = power
            self.normalized = normalized
            self.center = center
            self.pad_mode = pad_mode
            self.onesided = onesided
            self.register_buffer("window", window_fn(self.win_length), persistent=False)

        def forward(self, waveform: torch.Tensor) -> torch.Tensor:
            shape = waveform.shape
            flat = waveform.reshape(-1, shape[-1])
            spec = torch.stft(flat, n_fft=self.n_fft, hop_length=self.hop_length, win_length=self.win_length, window=self.window.to(flat.device), center=self.center, pad_mode=self.pad_mode, normalized=self.normalized, onesided=self.onesided, return_complex=True)
            out = spec.abs() if self.power == 1.0 else (spec.abs().pow(self.power) if self.power is not None else spec)
            return out.reshape(*shape[:-1], out.shape[-2], out.shape[-1])

    class _MelSpectrogram(nn.Module):
        def __init__(self, sample_rate: int = 16000, n_fft: int = 400, win_length=None, hop_length=None, f_min: float = 0.0, f_max=None, pad: int = 0, n_mels: int = 128, window_fn=torch.hann_window, power: float = 2.0, normalized: bool = False, center: bool = True, pad_mode: str = "reflect", norm=None, mel_scale: str = "htk", **kwargs):
            super().__init__()
            self.spec = _Spectrogram(n_fft=n_fft, win_length=win_length, hop_length=hop_length, pad=pad, window_fn=window_fn, power=power, normalized=normalized, center=center, pad_mode=pad_mode)
            fb = librosa.filters.mel(sr=sample_rate, n_fft=n_fft, n_mels=n_mels, fmin=f_min, fmax=f_max, norm=norm, htk=(mel_scale == "htk")).astype(np.float32)
            self.register_buffer("fb", torch.from_numpy(fb), persistent=False)

        def forward(self, waveform: torch.Tensor) -> torch.Tensor:
            sp = self.spec(waveform)
            return torch.matmul(self.fb.to(sp.device, sp.dtype), sp)

    def _kaldi_fbank(waveform: torch.Tensor, num_mel_bins: int = 80, frame_length: float = 25.0, frame_shift: float = 10.0, dither: float = 0.0, sample_frequency: float = 16000.0, **kwargs) -> torch.Tensor:
        sr = int(sample_frequency)
        win_len = int(sr * frame_length * 0.001)
        hop_len = int(sr * frame_shift * 0.001)
        n_fft = 1 << (win_len - 1).bit_length()
        wav = waveform[0] if waveform.ndim > 1 else waveform
        wav = wav.float()
        if wav.numel() < win_len:
            wav = torch.nn.functional.pad(wav, (0, win_len - wav.numel()))
        frames = wav.unfold(0, win_len, hop_len)
        frames = frames - frames.mean(dim=-1, keepdim=True)
        pre = torch.cat([frames[:, :1] * 0.03, frames[:, 1:] - 0.97 * frames[:, :-1]], dim=-1)
        povey = torch.hann_window(win_len, periodic=False, device=wav.device).pow(0.85)
        spec_p = torch.fft.rfft(pre * povey, n=n_fft, dim=-1).abs().pow(2.0)
        fb = librosa.filters.mel(sr=sr, n_fft=n_fft, n_mels=num_mel_bins, fmin=20.0, fmax=sr / 2.0, htk=True, norm=None).astype(np.float32)
        mel = torch.matmul(spec_p, torch.from_numpy(fb.T).to(wav.device))
        return mel.clamp(min=1.1920929e-7).log()

    import importlib.machinery
    ta_mod = types.ModuleType("torchaudio")
    ta_mod.__spec__ = importlib.machinery.ModuleSpec("torchaudio", loader=None, is_package=True)
    ta_mod.__path__ = []
    ta_mod.__version__ = torch.__version__
    ta_mod.load = _sf_load
    ta_mod.save = _sf_save
    tf_mod = types.ModuleType("torchaudio.transforms")
    tf_mod.__spec__ = importlib.machinery.ModuleSpec("torchaudio.transforms", loader=None)
    tf_mod.Resample = _Resample
    tf_mod.Spectrogram = _Spectrogram
    tf_mod.MelSpectrogram = _MelSpectrogram
    comp_mod = types.ModuleType("torchaudio.compliance")
    comp_mod.__spec__ = importlib.machinery.ModuleSpec("torchaudio.compliance", loader=None, is_package=True)
    comp_mod.__path__ = []
    kaldi_mod = types.ModuleType("torchaudio.compliance.kaldi")
    kaldi_mod.__spec__ = importlib.machinery.ModuleSpec("torchaudio.compliance.kaldi", loader=None)
    kaldi_mod.fbank = _kaldi_fbank
    comp_mod.kaldi = kaldi_mod
    ta_mod.transforms = tf_mod
    ta_mod.compliance = comp_mod
    sys.modules["torchaudio"] = ta_mod
    sys.modules["torchaudio.transforms"] = tf_mod
    sys.modules["torchaudio.compliance"] = comp_mod
    sys.modules["torchaudio.compliance.kaldi"] = kaldi_mod


def _resolve_qwen3_tts_source() -> str:
    local_dir = WORK_DIR / "qwen3_tts_1b7"
    if (local_dir / "model.safetensors").exists():
        return str(local_dir)
    hf_snaps = sorted((Path.home() / ".cache/huggingface/hub/models--Qwen--Qwen3-TTS-12Hz-1.7B-Base/snapshots").glob("*"))
    for sn in reversed(hf_snaps):
        if (sn / "model.safetensors").exists():
            return str(sn)
    return "Qwen/Qwen3-TTS-12Hz-1.7B-Base"


COSY3_STYLE_INSTRUCT_MAP = {
    "hook": "You are a helpful assistant. 请用充满期待感、热情有精神且富有感染力的口吻开场。<|endofprompt|>",
    "question": "You are a helpful assistant. 请用好奇反问、尾音自然上扬、像跟朋友面对面提问互动的语气说话。<|endofprompt|>",
    "warning": "You are a helpful assistant. 请用严肃提醒、加重重音、强调关键避坑重点的口吻说话。<|endofprompt|>",
    "excited": "You are a helpful assistant. 请用惊喜兴奋、节奏轻快有活力的口吻分享实战亮点。<|endofprompt|>",
    "explainer": "You are a helpful assistant. 请用自然亲切、抑扬顿挫分明、像跟朋友聊天拆解原理的口吻说话。<|endofprompt|>",
    "warm": "You are a helpful assistant. 请用温暖诚恳、放慢节奏、像朋友谈心叮咛收尾的语气说话。<|endofprompt|>",
    "stocks": "You are a helpful assistant. 请用专业笃定、逻辑清晰且重点突出的口吻分析数据。<|endofprompt|>",
    "_default": "You are a helpful assistant. 请用自然亲切、富有情绪起伏的口吻说话。<|endofprompt|>",
}


def get_cosyvoice3():
    with MODEL_LOCK:
        cached = MODELS.get("cosyvoice3")
        if cached is not None:
            return cached
        import sys
        import torch

        repo, mdl_dir = _resolve_cosyvoice3_paths()
        if not repo or not mdl_dir:
            raise RuntimeError("Fun-CosyVoice3-0.5B-2512 repo/model not found on worker.")
        if torch.cuda.is_available():
            preload_cuda_libs()
        os.environ["MPLBACKEND"] = "Agg"

        missing_aux = []
        for mod_name, pkg_name in (
            ("librosa", "librosa"),
            ("einops", "einops"),
            ("rich", "rich"),
            ("gdown", "gdown"),
            ("unidecode", "Unidecode"),
            ("matplotlib", "matplotlib"),
            ("pyarrow", "pyarrow"),
            ("scipy", "scipy"),
        ):
            try:
                __import__(mod_name)
            except ImportError:
                missing_aux.append(pkg_name)
        if missing_aux:
            import importlib
            uv_cands = [
                shutil.which("uv"),
                str(Path.home() / ".local/bin/uv"),
                "/root/.local/bin/uv",
            ]
            uv_exe = next((u for u in uv_cands if u and os.access(u, os.X_OK)), None)
            try:
                if uv_exe:
                    subprocess.run([uv_exe, "pip", "install", "--python", sys.executable, *missing_aux], check=True)
                else:
                    subprocess.run([sys.executable, "-m", "pip", "install", "-q", *missing_aux], check=True)
                importlib.invalidate_caches()
            except Exception:
                pass

        patch_torchaudio_soundfile()
        for p in (os.path.join(repo, "third_party", "Matcha-TTS"), repo):
            if p not in sys.path:
                sys.path.insert(0, p)
        # Prevent wetext from attempting 185-file ModelScope downloads or Mainland erhua rewrites!
        sys.modules.setdefault("wetext", None)
        sys.modules.setdefault("ttsfrd", None)
        try:
            import pyworld  # noqa: F401
        except ImportError:
            import importlib.machinery
            import types
            pw_mod = types.ModuleType("pyworld")
            pw_mod.__spec__ = importlib.machinery.ModuleSpec("pyworld", loader=None)
            sys.modules.setdefault("pyworld", pw_mod)

        from cosyvoice.cli.cosyvoice import CosyVoice3
        from cosyvoice.utils.common import set_all_random_seed

        dev = "cuda" if torch.cuda.is_available() else "cpu"
        if dev == "cpu":
            torch.set_num_threads(min(16, max(4, (os.cpu_count() or 8) - 2)))
        cosy = CosyVoice3(model_dir=mdl_dir, load_trt=False, load_vllm=False, fp16=False)
        MODELS["cosyvoice3"] = (dev, cosy, set_all_random_seed)
        VOICE_PROMPTS.clear()
        return MODELS["cosyvoice3"]


def _count_spoken_units(text: str) -> float:
    s = re.sub(r"\[[A-Za-z0-9à-üÀ-Ü]+\]", "a", str(text or ""))
    cjk = len(re.findall(r"[\u4e00-\u9fff]", s))
    eng_words = re.findall(r"[A-Za-z0-9]+", s)
    eng_syl = sum(
        float(len(w)) if (w.isupper() and len(w) <= 4) else max(1.0, round(len(w) / 3.0, 1))
        for w in eng_words
    )
    return round(cjk + eng_syl, 2)


def _prepare_paced_ref_wav(ref_wav: Path, ref_text: str, target_prompt_rate: float = 5.55) -> Path:
    """
    Produces a cadence-conditioned ICL reference wav (cached in REFS_DIR) matching @garychenai's
    ~5.55 spoken-units/s prompt cadence by compacting dead silences (>160ms -> ~100ms) and applying
    a gentle bounded tempo nudge (<= 1.18x), while leaving raw speaker voiceprint embeddings untouched.
    """
    import numpy as np
    import soundfile as sf

    paced_path = REFS_DIR / f"_paced_v2_{ref_wav.stat().st_mtime_ns}_{ref_wav.name}"
    if paced_path.exists() and paced_path.stat().st_size > 1024:
        return paced_path

    arr, sr = sf.read(str(ref_wav), dtype="float32")
    if arr.ndim > 1:
        arr = arr.mean(axis=1)
    thresh = 10 ** (-44.0 / 20.0)
    idx = np.where(np.abs(arr) > thresh)[0]
    if len(idx) > 10:
        s = max(0, int(idx[0]) - int(0.030 * sr))
        e = min(len(arr), int(idx[-1]) + int(0.050 * sr))
        arr = arr[s:e]

    win_sil = max(1, int(0.02 * sr))
    n_sil = len(arr) // win_sil
    if n_sil > 12:
        f_sil = arr[: n_sil * win_sil].reshape(n_sil, win_sil)
        rms_sil = np.sqrt(np.mean(f_sil * f_sil, axis=1) + 1e-12)
        quiet = rms_sil < (10 ** (-40.0 / 20.0))
        max_keep_frames = 5  # ~100ms crisp natural breath
        keep_chunks = []
        run_start = 0
        in_q = bool(quiet[0])
        for fi in range(1, n_sil + 1):
            cur_q = bool(quiet[fi]) if fi < n_sil else (not in_q)
            if cur_q != in_q or fi == n_sil:
                seg_samples = arr[run_start * win_sil : (len(arr) if fi == n_sil else fi * win_sil)]
                if in_q and (fi - run_start) > 8:  # > 160ms internal dead gap
                    keep_n = max_keep_frames * win_sil
                    half = keep_n // 2
                    fade = np.linspace(1.0, 0.0, half, dtype=np.float32)
                    compacted = np.concatenate([seg_samples[:half] * fade, seg_samples[-half:] * fade[::-1]])
                    keep_chunks.append(compacted)
                else:
                    keep_chunks.append(seg_samples)
                run_start = fi
                in_q = cur_q
        if len(keep_chunks) > 1:
            arr = np.concatenate(keep_chunks)

    units = _count_spoken_units(ref_text)
    cur_dur = max(0.4, len(arr) / float(sr))
    cur_rate = units / cur_dur
    ref_tempo = 1.0
    if units >= 8.0 and cur_rate < (target_prompt_rate - 0.10):
        ref_tempo = min(1.18, max(1.0, target_prompt_rate / cur_rate))

    tmp_in = REFS_DIR / f"_tmp_in_{uuid.uuid4().hex[:8]}_{ref_wav.name}"
    tmp_out = REFS_DIR / f"_tmp_out_{uuid.uuid4().hex[:8]}_{ref_wav.name}"
    sf.write(str(tmp_in), arr, int(sr), subtype="PCM_16")
    if ref_tempo >= 1.015:
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(tmp_in),
                "-af", f"atempo={ref_tempo:.3f}", "-ar", str(int(sr)), "-ac", "1", str(tmp_out),
            ],
            stdin=subprocess.DEVNULL,
            check=True,
            capture_output=True,
        )
        tmp_in.unlink(missing_ok=True)
        tmp_out.replace(paced_path)
    else:
        tmp_in.replace(paced_path)
    return paced_path


def _get_or_create_cosy3_spk(cosy, ref_name: str, ref_text: str, custom_spk_cosy3) -> str:
    import numpy as np
    import torch

    ref_wav = REFS_DIR / ref_name
    if not ref_wav.exists():
        raise FileNotFoundError(f"Missing reference wav: {ref_wav}")
    raw_ref_text = prepare_cosyvoice3_text(str(ref_text).strip(), apply_inpainting=False)
    spk_tag = f"_fused{len(custom_spk_cosy3)}" if isinstance(custom_spk_cosy3, list) and custom_spk_cosy3 else ""
    spk_key = f"cv3_v3::{ref_name}::{ref_wav.stat().st_mtime_ns}{spk_tag}"
    with MODEL_LOCK:
        if spk_key not in cosy.frontend.spk2info:
            paced_wav = _prepare_paced_ref_wav(ref_wav, raw_ref_text)
            prompt_full = f"You are a helpful assistant.<|endofprompt|>{raw_ref_text}"
            cosy.add_zero_shot_spk(prompt_full, str(paced_wav), spk_key)
            if isinstance(custom_spk_cosy3, list) and custom_spk_cosy3:
                arr = np.asarray([custom_spk_cosy3], dtype=np.float32)
                emb_t = torch.from_numpy(arr).to(cosy.frontend.device)
                cosy.frontend.spk2info[spk_key]["llm_embedding"] = emb_t
                cosy.frontend.spk2info[spk_key]["flow_embedding"] = emb_t
            else:
                # Preserve pure untouched vocal timbre from raw ref_wav while keeping paced prompt cadence
                raw_emb = cosy.frontend._extract_spk_embedding(str(ref_wav))
                cosy.frontend.spk2info[spk_key]["llm_embedding"] = raw_emb
                cosy.frontend.spk2info[spk_key]["flow_embedding"] = raw_emb
    return spk_key


def get_qwen3_tts():
    with MODEL_LOCK:
        cached = MODELS.get("qwen3_tts")
        if cached is not None and cached[0] in ("cuda", "mps"):
            return cached
        import torch
        from qwen_tts import Qwen3TTSModel
        target_dev = pick_device(min_cuda_mb=3600)
        if cached is not None and cached[0] == target_dev:
            return cached
        src_path = _resolve_qwen3_tts_source()
        dtype = torch.bfloat16 if target_dev in ("cuda", "mps") else torch.float32
        dev_map = "cuda:0" if target_dev == "cuda" else target_dev
        mdl = Qwen3TTSModel.from_pretrained(
            src_path,
            device_map=dev_map,
            dtype=dtype,
            attn_implementation="sdpa",
        )
        MODELS["qwen3_tts"] = (target_dev, mdl)
        VOICE_PROMPTS.clear()
        return MODELS["qwen3_tts"]


def get_whisper_model(force_cpu: bool = False):
    with MODEL_LOCK:
        key = "whisper_cpu" if force_cpu else "whisper"
        if key in MODELS:
            return MODELS[key]
        from faster_whisper import WhisperModel
        st = gpu_stats()
        if st["cuda_available"] and not force_cpu:
            preload_cuda_libs()
        dev = "cpu" if force_cpu else ("cuda" if (st["cuda_available"] and st["free_mb"] >= 1400) else "cpu")
        local_turbo = Path.home() / ".garychen6/voice/models/faster-whisper-large-v3-turbo"
        if dev == "cuda":
            if local_turbo.exists() and st["free_mb"] >= 2200:
                model_size = str(local_turbo)
            else:
                model_size = "large-v3-turbo" if st["free_mb"] >= 8000 else ("medium" if st["free_mb"] >= 2600 else "base")
            ctype = "float16"
        else:
            model_size = str(local_turbo) if local_turbo.exists() else "base"
            ctype = "int8"
        try:
            wm = WhisperModel(model_size, device=dev, compute_type=ctype, cpu_threads=min(16, os.cpu_count() or 4))
        except Exception:
            dev = "cpu"
            wm = WhisperModel("base", device="cpu", compute_type="int8", cpu_threads=min(16, os.cpu_count() or 4))
        MODELS[key] = (dev, wm)
        return MODELS[key]


def get_qwen_llm():
    free_model_if_tight(28000, ("sdxl_pipe", "cosyvoice3", "qwen3_tts"))
    with MODEL_LOCK:
        if "qwen_llm" in MODELS:
            return MODELS["qwen_llm"]
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
        st = gpu_stats()
        if st["cuda_available"] and st["free_mb"] >= 68000:
            model_id = "Qwen/Qwen2.5-32B-Instruct"
            dev = "cuda"
        elif st["cuda_available"] and st["free_mb"] >= 32000:
            model_id = "Qwen/Qwen2.5-14B-Instruct"
            dev = "cuda"
        elif st["cuda_available"] and st["free_mb"] >= 18000:
            model_id = "Qwen/Qwen2.5-7B-Instruct"
            dev = "cuda"
        else:
            model_id = "Qwen/Qwen2.5-3B-Instruct"
            dev = "cuda" if (st["cuda_available"] and st["free_mb"] >= 8500) else "cpu"
        tok = AutoTokenizer.from_pretrained(model_id)
        mdl = AutoModelForCausalLM.from_pretrained(
            model_id,
            torch_dtype=torch.bfloat16,
            device_map={"": 0} if dev == "cuda" else "cpu",
        )
        mdl.eval()
        MODELS["qwen_llm"] = (dev, model_id, tok, mdl)
        return MODELS["qwen_llm"]


def get_sdxl_pipe(force_cpu: bool = False):
    if not force_cpu:
        free_model_if_tight(11000, ("qwen_llm", "cosyvoice3", "qwen3_tts", "whisper"))
    with MODEL_LOCK:
        target_dev = "cpu" if force_cpu else pick_device(min_cuda_mb=7500)
        cached = MODELS.get("sdxl_pipe")
        if cached is not None and cached[0] == target_dev:
            return cached
        import torch
        from diffusers import AutoPipelineForText2Image, DPMSolverMultistepScheduler
        if target_dev == "mps":
            realvis_snaps = sorted((Path.home() / ".cache/huggingface/hub/models--SG161222--RealVisXL_V5.0_Lightning/snapshots").glob("*"))
            if realvis_snaps:
                pipe = AutoPipelineForText2Image.from_pretrained(
                    str(realvis_snaps[-1]),
                    torch_dtype=torch.float16,
                    variant="fp16",
                    use_safetensors=True,
                    local_files_only=True,
                )
                pipe.to("mps", dtype=torch.bfloat16)
                pipe.set_progress_bar_config(disable=True)
                MODELS["sdxl_pipe"] = ("mps", "realvis_lightning", pipe)
                return MODELS["sdxl_pipe"]
        if target_dev in ("cuda", "mps"):
            run_dtype = torch.bfloat16 if target_dev == "mps" else torch.float16
            pipe = AutoPipelineForText2Image.from_pretrained(
                "stabilityai/stable-diffusion-xl-base-1.0",
                torch_dtype=torch.float16,
                variant="fp16",
                use_safetensors=True,
            )
            pipe.scheduler = DPMSolverMultistepScheduler.from_config(pipe.scheduler.config, use_karras_sigmas=True)
            pipe.to(target_dev, dtype=run_dtype)
            pipe.set_progress_bar_config(disable=True)
            MODELS["sdxl_pipe"] = (target_dev, "sdxl_base", pipe)
        else:
            dtype = torch.bfloat16 if target_dev == "cpu" else torch.float16
            pipe = AutoPipelineForText2Image.from_pretrained("stabilityai/sdxl-turbo", torch_dtype=dtype)
            pipe.to(target_dev)
            pipe.set_progress_bar_config(disable=True)
            MODELS["sdxl_pipe"] = (target_dev, "sdxl_turbo", pipe)
        return MODELS["sdxl_pipe"]


def load_wav_16k_np(wav_path: Path):
    import numpy as np
    import soundfile as sf
    y, sr = sf.read(str(wav_path), dtype="float32")
    if y.ndim > 1:
        y = y.mean(axis=1)
    if sr != 16000:
        n_out = int(round(len(y) * 16000 / sr))
        y = np.interp(np.linspace(0, len(y) - 1, n_out), np.arange(len(y)), y).astype(np.float32)
    return y


_ALIGN_DIGITS_ZH = "零一二三四五六七八九"


def _align_int_to_zh(n: int) -> str:
    if n == 0:
        return "零"
    if n < 0:
        return "负" + _align_int_to_zh(-n)
    if n >= 10000:
        w, r = divmod(n, 10000)
        if r == 0:
            return f"{_align_int_to_zh(w)}万"
        return f"{_align_int_to_zh(w)}万{'零' if r < 1000 else ''}{_align_int_to_zh(r)}"
    if n >= 1000:
        q, r = divmod(n, 1000)
        qw = "两" if q == 2 else _ALIGN_DIGITS_ZH[q]
        if r == 0:
            return f"{qw}千"
        return f"{qw}千{'零' if r < 100 else ''}{_align_int_to_zh(r)}"
    if n >= 100:
        b, r = divmod(n, 100)
        bw = "两" if b == 2 else _ALIGN_DIGITS_ZH[b]
        if r == 0:
            return f"{bw}百"
        if r < 10:
            return f"{bw}百零{_ALIGN_DIGITS_ZH[r]}"
        sh, ge = divmod(r, 10)
        return f"{bw}百{_ALIGN_DIGITS_ZH[sh]}十" + (_ALIGN_DIGITS_ZH[ge] if ge else "")
    if n >= 10:
        sh, ge = divmod(n, 10)
        return ("十" if sh == 1 else f"{_ALIGN_DIGITS_ZH[sh]}十") + (_ALIGN_DIGITS_ZH[ge] if ge else "")
    return "两" if n == 2 else _ALIGN_DIGITS_ZH[n]


def _atomize_for_dp(text: str) -> list[str]:
    """
    Normalizes numbers, percentages, `.md` extensions, and Simplified/Traditional glyphs into atomic single
    characters (1 CJK char or 1 lowercase `[a-z0-9]` char) so spaced TTS acronyms (`M C P`) match ASR (`MCP`) 1:1.
    """
    s = to_simplified_glyphs(str(text or "")).lower()
    s = re.sub(r"\.md\b", "点md", s)
    s = re.sub(r"(\d+(?:\.\d+)?)%", lambda m: f"百分之{m.group(1)}", s)

    def _repl_num(m: re.Match) -> str:
        raw = m.group(0).replace(",", "")
        if "." in raw:
            parts = raw.split(".")
            out_p = []
            for idx, p in enumerate(parts):
                if idx == 0 and p.isdigit():
                    out_p.append(_align_int_to_zh(int(p)))
                else:
                    out_p.append("".join(_ALIGN_DIGITS_ZH[int(c)] for c in p if c.isdigit()))
            return "点".join(out_p)
        if raw.isdigit():
            val = int(raw)
            if 2015 <= val <= 2035:
                return "".join(_ALIGN_DIGITS_ZH[int(c)] for c in raw)
            return _align_int_to_zh(val)
        return raw

    s = re.sub(r"\d[\d,]*(?:\.\d+)*", _repl_num, s)
    s = s.replace("两", "二")
    return re.findall(r"[\u4e00-\u9fff]|[a-z0-9]", s)


def align_clauses_with_whisper(
    wav_path: Path, display_clauses: list[str], spoken_clauses: list[str], total_dur: float
) -> tuple[list[dict], str]:
    import difflib
    import numpy as np

    y16 = load_wav_16k_np(wav_path)
    try:
        _, wm = get_whisper_model(force_cpu=False)
        segs = list(wm.transcribe(y16, language="zh", word_timestamps=True, condition_on_previous_text=False)[0])
    except Exception:
        _, wm = get_whisper_model(force_cpu=True)
        segs = list(wm.transcribe(y16, language="zh", word_timestamps=True, condition_on_previous_text=False)[0])

    words: list[tuple[float, float, str]] = []
    full_asr = []
    for s in segs:
        full_asr.append(s.text.strip())
        for w in (s.words or []):
            wt = w.word.strip()
            if wt:
                words.append((float(w.start), float(w.end), wt))

    asr_text = "".join(full_asr)
    if not display_clauses:
        return [], asr_text
    if len(display_clauses) == 1 or not words:
        return [{"text": display_clauses[0], "rel_start": 0.0, "rel_end": round(total_dur, 3)}], asr_text

    # Compute 10ms RMS envelope (160 samples @ 16kHz) for breath-pause valley snapping
    hop = 160
    n_f = max(1, len(y16) // hop)
    frames = y16[: n_f * hop].reshape(n_f, hop)
    rms_db = 20.0 * np.log10(np.sqrt(np.mean(frames * frames, axis=1)) + 1e-9)
    act_idx = np.where(rms_db > -42.0)[0]
    speech_onset = float(act_idx[0] * 0.01) if len(act_idx) else float(words[0][0])
    speech_offset = float((act_idx[-1] + 1) * 0.01) if len(act_idx) else float(words[-1][1])

    src_clauses = spoken_clauses if len(spoken_clauses) == len(display_clauses) else display_clauses
    ref_atoms: list[tuple[str, int]] = []
    for ci, sc in enumerate(src_clauses):
        toks = _atomize_for_dp(sc)
        if not toks:
            toks = ["x"]
        for t in toks:
            ref_atoms.append((t, ci))

    asr_atoms: list[tuple[str, float, float]] = []
    for ws, we, wt in words:
        toks = _atomize_for_dp(wt)
        if not toks:
            continue
        span = max(0.01, we - ws)
        for k, t in enumerate(toks):
            ts = ws + span * (k / len(toks))
            te = ws + span * ((k + 1) / len(toks))
            asr_atoms.append((t, ts, te))

    if not asr_atoms:
        return [{"text": c, "rel_start": round(total_dur * i / len(display_clauses), 3), "rel_end": round(total_dur * (i + 1) / len(display_clauses), 3)} for i, c in enumerate(display_clauses)], asr_text

    sm = difflib.SequenceMatcher(None, [x[0] for x in ref_atoms], [x[0] for x in asr_atoms], autojunk=False)
    ref_s: list[float | None] = [None] * len(ref_atoms)
    ref_e: list[float | None] = [None] * len(ref_atoms)
    for blk in sm.get_matching_blocks():
        for k in range(blk.size):
            ref_s[blk.a + k] = asr_atoms[blk.b + k][1]
            ref_e[blk.a + k] = asr_atoms[blk.b + k][2]

    known_s = [(i, ref_s[i]) for i in range(len(ref_atoms)) if ref_s[i] is not None]
    known_e = [(i, ref_e[i]) for i in range(len(ref_atoms)) if ref_e[i] is not None]
    if not known_s:
        # Fallback if zero overlap
        tot_r = len(ref_atoms)
        for i in range(tot_r):
            ref_s[i] = speech_onset + (speech_offset - speech_onset) * (i / tot_r)
            ref_e[i] = speech_onset + (speech_offset - speech_onset) * ((i + 1) / tot_r)
    else:
        for i in range(len(ref_atoms)):
            if ref_s[i] is None:
                pr = [x for x in known_s if x[0] < i]
                nx = [x for x in known_s if x[0] > i]
                if pr and nx:
                    i0, _ = pr[-1]
                    t0 = float(ref_e[i0]) if ref_e[i0] is not None else float(pr[-1][1])
                    i1, t1 = nx[0]
                    t1f = max(t0, float(t1))
                    ref_s[i] = t0 + (t1f - t0) * ((i - i0 - 0.5) / max(1.0, float(i1 - i0)))
                elif pr:
                    i0, _ = pr[-1]
                    t0 = float(ref_e[i0]) if ref_e[i0] is not None else float(pr[-1][1])
                    rem = max(1, len(ref_atoms) - i0 - 1)
                    ref_s[i] = t0 + max(0.02, speech_offset - t0) * ((i - i0 - 1) / rem)
                else:
                    i1, t1 = nx[0]
                    t1f = float(t1)
                    ref_s[i] = speech_onset + max(0.02, t1f - speech_onset) * (i / max(1, i1))
            if ref_e[i] is None:
                pr = [x for x in known_e if x[0] < i]
                nx = [x for x in known_s if x[0] > i]
                if pr and nx:
                    i0, t0 = pr[-1]
                    i1, t1 = nx[0]
                    t0f, t1f = float(t0), max(float(t0), float(t1))
                    ref_e[i] = t0f + (t1f - t0f) * ((i - i0) / max(1.0, float(i1 - i0)))
                elif pr:
                    i0, t0 = pr[-1]
                    t0f = float(t0)
                    rem = max(1, len(ref_atoms) - i0 - 1)
                    ref_e[i] = t0f + max(0.02, speech_offset - t0f) * ((i - i0) / rem)
                else:
                    i1, t1 = nx[0]
                    t1f = float(t1)
                    ref_e[i] = speech_onset + max(0.02, t1f - speech_onset) * ((i + 1) / max(1, i1))

    raw_spans: list[tuple[float, float]] = []
    for ci in range(len(display_clauses)):
        idxs = [i for i, (_, c_i) in enumerate(ref_atoms) if c_i == ci]
        cs = float(ref_s[idxs[0]]) if idxs and ref_s[idxs[0]] is not None else 0.0
        ce = float(ref_e[idxs[-1]]) if idxs and ref_e[idxs[-1]] is not None else total_dur
        raw_spans.append((cs, max(cs + 0.08, ce)))

    # Snap internal clause boundaries to acoustic breath valleys
    n_cl = len(display_clauses)
    starts = [0.0] * n_cl
    ends = [total_dur] * n_cl
    starts[0] = max(0.0, min(0.12, speech_onset - 0.03))
    ends[-1] = round(total_dur, 3)

    for ci in range(1, n_cl):
        prev_e = raw_spans[ci - 1][1]
        next_s = raw_spans[ci][0]
        lo_t = max(starts[ci - 1] + 0.28, min(prev_e, next_s) - 0.09)
        hi_t = min(total_dur - 0.25 * (n_cl - ci), max(prev_e, next_s) + 0.09)
        if hi_t <= lo_t:
            split_t = max(starts[ci - 1] + 0.25, min(total_dur - 0.20, 0.5 * (prev_e + next_s)))
            ends[ci - 1] = split_t
            starts[ci] = split_t
            continue

        f_lo = max(0, min(n_f - 1, int(round(lo_t / 0.01))))
        f_hi = max(f_lo + 1, min(n_f, int(round(hi_t / 0.01)) + 1))
        sub_db = rms_db[f_lo:f_hi]
        min_f = f_lo + int(np.argmin(sub_db))
        valley_t = min_f * 0.01

        if next_s - prev_e >= 0.24 and float(np.min(sub_db)) < -34.0:
            # Real comma breath pause: end previous subtitle cleanly & start next right on syllable onset
            ends[ci - 1] = max(starts[ci - 1] + 0.25, min(valley_t + 0.02, prev_e + 0.06))
            starts[ci] = max(ends[ci - 1], min(total_dur - 0.20, next_s - 0.02))
        else:
            split_t = max(starts[ci - 1] + 0.25, min(total_dur - 0.20, valley_t))
            ends[ci - 1] = split_t
            starts[ci] = split_t

    aligned = [
        {"text": display_clauses[i], "rel_start": round(starts[i], 3), "rel_end": round(ends[i], 3)}
        for i in range(n_cl)
    ]
    return aligned, asr_text


def shape_sentence_wav(
    data,
    sr: int,
    tmp_dir: Path,
    tag: str,
    target_sr: int = 44100,
    speed_factor: float = 1.0,
    gain_db: float = 0.0,
    spoken_units: float = 0.0,
    target_rate_range: list[float] | tuple[float, float] | None = None,
):
    """
    Preserves natural intra-sentence vocal dynamics while gently centering speech-active RMS,
    applying intentional emotional accent (`gain_db`), tempo modulation (`speed_factor`) plus soft
    closed-loop speaking-rate corridor alignment (`target_rate_range`), and 14ms click-free cosine fades!
    """
    import numpy as np
    import soundfile as sf

    arr = np.asarray(data, dtype="float32")
    if arr.ndim > 1:
        arr = arr.mean(axis=1)
    thresh = 10 ** (-46.0 / 20.0)
    idx = np.where(np.abs(arr) > thresh)[0]
    if len(idx) > 10:
        s = max(0, int(idx[0]) - int(0.025 * sr))
        e = min(len(arr), int(idx[-1]) + int(0.055 * sr))
        arr = arr[s:e]

    # Compact excessive internal pauses (> 200ms down to ~120ms) so zero-shot prosody stays tight & natural
    win_sil = max(1, int(0.02 * sr))
    n_sil = len(arr) // win_sil
    if n_sil > 12:
        f_sil = arr[: n_sil * win_sil].reshape(n_sil, win_sil)
        rms_sil = np.sqrt(np.mean(f_sil * f_sil, axis=1) + 1e-12)
        quiet = rms_sil < (10 ** (-41.0 / 20.0))
        max_keep_frames = 6  # 120ms
        keep_chunks = []
        run_start = 0
        in_q = bool(quiet[0])
        for fi in range(1, n_sil + 1):
            cur_q = bool(quiet[fi]) if fi < n_sil else (not in_q)
            if cur_q != in_q or fi == n_sil:
                seg_samples = arr[run_start * win_sil : (len(arr) if fi == n_sil else fi * win_sil)]
                if in_q and (fi - run_start) > 10:  # > 200ms internal dead gap
                    keep_n = max_keep_frames * win_sil
                    half = keep_n // 2
                    fade = np.linspace(1.0, 0.0, half, dtype=np.float32)
                    compacted = np.concatenate([seg_samples[:half] * fade, seg_samples[-half:] * fade[::-1]])
                    keep_chunks.append(compacted)
                else:
                    keep_chunks.append(seg_samples)
                run_start = fi
                in_q = cur_q
        if len(keep_chunks) > 1:
            arr = np.concatenate(keep_chunks)

    # Speech-active gated RMS (> -38 dBFS) so internal pauses don't inflate gain
    hop = max(1, int(0.02 * sr))
    n_f = len(arr) // hop
    if n_f >= 2:
        frames = arr[: n_f * hop].reshape(n_f, hop)
        f_rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
        voiced = f_rms[f_rms > (10 ** (-38.0 / 20.0))]
        act_rms = float(np.median(voiced)) if len(voiced) >= 2 else float(np.sqrt(np.mean(arr ** 2)) + 1e-9)
    else:
        act_rms = float(np.sqrt(np.mean(arr ** 2)) + 1e-9)

    base_target = 10 ** (-21.2 / 20.0)
    accent_mul = float(10 ** (gain_db / 20.0))
    arr = arr * min(3.8, max(0.45, base_target / act_rms)) * accent_mul

    max_peak = 10 ** (-1.0 / 20.0)
    peak = float(np.max(np.abs(arr)) + 1e-9)
    if peak > max_peak:
        arr = arr * (max_peak / peak)

    eff_speed = float(speed_factor)
    if spoken_units >= 8.0 and target_rate_range and len(target_rate_range) == 2:
        lo_r, hi_r = float(target_rate_range[0]), float(target_rate_range[1])
        est_dur = (len(arr) / float(sr)) / max(0.5, eff_speed)
        est_rate = float(spoken_units) / max(0.25, est_dur)
        if est_rate < lo_r:
            eff_speed *= min(1.15, (lo_r + 0.15) / est_rate)
        elif est_rate > hi_r:
            eff_speed *= max(0.90, (hi_r - 0.15) / est_rate)

    tmp_in = tmp_dir / f"_{tag}_in.wav"
    tmp_out = tmp_dir / f"_{tag}_out.wav"
    sf.write(str(tmp_in), arr, int(sr), subtype="PCM_16")
    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(tmp_in)]
    if abs(eff_speed - 1.0) >= 0.015:
        cmd.extend(["-af", f"atempo={min(1.38, max(0.85, eff_speed)):.3f}"])
    cmd.extend(["-ar", str(target_sr), "-ac", "1", str(tmp_out)])
    subprocess.run(cmd, stdin=subprocess.DEVNULL, check=True, capture_output=True)
    out_arr, _ = sf.read(str(tmp_out), dtype="float32")
    tmp_in.unlink(missing_ok=True)
    tmp_out.unlink(missing_ok=True)
    if out_arr.ndim > 1:
        out_arr = out_arr.mean(axis=1)

    n_fade = min(len(out_arr) // 6, int(0.014 * target_sr))
    if n_fade > 4:
        ramp = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, n_fade, dtype=np.float32)))
        out_arr[:n_fade] *= ramp
        out_arr[-n_fade:] *= ramp[::-1]
    return out_arr


def postprocess_voice_wav(wav_path: Path, target_sr: int = 44100, speed_factor: float = 1.0, gain_db: float = 0.0) -> float:
    import soundfile as sf
    data, sr = sf.read(str(wav_path), dtype="float32")
    shaped = shape_sentence_wav(data, int(sr), wav_path.parent, wav_path.stem, target_sr=target_sr, speed_factor=speed_factor, gain_db=gain_db)
    sf.write(str(wav_path), shaped, target_sr, subtype="PCM_16")
    return round(len(shaped) / float(target_sr), 3)


def _get_or_create_vprompt(qtts, ref_name: str, ref_text: str, custom_spk):
    import soundfile as sf
    import torch

    ref_wav = REFS_DIR / ref_name
    if not ref_wav.exists():
        raise FileNotFoundError(f"Missing reference wav: {ref_wav}")
    raw_ref_text = to_simplified_glyphs(str(ref_text).strip())
    spk_tag = f"::fused_{len(custom_spk)}_{round(float(custom_spk[0]), 4)}" if isinstance(custom_spk, list) and custom_spk else ""
    prompt_key = f"v2::{ref_name}::{ref_wav.stat().st_mtime_ns}::t2s::{raw_ref_text}{spk_tag}"
    with MODEL_LOCK:
        v_prompt = VOICE_PROMPTS.get(prompt_key)
        if v_prompt is None:
            paced_wav = _prepare_paced_ref_wav(ref_wav, raw_ref_text)
            ry, rsr = sf.read(str(paced_wav), dtype="float32")
            if ry.ndim > 1:
                ry = ry.mean(axis=1)
            v_prompt = qtts.create_voice_clone_prompt(ref_audio=(ry, int(rsr)), ref_text=raw_ref_text)
            if isinstance(custom_spk, list) and custom_spk:
                emb_t = torch.tensor(custom_spk, dtype=torch.float32, device=qtts.device).to(qtts.model.talker.dtype)
                for vp_it in v_prompt:
                    vp_it.ref_spk_embedding = emb_t
            else:
                try:
                    raw_y, raw_sr = sf.read(str(ref_wav), dtype="float32")
                    if raw_y.ndim > 1:
                        raw_y = raw_y.mean(axis=1)
                    raw_vp = qtts.create_voice_clone_prompt(ref_audio=(raw_y, int(raw_sr)), x_vector_only_mode=True)
                    if raw_vp and getattr(raw_vp[0], "ref_spk_embedding", None) is not None:
                        for vp_it in v_prompt:
                            vp_it.ref_spk_embedding = raw_vp[0].ref_spk_embedding
                except Exception:
                    pass
            VOICE_PROMPTS[prompt_key] = v_prompt
    return v_prompt


def run_job(job_id: str, kind: str, payload: dict):
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    try:
        with JOBS_LOCK:
            JOBS[job_id]["status"] = "running"

        if kind == "llm_chat":
            import torch
            dev, model_id, tok, mdl = get_qwen_llm()
            msgs = [
                {"role": "system", "content": payload.get("system_prompt", "")},
                {"role": "user", "content": payload.get("user_prompt", "")},
            ]
            prompt_txt = tok.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)
            inputs = tok([prompt_txt], return_tensors="pt").to(dev)
            max_new = min(6144, int(payload.get("max_tokens", 3600)))
            temp = float(payload.get("temperature", 0.45))
            with torch.inference_mode():
                gen_ids = mdl.generate(
                    **inputs,
                    max_new_tokens=max_new,
                    do_sample=(temp > 0.05),
                    temperature=max(0.1, temp),
                    top_p=0.9,
                    repetition_penalty=1.05,
                    pad_token_id=tok.eos_token_id,
                )
            out_ids = gen_ids[0][inputs.input_ids.shape[1] :]
            txt_out = tok.decode(out_ids, skip_special_tokens=True).strip()
            with JOBS_LOCK:
                JOBS[job_id].update(status="done", elapsed=round(time.time() - t0, 2), result={"text": txt_out, "model": model_id, "device": dev})

        elif kind in ("cosyvoice3_tts", "qwen3_tts", "tts_paragraphs", "tts_batch"):
            import soundfile as sf
            free_model_if_tight(8000, ("sdxl_pipe",))
            ref_wav = REFS_DIR / payload["ref_name"]
            if not ref_wav.exists():
                raise FileNotFoundError(f"Missing reference wav: {ref_wav}")
            items = payload["items"]
            speed = float(payload.get("speed", 1.03))
            use_cosy3 = has_cosyvoice3() and (kind == "cosyvoice3_tts" or (kind in ("tts_paragraphs", "tts_batch") and not has_qwen3_tts_pkg()))
            use_qwen3 = (not use_cosy3) and has_qwen3_tts_pkg()

            outputs = []
            if use_cosy3:
                import numpy as np
                import torch

                dev, cosy, set_seed = get_cosyvoice3()
                custom_spk_cosy3 = payload.get("cosy3_spk_embedding")
                cosy_mode = str(payload.get("cosy_mode") or "zero_shot")
                ref_map = payload.get("ref_map") or {}
                default_style = "_default"
                ref_lookup = {
                    st: (info["ref_name"], info["ref_text"])
                    for st, info in ref_map.items()
                    if isinstance(info, dict) and info.get("ref_name") and info.get("ref_text")
                }
                ref_lookup[default_style] = (payload["ref_name"], payload["ref_text"])

                for b_i, item in enumerate(items):
                    seg_id = str(item["id"])
                    disp_clauses = item.get("clauses") or [item["text"]]
                    spok_clauses = item.get("spoken_clauses") or disp_clauses
                    sents = item.get("sentences")
                    if not isinstance(sents, list) or not sents:
                        full_sp = item.get("text") or "，".join(spok_clauses)
                        sents = [{"text": full_sp, "style": item.get("voice_style") or default_style, "speed": float(item.get("speed", speed)), "gain_db": 0.0, "pause_after": 0.0}]

                    chunks_44k = []
                    for s_i, s_spec in enumerate(sents):
                        st_key = str(s_spec.get("style") or default_style)
                        if st_key not in ref_lookup:
                            st_key = default_style
                        r_name, r_txt = ref_lookup[st_key]
                        spk_key = _get_or_create_cosy3_spk(cosy, r_name, r_txt, custom_spk_cosy3)
                        raw_sent_txt = str(s_spec.get("cosy3_text") or s_spec.get("text") or "")
                        sent_txt = prepare_cosyvoice3_text(raw_sent_txt, apply_inpainting=True)
                        s_spd = float(s_spec.get("speed", speed))
                        # CosyVoice 3 ICL prompt is already cadence-paced (~5.55 u/s); keep DiT Mel un-interpolated (speed=1.0)
                        # for crisp consonants and apply a single gentle tempo factor in shape_sentence_wav!
                        cosy_post_spd = round(max(0.96, s_spd / 1.08), 3)
                        s_gain = float(s_spec.get("gain_db", 0.0))
                        s_pause = float(s_spec.get("pause_after", 0.0))

                        w_arr = None
                        min_valid_samples = int(0.28 * cosy.sample_rate)
                        for retry_k in range(4):
                            # On rare RAS stop-token hiccups (<0.28s or HiFT kernel<4 RuntimeError), retry with fresh seed
                            use_txt = sent_txt if retry_k < 2 else prepare_cosyvoice3_text(str(s_spec.get("text") or ""), apply_inpainting=False)
                            try:
                                with MODEL_LOCK, torch.inference_mode():
                                    set_seed(2026 + b_i * 17 + s_i * 3 + retry_k * 131)
                                    raw_outs = []
                                    if cosy_mode == "instruct2":
                                        ins_prompt = str(s_spec.get("instruct") or COSY3_STYLE_INSTRUCT_MAP.get(st_key) or COSY3_STYLE_INSTRUCT_MAP["_default"])
                                        base_info = cosy.frontend.spk2info[spk_key]
                                        tts_tok, tts_len = cosy.frontend._extract_text_token(use_txt)
                                        ins_tok, ins_len = cosy.frontend._extract_text_token(ins_prompt)
                                        mi = {
                                            "text": tts_tok,
                                            "text_len": tts_len,
                                            "prompt_text": ins_tok,
                                            "prompt_text_len": ins_len,
                                            "flow_prompt_speech_token": base_info["flow_prompt_speech_token"],
                                            "flow_prompt_speech_token_len": base_info["flow_prompt_speech_token_len"],
                                            "prompt_speech_feat": base_info["prompt_speech_feat"],
                                            "prompt_speech_feat_len": base_info["prompt_speech_feat_len"],
                                            "llm_embedding": base_info["llm_embedding"],
                                            "flow_embedding": base_info["flow_embedding"],
                                        }
                                        for mo in cosy.model.tts(**mi, stream=False, speed=1.0):
                                            raw_outs.append(mo["tts_speech"].float().cpu().numpy().reshape(-1))
                                    else:
                                        for mo in cosy.inference_zero_shot(
                                            use_txt,
                                            "",
                                            "",
                                            zero_shot_spk_id=spk_key,
                                            stream=False,
                                            speed=1.0,
                                            text_frontend=False,
                                        ):
                                            raw_outs.append(mo["tts_speech"].float().cpu().numpy().reshape(-1))
                                cand_arr = np.concatenate(raw_outs) if raw_outs else np.zeros(0, dtype=np.float32)
                                if len(cand_arr) >= min_valid_samples:
                                    w_arr = cand_arr
                                    break
                            except Exception as synth_exc:
                                if retry_k == 3:
                                    raise synth_exc
                        if w_arr is None:
                            w_arr = np.zeros(int(0.3 * cosy.sample_rate), dtype=np.float32)
                        s_units = float(s_spec.get("spoken_units") or _count_spoken_units(str(s_spec.get("text") or sent_txt)))
                        s_range = s_spec.get("target_rate_range")
                        shaped = shape_sentence_wav(
                            w_arr,
                            int(cosy.sample_rate),
                            job_dir,
                            f"cv3_b{b_i}_s{s_i}",
                            target_sr=44100,
                            speed_factor=cosy_post_spd,
                            gain_db=s_gain,
                            spoken_units=s_units,
                            target_rate_range=s_range,
                        )
                        chunks_44k.append(shaped)
                        if s_pause > 0.01 and s_i < len(sents) - 1:
                            chunks_44k.append(np.zeros(int(round(s_pause * 44100)), dtype=np.float32))

                    beat_arr = np.concatenate(chunks_44k) if len(chunks_44k) > 1 else chunks_44k[0]
                    out_wav = job_dir / f"{seg_id}.wav"
                    sf.write(str(out_wav), beat_arr, 44100, subtype="PCM_16")
                    dur = round(len(beat_arr) / 44100.0, 3)
                    aligned_clauses, asr_txt = align_clauses_with_whisper(out_wav, disp_clauses, spok_clauses, dur)
                    outputs.append(
                        {
                            "id": seg_id,
                            "rel_path": f"{job_id}/{out_wav.name}",
                            "duration": dur,
                            "aligned_clauses": aligned_clauses,
                            "asr_text": asr_txt,
                            "device": f"{dev}:cosyvoice3_0.5b_{cosy_mode}",
                        }
                    )
                    with JOBS_LOCK:
                        JOBS[job_id]["progress"] = f"{b_i + 1}/{len(items)}"
                dev_tag = f"{dev}:cosyvoice3_0.5b_{cosy_mode}"
            elif use_qwen3:
                import numpy as np
                dev, qtts = get_qwen3_tts()
                custom_spk = payload.get("spk_embedding")
                ref_map = payload.get("ref_map") or {}
                default_style = "_default"
                ref_lookup = {
                    st: (info["ref_name"], info["ref_text"])
                    for st, info in ref_map.items()
                    if isinstance(info, dict) and info.get("ref_name") and info.get("ref_text")
                }
                ref_lookup[default_style] = (payload["ref_name"], payload["ref_text"])

                has_multi_sent = any(isinstance(it.get("sentences"), list) and it["sentences"] for it in items)
                cur_free_mb = int(gpu_stats().get("free_mb", 0))
                batch_sz = 2 if (dev == "cuda" and cur_free_mb >= 2800) else 1

                if has_multi_sent:
                    # Group sentence tasks by style so same-style sentences batch cleanly on GPU
                    # while each sentence gets its own fresh prosodic reset, punctuation contour, speed & accent gain!
                    style_buckets: dict[str, list[tuple[int, int, dict]]] = {}
                    for b_i, item in enumerate(items):
                        sents = item.get("sentences") or [{"text": item.get("text", ""), "style": default_style, "speed": speed, "gain_db": 0.0, "pause_after": 0.0}]
                        for s_i, s_spec in enumerate(sents):
                            st_key = str(s_spec.get("style") or default_style)
                            if st_key not in ref_lookup:
                                st_key = default_style
                            style_buckets.setdefault(st_key, []).append((b_i, s_i, s_spec))

                    synth_pieces: dict[tuple[int, int], tuple[object, float]] = {}
                    done_sents = 0
                    total_sents = sum(len(v) for v in style_buckets.values())

                    for st_key, tasks in style_buckets.items():
                        r_name, r_txt = ref_lookup[st_key]
                        v_prompt = _get_or_create_vprompt(qtts, r_name, r_txt, custom_spk)
                        if dev == "cuda" and cur_free_mb < 2800:
                            import torch
                            torch.cuda.empty_cache()
                        for c_start in range(0, len(tasks), batch_sz):
                            sub_tasks = tasks[c_start : c_start + batch_sz]
                            texts_batch = [
                                to_simplified_glyphs(clean_tw_tts_text(str(tk[2].get("text") or "")))
                                for tk in sub_tasks
                            ]
                            max_chars = max(len(t) for t in texts_batch)
                            max_tok = max(72, min(320, int(max_chars * 4.2) + 38))
                            with MODEL_LOCK:
                                wavs, out_sr = qtts.generate_voice_clone(
                                    text=texts_batch,
                                    language=["Chinese"] * len(texts_batch),
                                    voice_clone_prompt=v_prompt,
                                    non_streaming_mode=True,
                                    max_new_tokens=max_tok,
                                    temperature=0.85,
                                    top_p=0.90,
                                    repetition_penalty=1.06,
                                    subtalker_temperature=0.80,
                                    subtalker_top_p=0.88,
                                )
                            for (b_i, s_i, s_spec), w_arr in zip(sub_tasks, wavs):
                                s_spd = float(s_spec.get("speed", speed))
                                s_gain = float(s_spec.get("gain_db", 0.0))
                                s_pause = float(s_spec.get("pause_after", 0.0))
                                s_txt_norm = clean_tw_tts_text(str(s_spec.get("text") or ""))
                                s_units = float(s_spec.get("spoken_units") or _count_spoken_units(s_txt_norm))
                                s_range = s_spec.get("target_rate_range")
                                shaped = shape_sentence_wav(
                                    w_arr,
                                    int(out_sr),
                                    job_dir,
                                    f"b{b_i}_s{s_i}",
                                    target_sr=44100,
                                    speed_factor=s_spd,
                                    gain_db=s_gain,
                                    spoken_units=s_units,
                                    target_rate_range=s_range,
                                )
                                synth_pieces[(b_i, s_i)] = (shaped, s_pause)
                                done_sents += 1
                            with JOBS_LOCK:
                                JOBS[job_id]["progress"] = f"sent {done_sents}/{total_sents}"

                    for b_i, item in enumerate(items):
                        seg_id = str(item["id"])
                        disp_clauses = item.get("clauses") or [item["text"]]
                        spok_clauses = item.get("spoken_clauses") or disp_clauses
                        n_s = len(item.get("sentences") or [1])
                        chunks_44k = []
                        for s_i in range(n_s):
                            piece_arr, p_sec = synth_pieces[(b_i, s_i)]
                            chunks_44k.append(piece_arr)
                            if p_sec > 0.01 and s_i < n_s - 1:
                                chunks_44k.append(np.zeros(int(round(p_sec * 44100)), dtype=np.float32))
                        beat_arr = np.concatenate(chunks_44k) if len(chunks_44k) > 1 else chunks_44k[0]
                        out_wav = job_dir / f"{seg_id}.wav"
                        sf.write(str(out_wav), beat_arr, 44100, subtype="PCM_16")
                        dur = round(len(beat_arr) / 44100.0, 3)
                        aligned_clauses, asr_txt = align_clauses_with_whisper(out_wav, disp_clauses, spok_clauses, dur)
                        outputs.append(
                            {
                                "id": seg_id,
                                "rel_path": f"{job_id}/{out_wav.name}",
                                "duration": dur,
                                "aligned_clauses": aligned_clauses,
                                "asr_text": asr_txt,
                                "device": f"{dev}:qwen3_tts_1.7b_expressive",
                            }
                        )
                        with JOBS_LOCK:
                            JOBS[job_id]["progress"] = f"{b_i + 1}/{len(items)}"
                    dev_tag = f"{dev}:qwen3_tts_1.7b_expressive"
                else:
                    v_prompt = _get_or_create_vprompt(qtts, payload["ref_name"], payload["ref_text"], custom_spk)
                    for b_start in range(0, len(items), batch_sz):
                        chunk = items[b_start : b_start + batch_sz]
                        texts_batch = []
                        for item in chunk:
                            spok_clauses = item.get("spoken_clauses") or item.get("clauses") or [item["text"]]
                            full_spoken = item.get("text") or "，".join(spok_clauses)
                            texts_batch.append(to_simplified_glyphs(clean_tw_tts_text(full_spoken)))
                        max_chars = max(len(t) for t in texts_batch)
                        max_tok = max(96, min(340, int(max_chars * 4.1) + 42))
                        with MODEL_LOCK:
                            wavs, out_sr = qtts.generate_voice_clone(
                                text=texts_batch,
                                language=["Chinese"] * len(texts_batch),
                                voice_clone_prompt=v_prompt,
                                non_streaming_mode=True,
                                max_new_tokens=max_tok,
                                temperature=0.92,
                                top_p=0.92,
                                repetition_penalty=1.05,
                                subtalker_temperature=0.82,
                                subtalker_top_p=0.90,
                            )
                        for sub_i, (item, w_arr) in enumerate(zip(chunk, wavs)):
                            seg_id = str(item["id"])
                            disp_clauses = item.get("clauses") or [item["text"]]
                            spok_clauses = item.get("spoken_clauses") or disp_clauses
                            out_wav = job_dir / f"{seg_id}.wav"
                            sf.write(str(out_wav), w_arr, int(out_sr))
                            item_spd = float(item.get("speed", speed))
                            dur = postprocess_voice_wav(out_wav, target_sr=44100, speed_factor=item_spd)
                            aligned_clauses, asr_txt = align_clauses_with_whisper(out_wav, disp_clauses, spok_clauses, dur)
                            outputs.append(
                                {
                                    "id": seg_id,
                                    "rel_path": f"{job_id}/{out_wav.name}",
                                    "duration": dur,
                                    "aligned_clauses": aligned_clauses,
                                    "asr_text": asr_txt,
                                    "device": f"{dev}:qwen3_tts_1.7b",
                                }
                            )
                            with JOBS_LOCK:
                                JOBS[job_id]["progress"] = f"{b_start + sub_i + 1}/{len(items)}"
                    dev_tag = f"{dev}:qwen3_tts_1.7b"
            else:
                raise RuntimeError("No CosyVoice 3 or Qwen3-TTS runtime available on worker (legacy F5-TTS is retired).")

            with JOBS_LOCK:
                JOBS[job_id].update(status="done", elapsed=round(time.time() - t0, 2), result={"outputs": outputs, "device": dev_tag})

        elif kind == "image_batch":
            import torch
            free_model_if_tight(14000, ("cosyvoice3", "qwen3_tts", "qwen_llm"))
            dev, mode_name, pipe = get_sdxl_pipe()
            items = payload["items"]
            outputs = []
            neg_prompt = (
                "text, letters, words, numbers, watermark, signature, frame, border, white background, bright background, "
                "blurry, messy clutter, deformed, ugly, oversaturated neon, sci-fi turbine"
            )
            for idx, item in enumerate(items):
                img_id = str(item["id"])
                w = (int(item.get("width", 1024)) // 8) * 8
                h = (int(item.get("height", 768)) // 8) * 8
                if dev == "mps":
                    w, h = min(w, 1024), min(h, 768)
                seed = int(item.get("seed", 3030 + idx * 37))
                prompt = (
                    f"{item['prompt']}, clean editorial dark-mode minimalist illustration on pure solid matte #0D1321 midnight navy background, "
                    "electric cyan #06B6D4 desk lamp glow, subtle flat geometric craft, generous empty #0D1321 margin around edges, strictly zero text"
                )
                gen = torch.Generator(device="cpu").manual_seed(seed)
                with MODEL_LOCK:
                    if mode_name == "realvis_lightning":
                        img = pipe(
                            prompt=prompt,
                            negative_prompt=neg_prompt,
                            num_inference_steps=6,
                            guidance_scale=2.0,
                            width=w,
                            height=h,
                            generator=gen,
                        ).images[0]
                    elif mode_name == "sdxl_base":
                        eff_steps = min(int(item.get("steps", 26)), 20) if dev == "mps" else int(item.get("steps", 26))
                        img = pipe(
                            prompt=prompt,
                            negative_prompt=neg_prompt,
                            num_inference_steps=eff_steps,
                            guidance_scale=6.2,
                            width=w,
                            height=h,
                            generator=gen,
                        ).images[0]
                    else:
                        img = pipe(prompt=prompt, num_inference_steps=4, guidance_scale=0.0, width=w, height=h, generator=gen).images[0]
                out_png = job_dir / f"{img_id}.png"
                img.save(str(out_png))
                outputs.append({"id": img_id, "rel_path": f"{job_id}/{out_png.name}", "device": f"{dev}:{mode_name}"})
                with JOBS_LOCK:
                    JOBS[job_id]["progress"] = f"{idx + 1}/{len(items)}"
            with JOBS_LOCK:
                JOBS[job_id].update(status="done", elapsed=round(time.time() - t0, 2), result={"outputs": outputs, "device": f"{dev}:{mode_name}"})
            if dev == "mps":
                with MODEL_LOCK:
                    MODELS.pop("sdxl_pipe", None)
                gc.collect()
                if hasattr(torch, "mps") and hasattr(torch.mps, "empty_cache"):
                    torch.mps.empty_cache()

        elif kind == "whisper_align":
            in_wav = job_dir / "input.wav"
            in_wav.write_bytes(base64.b64decode(payload["wav_b64"]))
            y16 = load_wav_16k_np(in_wav)
            try:
                dev, wm = get_whisper_model(force_cpu=False)
                segs = list(wm.transcribe(y16, language="zh", word_timestamps=True)[0])
            except Exception:
                dev, wm = get_whisper_model(force_cpu=True)
                segs = list(wm.transcribe(y16, language="zh", word_timestamps=True)[0])
            seg_list = [{"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip()} for s in segs]
            with JOBS_LOCK:
                JOBS[job_id].update(status="done", elapsed=round(time.time() - t0, 2), result={"segments": seg_list, "device": dev})

        else:
            raise ValueError(f"Unsupported job kind: {kind}")

    except Exception as exc:
        with JOBS_LOCK:
            JOBS[job_id].update(status="error", elapsed=round(time.time() - t0, 2), error=f"{exc}\n{traceback.format_exc()}")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _send_json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        if self.headers.get("Authorization", "") == f"Bearer {AUTH_TOKEN}":
            return True
        self._send_json(401, {"ok": False, "error": "unauthorized"})
        return False

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/health":
            du = shutil.disk_usage(str(WORK_DIR))
            with JOBS_LOCK:
                active = [k for k, v in JOBS.items() if v.get("status") in ("queued", "running")]
            caps = ["llm_chat", "tts_paragraphs", "tts_batch", "image_batch", "whisper_align"]
            if has_qwen3_tts_pkg():
                caps.insert(0, "qwen3_tts")
            if has_cosyvoice3():
                caps.insert(0, "cosyvoice3_tts")
            self._send_json(
                200,
                {
                    "ok": True,
                    "service": "garychen_gemini4_carbon_worker_v4",
                    "port": PORT,
                    "work_dir": str(WORK_DIR),
                    "disk_free_gb": round(du.free / (1024 ** 3), 2),
                    "gpu": gpu_stats(),
                    "loaded_models": list(MODELS.keys()),
                    "active_jobs": active,
                    "capabilities": caps,
                },
            )
            return
        if not self._authorized():
            return
        if u.path.startswith("/job/status/"):
            jid = u.path.split("/job/status/", 1)[1]
            with JOBS_LOCK:
                info = dict(JOBS.get(jid) or {})
            self._send_json(200 if info else 404, info or {"ok": False, "error": "not_found"})
            return
        if u.path.startswith("/download/"):
            rel = u.path.split("/download/", 1)[1].lstrip("/")
            target = (JOBS_DIR / rel).resolve()
            if JOBS_DIR.resolve() not in target.parents or not target.exists():
                self._send_json(404, {"ok": False, "error": "file_not_found"})
                return
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self._send_json(404, {"ok": False, "error": "unknown_route"})

    def do_POST(self):
        if not self._authorized():
            return
        n = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(n).decode("utf-8") if n > 0 else "{}")
        if self.path == "/upload_ref":
            name = Path(payload["name"]).name
            REFS_DIR.mkdir(parents=True, exist_ok=True)
            data = base64.b64decode(payload["b64"])
            (REFS_DIR / name).write_bytes(data)
            self._send_json(200, {"ok": True, "name": name, "bytes": len(data)})
            return
        if self.path == "/hot_reload":
            target_script = Path(__file__).resolve()
            target_script.write_bytes(base64.b64decode(payload["b64"]))
            target_script.chmod(0o755)
            self._send_json(200, {"ok": True, "reloading": str(target_script)})
            srv = self.server

            def _do_reload():
                try:
                    srv.socket.close()
                except Exception:
                    pass
                os.execv(sys.executable, [sys.executable, "-u", str(target_script), "--work-dir", str(WORK_DIR), "--port", str(PORT), "--token", str(AUTH_TOKEN)])

            threading.Timer(0.25, _do_reload).start()
            return
        if self.path == "/job/submit":
            jid = payload.get("job_id") or f"gc_{uuid.uuid4().hex[:10]}"
            kind = payload["kind"]
            with JOBS_LOCK:
                JOBS[jid] = {"job_id": jid, "kind": kind, "status": "queued", "progress": "0", "submitted_at": time.time()}
            threading.Thread(target=run_job, args=(jid, kind, payload), daemon=True).start()
            self._send_json(200, {"ok": True, "job_id": jid, "status": "queued"})
            return
        self._send_json(404, {"ok": False, "error": "unknown_post_route"})


def main():
    global WORK_DIR, REFS_DIR, JOBS_DIR, CACHE_DIR, AUTH_TOKEN, PORT
    ap = argparse.ArgumentParser()
    ap.add_argument("--work-dir", default=str(WORK_DIR))
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--token", default=AUTH_TOKEN)
    args = ap.parse_args()
    WORK_DIR = Path(args.work_dir).resolve()
    REFS_DIR = WORK_DIR / "refs"
    JOBS_DIR = WORK_DIR / "jobs"
    CACHE_DIR = WORK_DIR / "hf_cache"
    PORT = args.port
    AUTH_TOKEN = args.token
    for d in (WORK_DIR, REFS_DIR, JOBS_DIR, CACHE_DIR):
        d.mkdir(parents=True, exist_ok=True)
    default_hf = Path.home() / ".cache/huggingface"
    if (default_hf / "hub").exists() and "HF_HOME" not in os.environ:
        os.environ["HF_HOME"] = str(default_hf)
    else:
        os.environ["HF_HOME"] = str(CACHE_DIR)
    os.environ["TORCH_HOME"] = str(WORK_DIR / "torch_cache")
    print(f"[garychen-worker-v4] listening on 0.0.0.0:{PORT} work={WORK_DIR}", flush=True)
    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
