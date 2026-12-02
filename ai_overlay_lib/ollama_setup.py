"""Install, start and verify the Ollama runtime without leaving the app.

Ollama is one of the two supported local runtimes (the other is a llama.cpp server with a downloaded GGUF).
Before this module existed, choosing Local with only Ollama gave "not installed" / "not answering" and the user
had to leave the app, install it by hand and come back. This module performs the whole recovery flow:

    detect -> install (if missing) -> start the daemon -> pull a small model -> verify it answers

Every step reports human-readable status, can be cancelled between/inside downloads and returns an actionable
message (permissions, network, disk, proxy) instead of a raw exception. It is UI-free so it can run in a worker
thread and be tested without Qt.

Public API:
    daemon_running() / models() / binary()
    ensure_running(on_status, cancel, wait)
    ensure(model, on_status, on_progress, cancel, allow_install) -> (ok, message)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

try:
    import requests
except Exception:            # pragma: no cover - requests is a project dependency
    requests = None

OLLAMA_HOST = "http://127.0.0.1:11434"
OLLAMA_BIN = "ollama"
DEFAULT_MODEL = "qwen2.5:0.5b"          # ~0.4 GB, fast on CPU, good enough for short spoken replies
SMALL_MODELS = ("qwen2.5:0.5b", "qwen2.5:1.5b", "llama3.2:1b", "llama3.2:3b", "phi3:mini")

INSTALLERS = {
    "win32": "https://ollama.com/download/OllamaSetup.exe",
    "darwin": "https://ollama.com/download/Ollama-darwin.zip",
}
LINUX_SCRIPT = "https://ollama.com/install.sh"

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED = 0x00000008 if sys.platform == "win32" else 0      # DETACHED_PROCESS


class OllamaError(Exception):
    """A readable failure with recovery advice (never a bare traceback)."""

    def __init__(self, message, cancelled=False):
        super().__init__(message)
        self.cancelled = bool(cancelled)


def _cancel(cancel):
    return bool(cancel and cancel())


def _check(cancel):
    if _cancel(cancel):
        raise OllamaError("Ollama setup was cancelled.", cancelled=True)


def _say(on_status, text):
    if on_status:
        try: on_status(str(text))
        except Exception: pass


def _prog(on_progress, done, total, text):
    if on_progress:
        try: on_progress(int(done), int(total or 0), str(text))
        except Exception: pass


# ---------- discovery ----------
def _candidates():
    """Places the Ollama executable can live, including the per-user Windows install."""
    names = ["ollama.exe", "ollama"] if sys.platform == "win32" else ["ollama"]
    roots = []
    local = os.environ.get("LOCALAPPDATA") or ""
    if local: roots += [os.path.join(local, "Programs", "Ollama"), os.path.join(local, "Ollama")]
    roots += ["/usr/local/bin", "/usr/bin", "/opt/homebrew/bin", "/Applications/Ollama.app/Contents/Resources"]
    pf = os.environ.get("ProgramFiles") or ""
    if pf: roots.append(os.path.join(pf, "Ollama"))
    out = []
    for root in roots:
        for name in names:
            p = os.path.join(root, name)
            if os.path.isfile(p): out.append(p)
    for name in names:
        found = shutil.which(name)
        if found: out.append(found)
    seen, uniq = set(), []
    for p in out:
        if p.lower() not in seen:
            seen.add(p.lower()); uniq.append(p)
    return uniq


def binary():
    """Path of the Ollama executable, or None when it is not installed."""
    found = _candidates()
    return found[0] if found else None


def version(timeout=2.0):
    """(ok, version string) from the running daemon's /api/version."""
    if requests is None: return False, ""
    try:
        r = requests.get(OLLAMA_HOST + "/api/version", timeout=timeout)
        if r.status_code != 200: return False, ""
        return True, str((r.json() or {}).get("version") or "")
    except Exception:
        return False, ""


