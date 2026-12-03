#!/usr/bin/env python3
# RICKYHUANG_COLAB_WORKER (:19743 — Ephemeral Isolated Fun-CosyVoice3-0.5B-2512 Heavy GPU Worker)
# Local-first canonical copy kept on alan-hub; paste/inject into any temporary Colab GPU cell.
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

root_base = Path("/local-scratch") if Path("/local-scratch").exists() and os.access("/local-scratch", os.W_OK) else Path("/content")
work = root_base / "rickyhuang_g4c"
for sub in ("bin", "logs", "refs", "jobs", "hf_cache", "torch_cache", "uv_cache"):
    (work / sub).mkdir(parents=True, exist_ok=True)

uv_bin = shutil.which("uv") or ("/root/.local/bin/uv" if Path("/root/.local/bin/uv").exists() else "")
if not uv_bin:
    subprocess.run(["curl", "-LsSf", "https://astral.sh/uv/install.sh", "-o", "/tmp/ricky_uv.sh"], check=True)
    subprocess.run(["sh", "/tmp/ricky_uv.sh"], check=True)
    uv_bin = shutil.which("uv") or "/root/.local/bin/uv"

venv_dir = work / ".venv"
vpy = venv_dir / "bin/python"
venv_stamp = work / ".venv_uv_ok"
if not venv_stamp.exists() or not vpy.exists():
    print("[0/4] Creating isolated uv venv (Python 3.11)...", flush=True)
    subprocess.run([uv_bin, "venv", "--python", "3.11", "--clear", str(venv_dir)], check=True)
    venv_stamp.write_text("ok")

deps_stamp = work / ".cosy3_deps_v4"
if not deps_stamp.exists():
    print("[1/4] Installing PyTorch CUDA + CosyVoice 3 runtime packages via uv...", flush=True)
    uv_env = os.environ.copy()
    uv_env["UV_CACHE_DIR"] = str(work / "uv_cache")
    subprocess.run([
        uv_bin, "pip", "install", "--python", str(vpy),
        "torch", "torchaudio",
        "setuptools<80", "conformer==0.3.2", "diffusers==0.29.0", "HyperPyYAML==1.2.3",
        "hydra-core==1.3.2", "omegaconf==2.3.0", "lightning", "inflect==7.3.1",
        "openai-whisper", "wget==3.2", "x-transformers==2.11.24",
        "onnxruntime-gpu", "opencc-python-reimplemented", "faster-whisper",
        "soundfile", "transformers==4.51.3", "huggingface-hub<1.0", "modelscope",
        "librosa", "einops", "rich", "gdown", "Unidecode", "matplotlib", "pyarrow", "scipy"
    ], env=uv_env, check=True)
    deps_stamp.write_text("ok")

cosy_repo = work / "CosyVoice"
if not (cosy_repo / "cosyvoice/cli/cosyvoice.py").exists():
    print("[2/4] Cloning FunAudioLLM/CosyVoice...", flush=True)
    shutil.rmtree(cosy_repo, ignore_errors=True)
    subprocess.run(["git", "clone", "--depth", "1", "--recursive", "https://github.com/FunAudioLLM/CosyVoice.git", str(cosy_repo)], check=True)

cosy_mdl = work / "Fun-CosyVoice3-0.5B-2512"
if not (cosy_mdl / "cosyvoice3.yaml").exists() or not (cosy_mdl / "llm.pt").exists():
    print("[3/4] Downloading Fun-CosyVoice3-0.5B-2512...", flush=True)
    dl_env = os.environ.copy()
    dl_env["HF_HOME"] = str(work / "hf_cache")
    subprocess.run([
        str(vpy), "-c",
        f"from huggingface_hub import snapshot_download; snapshot_download('FunAudioLLM/Fun-CosyVoice3-0.5B-2512', local_dir='{cosy_mdl}')"
    ], env=dl_env, check=True)

