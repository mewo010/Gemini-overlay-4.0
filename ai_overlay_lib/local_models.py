"""Local model management: download small GGUF models, track storage, and expose a local inference provider.

Two local runtimes are supported, both OpenAI-compatible so the rest of the app does not change:
  llama.cpp   - llama-server + a downloaded .gguf file (fully offline once the file is on disk)
  Ollama      - a running Ollama daemon (the app pulls nothing itself; it reuses installed models)

The manager is UI-free and backend-agnostic: chat asks it for a provider dict and falls back to the
configured API providers when no local runtime is available.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

try:
    import requests
except Exception:            # pragma: no cover - requests is a project dependency
    requests = None

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HF_BASE = "https://huggingface.co"

# Sizes are the real Content-Length values of these files; they are only used to show progress and free space.
CATALOG = [
    {"id": "qwen2.5-0.5b", "name": "Qwen2.5 0.5B Instruct", "file": "qwen2.5-0.5b-instruct-q4_k_m.gguf",
     "bytes": 491400032, "note": "Fastest · ~0.5 GB RAM · great for short spoken replies",
     "repo": "Qwen/Qwen2.5-0.5B-Instruct-GGUF"},
    {"id": "llama-3.2-1b", "name": "Llama 3.2 1B Instruct", "file": "Llama-3.2-1B-Instruct-Q4_K_M.gguf",
     "bytes": 807694464, "note": "Smarter · ~1.2 GB RAM · still fast on CPU",
     "repo": "bartowski/Llama-3.2-1B-Instruct-GGUF"},
    {"id": "qwen2.5-1.5b", "name": "Qwen2.5 1.5B Instruct", "file": "qwen2.5-1.5b-instruct-q4_k_m.gguf",
     "bytes": 1117320736, "note": "Best quality here · ~2 GB RAM",
     "repo": "Qwen/Qwen2.5-1.5B-Instruct-GGUF"},
]
CATALOG_BY_ID = {m["id"]: m for m in CATALOG}

RUNTIME_LABELS = [("auto", "Auto (llama.cpp, then Ollama)"),
                  ("llama", "llama.cpp server (downloaded GGUF)"),
                  ("ollama", "Ollama")]


class ModelError(Exception):
    """A readable problem the user can act on (no runtime, disk full, bad download...)."""


def human_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return (f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}")
        n /= 1024.0
    return f"{n:.1f} TB"


def model_url(model):
    return f"{HF_BASE}/{model['repo']}/resolve/main/{model['file']}"


class LocalModelManager:
    """Owns the models folder, the download worker and (optionally) a llama-server child process."""

    def __init__(self, cfg=None, base_dir=None):
        self.cfg = cfg if cfg is not None else {}
        if base_dir is None:
            pkg = os.path.dirname(os.path.abspath(__file__))
            frozen = getattr(sys, "frozen", False)
            base_dir = os.path.dirname(sys.executable) if frozen else os.path.dirname(pkg)
        self.base = os.path.abspath(base_dir)
        self.dir = os.path.join(self.base, "models")
        self._proc = None
        self._starting = False
        self._lock = threading.Lock()

    # ---------- storage ----------
    def ensure_dir(self):
        os.makedirs(self.dir, exist_ok=True)
        return self.dir

    def list_models(self):
        """Downloaded GGUF files, newest first, with sizes."""
        out = []
        try: names = os.listdir(self.dir)
        except Exception: names = []
        for fn in names:
            if not fn.lower().endswith(".gguf"): continue
            p = os.path.join(self.dir, fn)
            try: st = os.stat(p)
            except Exception: continue
            meta = next((m for m in CATALOG if m["file"] == fn), None)
            out.append({"file": fn, "path": p, "size": st.st_size, "modified": st.st_mtime,
                        "label": meta["name"] if meta else os.path.splitext(fn)[0],
                        "catalog_id": meta["id"] if meta else ""})
        out.sort(key=lambda m: m["modified"], reverse=True)
        return out

    def used_bytes(self):
        total = 0
        try:
            for fn in os.listdir(self.dir):
                p = os.path.join(self.dir, fn)
                if os.path.isfile(p): total += os.path.getsize(p)
        except Exception:
            pass
        return total

    def free_bytes(self):
        try: return shutil.disk_usage(self.ensure_dir()).free
        except Exception: return 0

    def downloaded(self, model_id):
        m = CATALOG_BY_ID.get(model_id)
        if not m: return None
        p = os.path.join(self.dir, m["file"])
        return p if os.path.isfile(p) and os.path.getsize(p) > 1024 * 1024 else None

    def selected_path(self):
        """Path of the configured model, or the newest downloaded one."""
        want = str(self.cfg.get("local_model") or "").strip()
        if want:
            p = want if os.path.isabs(want) else os.path.join(self.dir, want)
            if os.path.isfile(p): return p
        models = self.list_models()
        return models[0]["path"] if models else None

    def delete(self, filename_or_path):
        p = filename_or_path if os.path.isabs(filename_or_path) else os.path.join(self.dir, filename_or_path)
        p = os.path.abspath(p)
        if os.path.dirname(p) != os.path.abspath(self.dir):
            raise ModelError("Refusing to delete a file outside the models folder.")
        if not os.path.isfile(p): raise ModelError("That model file is already gone.")
        if self._proc is not None and self._proc.args and p in " ".join(str(a) for a in self._proc.args):
            self.stop_server()
        try: os.remove(p)
        except Exception as ex: raise ModelError(f"Could not delete the model ({ex}). Close it in another program and try again.")
        if str(self.cfg.get("local_model") or "").strip() in (p, os.path.basename(p)):
            self.cfg["local_model"] = ""
        return True

    # ---------- download ----------
    def download(self, model_id, on_progress=None, cancelled=None, timeout=(10, 60)):
        """Stream one catalog model into models/, reporting (done_bytes, total_bytes, speed_bps).

        Cancellation is cooperative: `cancelled()` is polled between chunks and the partial `.part` file is
        kept, so the next attempt resumes instead of starting over.
        """
        m = CATALOG_BY_ID.get(model_id)
        if m is None: raise ModelError("Unknown model.")
        dest = os.path.join(self.ensure_dir(), m["file"])
        path = self._fetch(model_url(m), dest, m["bytes"], on_progress, cancelled, timeout)
        self.cfg["local_model"] = m["file"]
        return path

    def download_custom(self, url, on_progress=None, cancelled=None, expected_bytes=0, timeout=(10, 60)):
        """Download a GGUF from any http(s) URL (a Hugging Face repo file, a mirror...) into models/."""
        url = str(url or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            raise ModelError("Enter a full http(s) download URL.")
        name = os.path.basename(url.split("?")[0].split("#")[0]) or "custom-model.gguf"
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", name)
        if not name.lower().endswith(".gguf"): name += ".gguf"
        dest = os.path.join(self.ensure_dir(), name)
        path = self._fetch(url, dest, int(expected_bytes or 0), on_progress, cancelled, timeout)
        self.cfg["local_model"] = name
        return path

    def _fetch(self, url, dest, expected, on_progress, cancelled, timeout):
        """Resumable, cancellable download of `url` to `dest`, with a size check before the final rename."""
        if requests is None: raise ModelError("The requests package is missing, so the download cannot start.")
        part = dest + ".part"
        free = self.free_bytes()
        have = os.path.getsize(part) if os.path.isfile(part) else 0
        need = max(0, (expected or 0) - have)
        if free and need > free - 50 * 1024 * 1024:
            raise ModelError(f"Not enough disk space: {human_size(need)} needed, {human_size(free)} free.")
        headers = {"User-Agent": "AI-Overlay/local-model-downloader"}
        resume_at = have
        if resume_at: headers["Range"] = f"bytes={resume_at}-"
        t0 = time.time(); done = resume_at; total = expected or 0; last = 0.0
        try:
            with requests.get(url, stream=True, timeout=timeout, headers=headers, allow_redirects=True) as r:
                if r.status_code == 416 and resume_at:
                    os.replace(part, dest)
                    if on_progress: on_progress(total or resume_at, total or resume_at, 0.0)
                    return dest
                if r.status_code >= 400:
                    raise ModelError(f"The server refused the download (HTTP {r.status_code}). Try again later.")
                if r.status_code != 206 and resume_at:
                    done = 0; resume_at = 0          # server ignored Range: start over cleanly
                length = int(r.headers.get("Content-Length") or 0)
                total = (length + resume_at) if length else total
                mode = "ab" if resume_at else "wb"
                with open(part, mode) as f:
                    for chunk in r.iter_content(chunk_size=1024 * 256):
                        if cancelled and cancelled():
                            raise ModelError("Download cancelled.")
                        if not chunk: continue
                        f.write(chunk); done += len(chunk)
                        now = time.time()
                        if on_progress and now - last > 0.15:
                            last = now; on_progress(done, total, done / max(0.001, now - t0))
            if total and done < total:
                raise ModelError(f"The download stopped early ({human_size(done)} of {human_size(total)}). Press Download to resume.")
            if done < 1024 * 1024:
                raise ModelError("That download is too small to be a model file. Check the URL and try again.")
            if expected and os.path.getsize(part) != expected:
                raise ModelError(f"The file size does not match the expected {human_size(expected)}. Press Download to resume.")
            os.replace(part, dest)
            if on_progress: on_progress(done, total or done, done / max(0.001, time.time() - t0))
            return dest
        except ModelError:
            raise
        except Exception as ex:
            raise ModelError(f"Download failed: {str(ex)[:160]}")

    def verify(self, path):
        """Check that a downloaded model is complete: present, over 1 MB and (for catalog files) the right size."""
        if not path or not os.path.isfile(path):
            raise ModelError("The model file is missing. Download it again in Settings > Models.")
        size = os.path.getsize(path)
        if size < 1024 * 1024:
            raise ModelError("The model file is incomplete. Delete it and download it again.")
        meta = next((m for m in CATALOG if m["file"] == os.path.basename(path)), None)
        if meta and size != meta["bytes"]:
            raise ModelError(f"The model file is incomplete ({human_size(size)} of {human_size(meta['bytes'])}). Download it again.")
        return True

    # ---------- llama.cpp runtime ----------
    def llama_binary(self):
        names = ["llama-server.exe", "llama-server"] if sys.platform == "win32" else ["llama-server"]
        roots = [os.path.join(self.base, "llama"), self.base, self.dir]
        for root in roots:
            for name in names:
                p = os.path.join(root, name)
                if os.path.isfile(p): return p
        for name in names:
            found = shutil.which(name)
            if found: return found
        return None

    def server_url(self):
        port = int(self.cfg.get("local_port") or 8080)
        return f"http://127.0.0.1:{max(1024, min(65535, port))}"

    def server_healthy(self, timeout=0.6):
        if requests is None: return False
        try:
            r = requests.get(self.server_url() + "/v1/models", timeout=timeout)
            return r.status_code == 200
        except Exception:
            return False

    def ollama_models(self):
        if requests is None: return []
        try:
            r = requests.get("http://127.0.0.1:11434/api/tags", timeout=0.6)
            if r.status_code != 200: return []
            return [m.get("name") for m in (r.json().get("models") or []) if m.get("name")]
        except Exception:
            return []

    def status(self):
        """(state, detail) where state is running | stopped | no-binary | no-model | ollama | unavailable."""
        runtime = str(self.cfg.get("local_runtime") or "auto")
        if runtime in ("auto", "llama"):
            if self.server_healthy(): return "running", "llama.cpp is answering on " + self.server_url()
            if not self.llama_binary():
                if runtime == "llama": return "no-binary", "llama-server was not found. Put llama-server.exe in a “llama” folder next to the app."
            elif not self.selected_path():
                return "no-model", "Download a model below, then start the local server."
            else:
                return "stopped", "Ready to start with " + os.path.basename(self.selected_path() or "")
        if runtime == "ollama" or runtime == "auto":
            models = self.ollama_models()
            if models: return "ollama", "Ollama is running with " + ", ".join(models[:4])
            if runtime == "ollama": return "unavailable", "Ollama is not answering on 127.0.0.1:11434."
        return "unavailable", "No local runtime is available yet."

    def start_server(self, wait=60.0, on_log=None):
        """Start llama-server for the selected GGUF and wait until it answers. Returns the base URL."""
        if self.server_healthy(): return self.server_url()
        binary = self.llama_binary()
        if not binary: raise ModelError("llama-server was not found. Put llama-server.exe in a “llama” folder next to the app.")
        model = self.selected_path()
        if not model: raise ModelError("No local model is installed. Download one first.")
        port = int(self.cfg.get("local_port") or 8080)
        ctx = max(512, int(self.cfg.get("local_ctx") or 4096))
        log_path = os.path.join(self.base, "local_model.log")
        args = [binary, "-m", model, "--host", "127.0.0.1", "--port", str(port), "-c", str(ctx), "-np", "1"]
        try:
            log = open(log_path, "ab")
            proc = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, creationflags=NO_WINDOW,
                                    cwd=os.path.dirname(binary) or self.base)
        except Exception as ex:
            raise ModelError(f"Could not start llama-server ({ex}).")
        self._proc = proc
        end = time.time() + max(5.0, wait)
        while time.time() < end:
            if proc.poll() is not None:
                tail = ""
                try: tail = open(log_path, "rb").read()[-400:].decode("utf-8", "replace")
                except Exception: pass
                self._proc = None
                raise ModelError("llama-server stopped right after starting" + (f": {tail.strip()[:200]}" if tail else "."))
            if self.server_healthy(timeout=0.8):
                if on_log: on_log("llama.cpp is ready on " + self.server_url())
                return self.server_url()
            time.sleep(0.5)
        self.stop_server()
        raise ModelError("llama-server did not become ready in time. Check local_model.log.")

    def stop_server(self):
        p, self._proc = self._proc, None
        if p is None or p.poll() is not None: return False
        try:
            p.terminate()
        except Exception:
            pass
        try:
            p.wait(timeout=5)
        except Exception:
            try: p.kill()
            except Exception: pass
        return True

    def server_running(self):
        return self._proc is not None and self._proc.poll() is None

    # ---------- provider ----------
    @staticmethod
    def provider_dict(name, url, model):
        return {"id": "local-" + name.lower().replace(" ", "-"), "name": name, "enabled": True, "key": "",
                "url": url.rstrip("/") + "/chat/completions", "model": model, "extra": {},
                "vision": False, "audio": False, "local": True, "daily_limit": 0}

    def resolve_runtime(self):
        """Which local runtime would serve a request right now: 'llama', 'ollama' or ''."""
        runtime = str(self.cfg.get("local_runtime") or "auto")
        if runtime in ("auto", "llama"):
            if self.server_healthy(): return "llama"
            if runtime == "llama" or self.llama_binary(): return "llama"     # can be started
        if runtime in ("auto", "ollama"):
            models = self.ollama_models()
            if models: return "ollama"
        return ""

    def provider(self):
        """A chat provider for the active local runtime, or None when it cannot answer yet."""
        rt = self.resolve_runtime()
        if rt == "llama":
            if not self.server_healthy(): return None                        # caller may start it first
            model = os.path.splitext(os.path.basename(self.selected_path() or "local"))[0] or "local"
            return self.provider_dict("Local model (llama.cpp)", self.server_url(), model)
        if rt == "ollama":
            tag = str(self.cfg.get("local_ollama_model") or "").strip()
            models = self.ollama_models()
            tag = tag if tag in models else (models[0] if models else "qwen2.5:0.5b")
            return self.provider_dict("Local model (Ollama)", "http://127.0.0.1:11434/v1", tag)
        return None

    def ensure_provider_async(self, on_done=None):
        """Start the runtime in the background when needed, then report the provider (or why not)."""
        if self._starting or self.server_running(): return

        def work():
            self._starting = True
            err = ""
            try:
                if self.resolve_runtime() == "llama" and not self.server_healthy():
                    self.start_server()
            except Exception as ex:
                err = str(ex)
            prov = None if err else self.provider()
            self._starting = False
            if on_done:
                try: on_done(prov, err)
                except Exception: pass
        self._starting = True
        threading.Thread(target=work, daemon=True).start()