def daemon_running(timeout=1.2):
    """True when something answers the Ollama API on 127.0.0.1:11434."""
    return version(timeout=timeout)[0]


def models(timeout=1.5):
    """Installed model tags, or [] when the daemon is not reachable."""
    if requests is None: return []
    try:
        r = requests.get(OLLAMA_HOST + "/api/tags", timeout=timeout)
        if r.status_code != 200: return []
        return [str(m.get("name")) for m in ((r.json() or {}).get("models") or []) if m.get("name")]
    except Exception:
        return []


def detect():
    """A cheap, non-blocking snapshot for the UI: installed / running / models."""
    return {"binary": binary(), "running": daemon_running(timeout=0.6), "models": models(timeout=0.6)}


def has_model(tag):
    tag = str(tag or "").strip()
    if not tag: return False
    have = models()
    return any(h == tag or h.split(":")[0] == tag.split(":")[0] and ":" not in tag for h in have)


# ---------- start ----------
def _spawn_serve(on_status=None):
    exe = binary()
    if not exe:
        raise OllamaError("Ollama is not installed yet.")
    log_path = os.path.join(os.path.dirname(os.path.abspath(exe)), "ollama-serve.log")
    try:
        log = open(log_path, "ab")
    except Exception:
        log = subprocess.DEVNULL
    try:
        subprocess.Popen([exe, "serve"], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         creationflags=NO_WINDOW | _DETACHED, close_fds=True)
    except Exception:
        try:
            subprocess.Popen([exe, "serve"], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        except Exception as ex:
            raise OllamaError(f"Could not start Ollama ({ex}). Start it once from the Start menu, then retry.")
    _say(on_status, "Starting the Ollama service…")


def ensure_running(on_status=None, cancel=None, wait=40.0):
    """Make the daemon answer; starts it when installed but stopped. Raises OllamaError with advice."""
    _check(cancel)
    if daemon_running():
        _say(on_status, "Ollama is already running.")
        return True
    if not binary():
        raise OllamaError("Ollama is not installed. Use “Set up Ollama automatically” to install it.")
    _spawn_serve(on_status)
    end = time.time() + max(5.0, float(wait))
    while time.time() < end:
        _check(cancel)
        if daemon_running(timeout=1.0):
            _say(on_status, "Ollama is ready.")
            return True
        time.sleep(0.8)
    raise OllamaError("Ollama was started but did not answer on 127.0.0.1:11434. Check the firewall or start "
                      "“Ollama” once from the Start menu, then press Retry.")


# ---------- install ----------
def _download(url, dest, on_status=None, on_progress=None, cancel=None, timeout=(10, 60)):
    """Stream an installer to `dest` with real progress, cancellation and readable network errors."""
    if requests is None:
        raise OllamaError("The requests package is missing, so Ollama cannot be downloaded.")
    _say(on_status, "Downloading " + os.path.basename(dest) + "…")
    try:
        with requests.get(url, stream=True, timeout=timeout, allow_redirects=True,
                          headers={"User-Agent": "AI-Overlay/ollama-setup"}) as r:
            if r.status_code >= 400:
                raise OllamaError(f"The Ollama download server answered HTTP {r.status_code}. "
                                  "Check your connection or install Ollama from ollama.com, then press Retry.")
            total = int(r.headers.get("Content-Length") or 0)
            done, last = 0, 0.0
            with open(dest, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 256):
                    _check(cancel)
                    if not chunk: continue
                    f.write(chunk); done += len(chunk)
                    now = time.time()
                    if now - last > 0.2:
                        last = now
                        _prog(on_progress, done, total, f"Downloading Ollama… {done // (1024 * 1024)} MB" +
                              (f" of {total // (1024 * 1024)} MB" if total else ""))
            if done < 1024 * 1024:
                raise OllamaError("The downloaded installer looks incomplete. Press Retry.")
        return dest
    except OllamaError:
        raise
    except requests.exceptions.RequestException as ex:
        raise OllamaError(f"Could not download Ollama ({str(ex)[:140]}). Check your internet connection or proxy, "
                          "or install it from https://ollama.com/download and press Retry.")


def _wait_binary(seconds=25.0, cancel=None):
    end = time.time() + seconds
    while time.time() < end:
        _check(cancel)
        exe = binary()
        if exe: return exe
        time.sleep(0.6)
    return binary()


def install(on_status=None, on_progress=None, cancel=None):
    """Install Ollama for this OS. Returns the executable path; raises OllamaError with advice."""
    _check(cancel)
    exe = binary()
    if exe:
        _say(on_status, "Ollama is already installed.")
        return exe
    _say(on_status, "Ollama is not installed - downloading the official installer…")
    folder = tempfile.mkdtemp(prefix="ai-overlay-ollama-")
    try:
        if sys.platform == "win32":
            setup = os.path.join(folder, "OllamaSetup.exe")
            _download(INSTALLERS["win32"], setup, on_status, on_progress, cancel)
            _check(cancel)
            _say(on_status, "Installing Ollama (you may see a Windows permission prompt)…")
            code = None
            for flags in (["/VERYSILENT", "/NORESTART", "/SUPPRESSMSGBOXES"], ["/S"], []):
                try:
                    code = subprocess.run([setup] + flags, timeout=600).returncode
                except subprocess.TimeoutExpired:
                    code = 1
                except PermissionError:
                    raise OllamaError("Windows blocked the installer. Run the app as administrator, or install "
                                      "Ollama from https://ollama.com/download, then press Retry.")
                if code == 0 and _wait_binary(6.0, cancel): break
            exe = _wait_binary(25.0, cancel)
            if exe: return exe
            if code not in (0, None):
                raise OllamaError(f"The Ollama installer exited with code {code}. Run {setup} manually, or install "
                                  "it from https://ollama.com/download, then press Retry.")
            raise OllamaError("Ollama was installed but its program was not found yet. Finish the installer window "
                              "if it is open, then press Retry.")
        if sys.platform == "darwin":
            zpath = os.path.join(folder, "Ollama-darwin.zip")
            _download(INSTALLERS["darwin"], zpath, on_status, on_progress, cancel)
            _check(cancel)
            _say(on_status, "Unpacking Ollama…")
            target = os.path.expanduser("~/Applications")
            os.makedirs(target, exist_ok=True)
            try:
                subprocess.run(["ditto", "-x", "-k", zpath, target], timeout=300)
            except Exception:
                shutil.unpack_archive(zpath, target)
            exe = _wait_binary(15.0, cancel)
            if exe: return exe
            app = os.path.join(target, "Ollama.app")
            if os.path.isdir(app):
                try: subprocess.Popen(["open", app])
                except Exception: pass
            raise OllamaError("Ollama was unpacked into ~/Applications but its command was not found. Open Ollama "
                              "once, then press Retry.")
        # Linux: the official script needs root for a system install.
        _say(on_status, "Installing Ollama with the official install script…")
        script = os.path.join(folder, "install.sh")
        _download(LINUX_SCRIPT, script, on_status, on_progress, cancel)
        _check(cancel)
        cmd = ["sh", script]
        if hasattr(os, "geteuid") and os.geteuid() != 0: cmd = ["sudo", "-n"] + cmd
        try:
            res = subprocess.run(cmd, timeout=600)
        except FileNotFoundError:
            raise OllamaError("sudo is not available. Install Ollama from https://ollama.com/download/linux, "
                              "then press Retry.")
        if res.returncode != 0:
            raise OllamaError("Installing Ollama needs administrator rights. Run the terminal command below, then "
                              "press Retry:\n  curl -fsSL " + LINUX_SCRIPT + " | sh")
        exe = _wait_binary(20.0, cancel)
        if exe: return exe
        raise OllamaError("The Ollama install script finished but the program was not found. Open a new terminal "
                          "(PATH refresh) or install it from https://ollama.com/download/linux, then press Retry.")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ---------- models ----------
def pull(model=DEFAULT_MODEL, on_status=None, on_progress=None, cancel=None):
    """Stream `ollama pull` progress through /api/pull (status + bytes). Returns the model tag."""
    if requests is None:
        raise OllamaError("The requests package is missing, so a model cannot be pulled.")
    model = str(model or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    if has_model(model):
        _say(on_status, f"{model} is already installed.")
        return model
    _say(on_status, f"Downloading the {model} model (one time)…")
    try:
        with requests.post(OLLAMA_HOST + "/api/pull", json={"model": model, "stream": True},
                           stream=True, timeout=(10, 300)) as r:
            if r.status_code >= 400:
                raise OllamaError(f"Ollama refused to pull {model} (HTTP {r.status_code}). Check the model name "
                                  "and your connection, then press Retry.")
            last = 0.0
            for line in r.iter_lines():
                _check(cancel)
                if not line: continue
                try: j = json.loads(line.decode("utf-8", "replace"))
                except Exception: continue
                if isinstance(j, dict) and j.get("error"):
                    raise OllamaError(str(j["error"])[:200])
                status = str((j or {}).get("status") or "").strip()
                done, total = int((j or {}).get("completed") or 0), int((j or {}).get("total") or 0)
                now = time.time()
                if now - last > 0.15 or done == total:
                    last = now
                    mb = done / (1024 * 1024)
                    _prog(on_progress, done, total, f"{status or 'Pulling'} " + (f"· {mb:.0f} MB" if done else ""))
                    if status: _say(on_status, f"{model}: {status}" + (f" ({mb:.0f} MB)" if done else ""))
    except OllamaError:
        raise
    except requests.exceptions.RequestException as ex:
        raise OllamaError(f"Could not pull {model} ({str(ex)[:140]}). Check your connection, then press Retry.")
    if not has_model(model):
        raise OllamaError(f"Ollama finished but {model} is not in its model list. Press Retry.")
    return model


# ---------- the whole flow ----------
def ensure(model=None, on_status=None, on_progress=None, cancel=None, allow_install=True, start_only=False):
    """Install (unless disabled), start and verify Ollama, then make sure `model` is present.

    Returns (True, message) on success, (False, message) on failure; cancellation returns
    (False, "Setup cancelled."). Never raises, so a worker thread can always report something.
    """
    model = str(model or "").strip() or DEFAULT_MODEL
    try:
        _check(cancel)                              # cancel immediately, before probing or downloading
        if not daemon_running():
            if not binary():
                if not allow_install:
                    return False, "Ollama is not installed. Install it from https://ollama.com/download, then press Retry."
                _say(on_status, "Setting up Ollama…")
                install(on_status=on_status, on_progress=on_progress, cancel=cancel)
            ensure_running(on_status=on_status, cancel=cancel)
        else:
            _say(on_status, "Ollama is running.")
        if start_only:
            return True, "Ollama is ready."
        tag = model if has_model(model) else (models() or [model])[0]
        if not has_model(tag):
            pull(tag, on_status=on_status, on_progress=on_progress, cancel=cancel)
        _prog(on_progress, 1, 1, "Ollama is ready")
        return True, f"Ollama is ready with {tag}."
    except OllamaError as ex:
        return False, ("Setup cancelled." if ex.cancelled else str(ex))
    except Exception as ex:
        return False, f"Ollama setup failed unexpectedly: {str(ex)[:180]}"


def ensure_async(model=None, on_status=None, on_progress=None, cancel=None, on_done=None, allow_install=True):
    """Run ensure() in a daemon thread and call on_done(ok, message) on it (emit a Qt signal there)."""
    def work():
        ok, msg = ensure(model, on_status=on_status, on_progress=on_progress, cancel=cancel, allow_install=allow_install)
        if on_done:
            try: on_done(ok, msg)
            except Exception: pass
    t = threading.Thread(target=work, daemon=True, name="ollama-setup")
    t.start()
    return t