stub = work / "rickyhuang_boot_19743.py"
stub.write_text(f'''import base64, json, os, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
WORK = Path("{work}")
TOK = "gc_rtx6000_carbon_2026"
class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return
    def do_GET(self):
        b = json.dumps({{"ok": True, "stage": "boot_receiver", "work": str(WORK)}}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_POST(self):
        if self.headers.get("Authorization") != f"Bearer {{TOK}}":
            self.send_response(401); self.end_headers(); return
        n = int(self.headers.get("Content-Length", "0"))
        d = json.loads(self.rfile.read(n).decode())
        wp = WORK / "rickyhuang_worker_19743.py"
        wp.write_bytes(base64.b64decode(d["b64"]))
        wp.chmod(0o755)
        b = b'{{"ok":true}}'
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        self.wfile.flush()
        srv = self.server
        def _swap():
            try: srv.socket.close()
            except Exception: pass
            os.execv(sys.executable, [sys.executable, "-u", str(wp), "--work-dir", str(WORK), "--port", "19743", "--token", TOK])
        threading.Timer(0.25, _swap).start()
HTTPServer.allow_reuse_address = True
HTTPServer(("0.0.0.0", 19743), H).serve_forever()
''')

cf_bin = work / "bin/rickyhuang_cf_19743"
if not cf_bin.exists() or cf_bin.stat().st_size < 10000000:
    sys_cf = shutil.which("cloudflared") or ("/usr/local/bin/cloudflared" if Path("/usr/local/bin/cloudflared").exists() else "")
    if sys_cf and Path(sys_cf).stat().st_size > 10000000:
        shutil.copy2(sys_cf, cf_bin)
    else:
        urllib.request.urlretrieve("https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64", str(cf_bin))
    cf_bin.chmod(0o755)

subprocess.run(["pkill", "-9", "-f", "rickyhuang_boot_19743.py"], check=False)
subprocess.run(["pkill", "-9", "-f", "rickyhuang_worker_19743.py"], check=False)
subprocess.run(["pkill", "-9", "-f", "rickyhuang_cf_19743"], check=False)
time.sleep(0.8)

sp_libs = subprocess.check_output([str(vpy), "-c", "import glob, site; sps=site.getsitepackages(); print(':'.join([p for sp in sps for p in (glob.glob(sp+'/nvidia/*/lib') + glob.glob(sp+'/torch/lib'))]))"], text=True).strip()
env = os.environ.copy()
env.update(
    GC_WORK_DIR=str(work),
    GC_COSYVOICE_REPO=str(cosy_repo),
    GC_COSYVOICE3_MODEL=str(cosy_mdl),
    GC_WORKER_PORT="19743",
    GC_WORKER_TOKEN="gc_rtx6000_carbon_2026",
    HF_HOME=str(work / "hf_cache"),
    TORCH_HOME=str(work / "torch_cache"),
    LD_LIBRARY_PATH=f"{sp_libs}:/usr/local/nvidia/lib64:/usr/local/cuda/lib64:" + env.get("LD_LIBRARY_PATH", ""),
    MPLBACKEND="Agg",
    PYTHONUNBUFFERED="1",
)
target_py = work / "rickyhuang_worker_19743.py" if (work / "rickyhuang_worker_19743.py").exists() and (work / "rickyhuang_worker_19743.py").stat().st_size > 10000 else stub
subprocess.Popen([str(vpy), "-u", str(target_py), "--work-dir", str(work), "--port", "19743", "--token", "gc_rtx6000_carbon_2026"], env=env, stdout=open(work / "logs/worker.log", "w"), stderr=subprocess.STDOUT, start_new_session=True)
time.sleep(1.2)

empty_cfg = work / "empty_cf.yml"
empty_cfg.write_text("")
cf_log_path = work / "logs/cf.log"
pub_url = ""
for _ in range(3):
    subprocess.run(["pkill", "-9", "-f", "rickyhuang_cf_19743"], check=False)
    cf_env = os.environ.copy()
    cf_env["HOME"] = str(work)
    subprocess.Popen([str(cf_bin), "tunnel", "--config", str(empty_cfg), "--protocol", "http2", "--no-autoupdate", "--url", "http://127.0.0.1:19743"], env=cf_env, stdout=open(cf_log_path, "w"), stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(30):
        time.sleep(0.5)
        t_cf = cf_log_path.read_text(errors="ignore")
        m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", t_cf)
        if m and ("Registered" in t_cf or "Connection" in t_cf):
            pub_url = m.group(0); break
        elif m:
            pub_url = m.group(0)
    if pub_url:
        break
    time.sleep(1.5)

h = json.loads(urllib.request.urlopen("http://127.0.0.1:19743/health", timeout=8).read().decode())
print("RICKY_WORKER_LIVE=" + json.dumps({"url": pub_url, "work": str(work), "health": h}), flush=True)
